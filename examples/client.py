#!/usr/bin/env python3
"""Minimal folderhost client - copy this into your agent.

    export FOLDERHOST_URL=https://your-tunnel.trycloudflare.com
    export FOLDERHOST_TOKEN=...
    python examples/client.py "echo hello && ls"
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


class Folderhost:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: int = 600):
        self.url = (url or os.environ.get("FOLDERHOST_URL") or "http://127.0.0.1:8787").rstrip("/")
        self.token = token or os.environ.get("FOLDERHOST_TOKEN") or ""
        self.timeout = timeout
        if not self.token:
            raise SystemExit("Set FOLDERHOST_TOKEN (or pass token=...)")

    def _post(self, route: str, payload: dict) -> dict:
        req = urllib.request.Request(
            self.url + route,
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{exc.code}: {exc.read().decode('utf-8', 'replace')}") from exc

    # ---- the six things an agent needs -----------------------------------
    def run(self, cmd: str, cwd: str = ".", timeout: int | None = None,
            env: dict | None = None) -> dict:
        return self._post("/exec", {"cmd": cmd, "cwd": cwd, "timeout": timeout, "env": env})

    def read(self, path: str, offset: int = 0, max_bytes: int | None = None) -> dict:
        return self._post("/read", {"path": path, "offset": offset, "max_bytes": max_bytes})

    def write(self, path: str, content: str, append: bool = False) -> dict:
        return self._post("/write", {"path": path, "content": content, "append": append})

    def ls(self, path: str = ".", depth: int = 1) -> dict:
        return self._post("/list", {"path": path, "depth": depth})

    def grep(self, pattern: str, path: str = ".", glob: str = "*") -> dict:
        return self._post("/search", {"pattern": pattern, "path": path, "glob": glob})

    def info(self) -> dict:
        return self._post("/info", {})


if __name__ == "__main__":
    box = Folderhost()
    cmd = " ".join(sys.argv[1:]) or "pwd && ls -la"
    result = box.run(cmd)
    sys.stdout.write(result["stdout"])
    if result["stderr"]:
        sys.stderr.write(result["stderr"])
    sys.exit(result["exit_code"] or 0)
