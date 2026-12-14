"""Tests for detached processes: the /spawn, /processes, /kill and /logs routes.

Run with: pytest -q
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.processes import (
    ProcessRegistry,
    SpawnDisabled,
    TooManyProcesses,
    UnknownProcess,
)

TOKEN = "test-token-1234567890"
PY = f'"{sys.executable}"'


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def sleeper(seconds: int = 30) -> str:
    return f'{PY} -c "import time; time.sleep({seconds})"'


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    jail = tmp_path / "box"
    jail.mkdir()
    (jail / "hello.txt").write_text("hello world\n")
    return jail


@pytest.fixture()
def registry(root: Path):
    reg = ProcessRegistry(root=root, max_processes=3, enabled=True)
    yield reg
    reg.shutdown()


@pytest.fixture()
def client(root: Path):
    return TestClient(create_app(Config(root=root, token=TOKEN, max_processes=3,
                                        allow_spawn=True, approvals=False)))


def wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #
def test_spawn_starts_a_running_process(registry, root):
    item = registry.start(sleeper(), root, name="sleeper")
    try:
        assert item.pid and item.pid > 0
        assert item.running is True
        assert item.id in {p["id"] for p in registry.list()}
        assert item.log.exists()
        assert item.log.parent == root / ".folderhost" / "logs"
    finally:
        registry.kill(item.id, force=True)


def test_kill_stops_the_process(registry, root):
    item = registry.start(sleeper(), root)
    result = registry.kill(item.id, force=True)
    assert result["killed"] is True
    assert result["running"] is False
    assert result["exit_code"] is not None


def test_kill_is_idempotent(registry, root):
    item = registry.start(sleeper(), root)
    registry.kill(item.id, force=True)
    second = registry.kill(item.id, force=True)
    assert second["killed"] is False
    assert second["running"] is False


def test_cap_is_enforced(registry, root):
    first = registry.start(sleeper(), root)
    second = registry.start(sleeper(), root)
    third = registry.start(sleeper(), root)
    try:
        with pytest.raises(TooManyProcesses):
            registry.start(sleeper(), root)
    finally:
        for item in (first, second, third):
            registry.kill(item.id, force=True)


def test_disabled_registry_refuses(root):
    reg = ProcessRegistry(root=root, enabled=False)
    with pytest.raises(SpawnDisabled):
        reg.start(sleeper(), root)


def test_spawn_is_off_by_default(root):
    """A fresh Config must not allow spawning: persistence is opt-in."""
    assert Config(root=root, token=TOKEN).allow_spawn is False
    client = TestClient(create_app(Config(root=root, token=TOKEN)))
    assert client.post("/spawn", json={"cmd": sleeper()},
                       headers=auth()).status_code == 403


def test_ttl_reaps_a_long_running_process(root):
    reg = ProcessRegistry(root=root, max_processes=2, enabled=True, ttl_s=1)
    try:
        item = reg.start(sleeper(60), root)
        assert item.running is True
        reg._reap_once()          # not yet: the TTL has not elapsed
        assert item.running is True
        item.started_at -= 5      # pretend five seconds have passed
        reg._reap_once()
        assert item.running is False
        assert item.expired is True
    finally:
        reg.shutdown()


def test_log_stops_growing_at_the_cap(root):
    script = root / "bigout.py"
    script.write_text("for i in range(500):\n    print('x' * 200)\nprint('END-MARKER')\n",
                      encoding="utf-8")
    reg = ProcessRegistry(root=root, max_processes=2, enabled=True,
                          log_bytes=4096)
    try:
        item = reg.start(f'{PY} "{script}"', root)
        assert wait_until(lambda: not item.running, timeout=30)
        assert item.log.stat().st_size <= 4096
        assert item.log_state["truncated"] is True
    finally:
        reg.shutdown()


def test_unknown_id_raises(registry):
    with pytest.raises(UnknownProcess):
        registry.get("deadbeef")
    with pytest.raises(UnknownProcess):
        registry.read_log("deadbeef")


def test_empty_command_is_rejected(registry, root):
    with pytest.raises(ValueError):
        registry.start("   ", root)


def test_finished_process_reports_exit_code(registry, root):
    item = registry.start(f'{PY} -c "print(1)"', root)
    assert wait_until(lambda: not item.running, timeout=20)
    assert item.exit_code == 0
    assert item.as_dict()["running"] is False


def test_log_appears_while_the_process_is_still_running(root):
    """A long-running server must show output before it exits.

    Regression: a BufferedReader.read(n) blocks until n bytes or EOF, so a
    server that printed one line and then idled showed an empty log.
    """
    script = root / "chatty.py"
    script.write_text(
        "import time\nprint('ready-line', flush=True)\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    reg = ProcessRegistry(root=root, max_processes=2, enabled=True)
    try:
        item = reg.start(f'{PY} "{script}"', root)
        assert item.running is True
        assert wait_until(
            lambda: "ready-line" in reg.read_log(item.id)["content"], timeout=15
        ), "log stayed empty while the process was running"
    finally:
        reg.shutdown()


def test_log_captures_output_and_tail_truncates(registry, root):
    item = registry.start(
        f'{PY} -c "print(\'first-line\'); print(\'last-line\')"', root
    )
    try:
        assert wait_until(
            lambda: "last-line" in registry.read_log(item.id)["content"],
            timeout=20,
        )
        whole = registry.read_log(item.id)
        assert "first-line" in whole["content"]
        assert whole["truncated"] is False

        tail = registry.read_log(item.id, max_bytes=5)
        assert len(tail["content"]) <= 5
        assert tail["truncated"] is True
    finally:
        registry.kill(item.id, force=True)


# --------------------------------------------------------------------------- #
# HTTP routes
# --------------------------------------------------------------------------- #
def test_spawn_requires_token(client):
    assert client.post("/spawn", json={"cmd": sleeper()}).status_code == 401
    assert client.post("/processes", json={}).status_code == 401
    assert client.post("/kill", json={"id": "x"}).status_code == 401
    assert client.post("/logs", json={"id": "x"}).status_code == 401


def test_spawn_list_logs_kill_round_trip(client, root):
    started = client.post("/spawn", json={"cmd": sleeper(), "name": "dev"},
                          headers=auth())
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["running"] is True
    assert body["name"] == "dev"
    assert body["cwd"] == "."
    assert body["log"].startswith(".folderhost/logs/")
    pid_id = body["id"]

    listed = client.post("/processes", json={}, headers=auth()).json()
    assert [p["id"] for p in listed["processes"]] == [pid_id]
    assert listed["max"] == 3 and listed["enabled"] is True

    log = client.post("/logs", json={"id": pid_id}, headers=auth())
    assert log.status_code == 200
    assert set(log.json()) == {"id", "content", "size", "truncated"}

    killed = client.post("/kill", json={"id": pid_id, "force": True},
                         headers=auth()).json()
    assert killed["running"] is False
    assert killed["killed"] is True


def test_spawn_rejects_cwd_outside_the_jail(client, root):
    # ".." and "../outside" are relative escapes; str(root.parent) is an
    # absolute path that exists but sits outside the jail.
    for cwd in ("..", "../outside", str(root.parent)):
        response = client.post("/spawn", json={"cmd": sleeper(), "cwd": cwd},
                               headers=auth())
        assert response.status_code == 403, cwd


def test_spawn_rejects_empty_command(client):
    assert client.post("/spawn", json={"cmd": ""},
                       headers=auth()).status_code == 400


def test_spawn_cap_returns_429(client):
    ids = []
    try:
        for _ in range(3):
            response = client.post("/spawn", json={"cmd": sleeper()}, headers=auth())
            assert response.status_code == 200
            ids.append(response.json()["id"])
        over = client.post("/spawn", json={"cmd": sleeper()}, headers=auth())
        assert over.status_code == 429
    finally:
        for pid_id in ids:
            client.post("/kill", json={"id": pid_id, "force": True}, headers=auth())


def test_spawn_disabled_returns_403(root):
    client = TestClient(create_app(Config(root=root, token=TOKEN, allow_spawn=False)))
    response = client.post("/spawn", json={"cmd": sleeper()}, headers=auth())
    assert response.status_code == 403
    body = client.post("/processes", json={}, headers=auth()).json()
    assert body["enabled"] is False
    assert body["ttl_s"] == 3600


def test_unknown_process_returns_404(client):
    assert client.post("/kill", json={"id": "deadbeef"},
                       headers=auth()).status_code == 404
    assert client.post("/logs", json={"id": "deadbeef"},
                       headers=auth()).status_code == 404


def test_state_folder_stays_out_of_the_file_api(client, root):
    """The log lives under .folderhost, which /read and /list still refuse."""
    started = client.post("/spawn", json={"cmd": sleeper()}, headers=auth()).json()
    try:
        rel = started["log"]
        assert client.post("/read", json={"path": rel},
                           headers=auth()).status_code == 403
    finally:
        client.post("/kill", json={"id": started["id"], "force": True},
                    headers=auth())
