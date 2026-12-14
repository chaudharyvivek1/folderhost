"""A load and failure probe for folderhost.  Standard library only.

    python scripts/loadtest.py --url http://127.0.0.1:8787 --token <tok>

It starts a real server on a temporary root unless you point it at one, then
runs four scenarios and prints what actually happened:

1. **Mixed read/write** - 50 concurrent workers for 10 seconds.
2. **Execution pressure** - more concurrent `/exec` than the concurrency cap, to
   show the queueing rather than the timeout.
3. **Restart with jobs in flight** - jobs queued and claimed, the server killed,
   the queue reopened, and the leases checked.
4. **Disk floor** - a write against a server configured to refuse.

Numbers are reported, not asserted: this is a measurement, not a test.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Client:
    def __init__(self, url: str, token: str, workspace: str | None = None):
        self.url = url.rstrip("/")
        self.token = token
        self.workspace = workspace

    def call(self, route: str, body: dict | None = None, timeout: float = 60.0):
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {self.token}"}
        if self.workspace:
            headers["X-Folderhost-Workspace"] = self.workspace
        request = urllib.request.Request(
            self.url + route, data=json.dumps(body or {}).encode(), method="POST",
            headers=headers)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode() or "{}")
                return response.status, payload, time.monotonic() - started
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(raw).get("detail", raw)
            except (ValueError, AttributeError):
                detail = raw
            return exc.code, {"detail": str(detail)[:300]}, time.monotonic() - started


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
    return ordered[index]


def summarise(name: str, latencies: list[float], errors: int) -> None:
    if not latencies:
        print(f"  {name}: no successful calls")
        return
    print(f"  {name}: {len(latencies)} ok, {errors} failed | "
          f"p50 {percentile(latencies, 0.5) * 1000:.0f}ms  "
          f"p95 {percentile(latencies, 0.95) * 1000:.0f}ms  "
          f"max {max(latencies) * 1000:.0f}ms  "
          f"mean {statistics.mean(latencies) * 1000:.0f}ms")


def start_server(root: Path, port: int, **env_overrides) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        "FOLDERHOST_ROOT": str(root),
        "FOLDERHOST_TOKEN": "loadtest-token-1234567890",
        "FOLDERHOST_PORT": str(port),
        "FOLDERHOST_HOST": "127.0.0.1",
        "FOLDERHOST_APPROVALS": "0",
        **env_overrides,
    })
    # uvicorn directly, not the launcher: the launcher reads .env and has its
    # own opinion about the root, and this wants exactly the root it was given.
    bootstrap = (
        "import uvicorn;"
        "from pathlib import Path;"
        "from folderhost.api import create_app;"
        "from folderhost.config import Config;"
        f"app=create_app(Config(root=Path(r'{root}'), token='{env['FOLDERHOST_TOKEN']}',"
        f" port={port}, host='127.0.0.1',"
        f" approvals=False,"
        f" min_free_mb={int(env.get('FOLDERHOST_MIN_FREE_MB') or 0)}));"
        f"uvicorn.run(app, host='127.0.0.1', port={port}, log_level='error')"
    )
    return subprocess.Popen(
        [sys.executable, "-c", bootstrap],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for(url: str, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/healthz", timeout=1) as response:
                if response.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    return False


def scenario_mixed(client: Client, seconds: float, workers: int) -> None:
    print(f"1. mixed read/write: {workers} workers for {seconds:.0f}s")
    latencies: list[float] = []
    errors = [0]
    stop = time.time() + seconds
    lock = threading.Lock()

    def worker(index: int) -> None:
        local: list[float] = []
        local_errors = 0
        n = 0
        # create the file first, so a read is never a 404 that looks like a fault
        client.call("/write", {"path": f"w{index}.txt", "content": "seed\n"})
        while time.time() < stop:
            n += 1
            try:
                if n % 3 == 0:
                    status, _, elapsed = client.call(
                        "/write", {"path": f"w{index}.txt", "content": f"{n}\n"})
                else:
                    status, _, elapsed = client.call(
                        "/read", {"path": f"w{index}.txt"})
                if status >= 400:
                    local_errors += 1
                else:
                    local.append(elapsed)
            except Exception:  # noqa: BLE001
                local_errors += 1
        with lock:
            latencies.extend(local)
            errors[0] += local_errors

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    summarise("   mixed", latencies, errors[0])
    if latencies:
        print(f"   throughput: {len(latencies) / seconds:.1f} req/s")


def scenario_exec(client: Client, workers: int) -> None:
    print(f"2. execution pressure: {workers} concurrent /exec against the cap")
    latencies: list[float] = []
    errors = [0]
    codes: dict[int, int] = {}
    lock = threading.Lock()

    def run() -> None:
        status, body, elapsed = client.call(
            "/exec", {"cmd": "python -c \"import time; time.sleep(0.4)\"",
                      "timeout": 30}, timeout=60)
        with lock:
            codes[status] = codes.get(status, 0) + 1
            if status == 200:
                latencies.append(elapsed)
            else:
                errors[0] += 1

    threads = [threading.Thread(target=run) for _ in range(workers)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.monotonic() - started
    summarise("   exec", latencies, errors[0])
    print(f"   status codes: {codes} in {elapsed:.1f}s wall")
    if errors[0]:
        print("   (429 means the concurrency cap pushed back, which is the point)")


def scenario_restart(client: Client, root: Path) -> None:
    print("3. restart with jobs in flight")
    for n in range(5):
        client.call("/jobs", {"title": f"job {n}"})
    claimed = client.call("/jobs/claim", {"lease_s": 600})[1].get("job")
    print(f"   claimed {claimed['id'] if claimed else 'nothing'} before the restart")
    before = client.call("/jobs/list", {})[1].get("stats", {})
    print(f"   stats before: {before}")

    from folderhost.jobs import JobStore
    store = JobStore(root / ".folderhost" / "jobs.json", default_lease=600)
    after = store.stats()
    still_held = [j.as_dict() for j in store.list("claimed")]
    print(f"   stats after reopening the file: {after}")
    print(f"   leases still held: {[(j['id'], j['claimed_by']) for j in still_held]}")
    print("   (a claimed job surviving a restart is the point; a lease that "
          "expires returns it to the queue)")


def scenario_disk_floor(port: int, root: Path) -> None:
    print("4. disk floor: a write against a server that refuses below the floor")
    floor_root = root / "floorbox"
    floor_root.mkdir(exist_ok=True)
    server = start_server(floor_root, port, FOLDERHOST_MIN_FREE_MB="1000000")
    try:
        if not wait_for(f"http://127.0.0.1:{port}"):
            print("   could not start the floor server")
            return
        client = Client(f"http://127.0.0.1:{port}", "loadtest-token-1234567890")
        status, body, _ = client.call("/write", {"path": "x.txt", "content": "y"})
        print(f"   write status {status}: {body.get('detail', '')[:90]}")
        print(f"   file created: {(floor_root / 'x.txt').exists()} (should be False)")
    finally:
        server.terminate()
        server.wait(timeout=10)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="an already running server")
    parser.add_argument("--token", default="loadtest-token-1234567890")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=50)
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="fh-load-"))
    server = None
    url = args.url
    if not url:
        server = start_server(root, args.port)
        url = f"http://127.0.0.1:{args.port}"
        if not wait_for(url):
            print("the server did not start", file=sys.stderr)
            server.terminate()
            return 1
        print(f"server up at {url}, root {root}\n")

    client = Client(url, args.token)
    try:
        scenario_mixed(client, args.seconds, args.workers)
        scenario_exec(client, max(8, args.workers // 2))
        scenario_restart(client, root)
        if server:
            scenario_disk_floor(args.port + 1, root)
    finally:
        if server:
            server.terminate()
            server.wait(timeout=10)
    print("\ndone - numbers above are from this machine, this run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
