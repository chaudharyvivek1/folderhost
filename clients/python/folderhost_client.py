"""A small client for the folderhost API.  Standard library only.

    from folderhost_client import Client

    box = Client("https://your-tunnel.trycloudflare.com", token="…")
    print(box.info()["version"])
    print(box.read("README.md")["content"])
    box.write("notes.md", "hello\\n")

Every method is one POST with a JSON body, so the whole API is reachable
through :meth:`Client.call` even when there is no helper for it.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class FolderhostError(Exception):
    """A non-2xx answer.  ``status`` and ``detail`` are the server's own."""

    def __init__(self, status: int, detail: str, route: str) -> None:
        super().__init__(f"{route} -> {status}: {detail}")
        self.status = status
        self.detail = detail
        self.route = route


class Client:
    def __init__(self, base_url: str, token: str, workspace: str | None = None,
                 timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.workspace = workspace
        self.timeout = timeout

    # ---------------------------------------------------------------- plumbing
    def call(self, route: str, body: dict | None = None, timeout: float | None = None):
        if not route.startswith("/"):
            route = "/" + route
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {self.token}"}
        if self.workspace:
            headers["X-Folderhost-Workspace"] = self.workspace
        request = urllib.request.Request(
            self.base_url + route,
            data=json.dumps(body or {}).encode("utf-8"),
            method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(raw).get("detail", raw)
            except (ValueError, AttributeError):
                detail = raw
            raise FolderhostError(exc.code, str(detail)[:500], route) from exc

    # ------------------------------------------------------------------- meta
    def info(self) -> dict:
        return self.call("/info")

    def healthz(self) -> dict:
        with urllib.request.urlopen(self.base_url + "/healthz",
                                    timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def workspaces(self) -> dict:
        return self.call("/workspaces")

    # ------------------------------------------------------------------ files
    def read(self, path: str, encoding: str = "utf-8", **kwargs) -> dict:
        return self.call("/read", {"path": path, "encoding": encoding, **kwargs})

    def write(self, path: str, content: str, **kwargs) -> dict:
        return self.call("/write", {"path": path, "content": content, **kwargs})

    def patch(self, path: str, old: str, new: str, **kwargs) -> dict:
        return self.call("/patch", {"path": path, "old": old, "new": new, **kwargs})

    def stat(self, path: str) -> dict:
        return self.call("/stat", {"path": path})

    def list(self, path: str = ".", depth: int = 1) -> dict:
        return self.call("/list", {"path": path, "depth": depth})

    def delete(self, path: str, recursive: bool = False) -> dict:
        return self.call("/delete", {"path": path, "recursive": recursive})

    def search(self, pattern: str, path: str = ".", **kwargs) -> dict:
        return self.call("/search", {"pattern": pattern, "path": path, **kwargs})

    # ---------------------------------------------------------------- running
    def exec(self, cmd: str, cwd: str = ".", timeout: int | None = None) -> dict:
        body = {"cmd": cmd, "cwd": cwd}
        if timeout:
            body["timeout"] = timeout
        return self.call("/exec", body, timeout=(timeout or 60) + 30)

    def spawn(self, cmd: str, cwd: str = ".", name: str | None = None) -> dict:
        body = {"cmd": cmd, "cwd": cwd}
        if name:
            body["name"] = name
        return self.call("/spawn", body)

    def processes(self) -> dict:
        return self.call("/processes")

    def logs(self, spawn_id: str, tail: bool = True) -> dict:
        return self.call("/logs", {"id": spawn_id, "tail": tail})

    def kill(self, spawn_id: str) -> dict:
        return self.call("/kill", {"id": spawn_id})

    # ------------------------------------------------------------------ tools
    def tools(self) -> dict:
        return self.call("/tools")

    def tool(self, name: str, args: dict | None = None) -> dict:
        return self.call("/tool", {"name": name, "args": args or {}})

    # ------------------------------------------------------------------- jobs
    def add_job(self, title: str, payload: dict | None = None) -> dict:
        return self.call("/jobs", {"title": title, "payload": payload or {}})

    def claim_job(self, lease_s: int | None = None) -> dict:
        return self.call("/jobs/claim", {"lease_s": lease_s} if lease_s else {})

    def complete_job(self, job_id: str, result=None) -> dict:
        return self.call("/jobs/complete", {"id": job_id, "result": result})

    def fail_job(self, job_id: str, error: str, retry: bool = True) -> dict:
        return self.call("/jobs/fail", {"id": job_id, "error": error, "retry": retry})
