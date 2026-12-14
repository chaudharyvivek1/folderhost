"""Phase 9: plugins, the SDK, and the elevation signal.

Run with: pytest -q
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.reliability import is_elevated
from folderhost.tools import load_plugins

TOKEN = "test-token-1234567890"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "clients" / "python"))
from folderhost_client import Client, FolderhostError  # noqa: E402


def hdr() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hello\n", encoding="utf-8", newline="\n")
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# plugins
# --------------------------------------------------------------------------- #
def write_plugins(tmp_path: Path, entries) -> Path:
    path = tmp_path / "plugins.json"
    path.write_text(json.dumps({"tools": entries}), encoding="utf-8")
    return path


def test_a_plugin_is_a_declaration(tmp_path):
    path = write_plugins(tmp_path, [
        {"name": "compose.ps", "summary": "containers", "kind": "read",
         "argv": ["echo", "one"], "timeout": 10},
    ])
    loaded, problems = load_plugins(path)
    assert problems == []
    assert [t.name for t in loaded] == ["compose.ps"]
    assert loaded[0].kind == "read"


@pytest.mark.parametrize("entry,reason", [
    ({"name": "x"}, "argv"),
    ({"name": "x", "argv": []}, "argv"),
    ({"name": "git.status", "argv": ["git", "status"]}, "built-in"),
    ({"name": "y", "argv": ["echo"], "kind": "root"}, "kind"),
    ({"name": "z", "argv": ["echo", 3]}, "string"),
])
def test_a_bad_plugin_is_reported_not_loaded(tmp_path, entry, reason):
    loaded, problems = load_plugins(write_plugins(tmp_path, [entry]))
    assert loaded == []
    assert problems and reason in problems[0]


def test_a_missing_plugin_file_is_a_problem_not_a_crash(tmp_path):
    loaded, problems = load_plugins(tmp_path / "nope.json")
    assert loaded == [] and problems


def test_a_plugin_runs_through_the_api(root, tmp_path):
    plugins = write_plugins(tmp_path, [
        {"name": "echo.plugin", "summary": "prints", "kind": "read",
         "argv": ["echo", "from-a-plugin"]},
    ])
    client = make(root, plugins_file=plugins)
    listing = client.post("/tools", json={}, headers=hdr()).json()
    names = {t["name"]: t for t in listing["tools"]}
    assert names["echo.plugin"]["plugin"] is True

    result = client.post("/tool", json={"name": "echo.plugin"}, headers=hdr()).json()
    assert result["ok"] is True
    assert "from-a-plugin" in result["output"]


def test_a_plugin_that_mutates_waits_for_approval(root, tmp_path):
    plugins = write_plugins(tmp_path, [
        {"name": "touch.plugin", "summary": "writes", "kind": "mutate",
         "argv": ["echo", "x"]},
    ])
    client = make(root, plugins_file=plugins, approvals=True, approval_timeout=1)
    assert client.post("/tool", json={"name": "touch.plugin"},
                       headers=hdr()).status_code == 403


# --------------------------------------------------------------------------- #
# the elevation signal
# --------------------------------------------------------------------------- #
def test_info_reports_elevation(root):
    body = make(root).post("/info", json={}, headers=hdr()).json()
    assert isinstance(body["elevated"], bool)
    assert body["elevated"] == is_elevated()
    assert "administrator" in body["isolation_note"] or "normal user" in body["isolation_note"]


def test_is_elevated_returns_a_bool():
    assert isinstance(is_elevated(), bool)


# --------------------------------------------------------------------------- #
# the SDK, against a real socket
# --------------------------------------------------------------------------- #
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_the_client_talks_to_a_real_server(root):
    import uvicorn

    port = free_port()
    cfg = Config(root=root, token=TOKEN, port=port, approvals=False)
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1",
                                           port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(80):
        time.sleep(0.1)
        if server.started:
            break
    assert server.started

    try:
        box = Client(f"http://127.0.0.1:{port}", TOKEN)
        assert box.healthz()["ok"] is True
        assert box.info()["version"]
        assert box.read("hello.txt")["content"] == "hello\n"
        assert box.write("new.txt", "written by the client\n")["bytes_written"] > 0
        assert box.stat("new.txt")["exists"] is True
        assert "new.txt" in [e["name"] for e in box.list(".")["entries"]]
        assert box.exec("echo sdk")["stdout"].strip() == "sdk"
        assert any(t["name"] == "git.status" for t in box.tools()["tools"])
        job = box.add_job("from the sdk", {"n": 1})["job"]
        claimed = box.claim_job(lease_s=60)["job"]
        assert claimed["id"] == job["id"]
        assert box.complete_job(job["id"], {"done": True})["job"]["state"] == "done"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_the_client_raises_with_the_server_detail(root):
    import uvicorn

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(
        create_app(Config(root=root, token=TOKEN, port=port, approvals=False)),
        host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(80):
        time.sleep(0.1)
        if server.started:
            break
    try:
        box = Client(f"http://127.0.0.1:{port}", "wrong-token-000000")
        with pytest.raises(FolderhostError) as exc:
            box.read("hello.txt")
        assert exc.value.status == 401
    finally:
        server.should_exit = True
        thread.join(timeout=10)
