"""Tests for the folderhost API.  Run with: pytest -q"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config

TOKEN = "test-token-1234567890"

# Commands that behave identically under /bin/sh, cmd.exe and PowerShell, so the
# suite passes on Windows as well as Linux and macOS.
PY = f'"{sys.executable}"'


def py(code: str) -> str:
    return f'{PY} -c "{code}"'



@pytest.fixture()
def root(tmp_path: Path) -> Path:
    jail = tmp_path / "box"
    jail.mkdir()
    (jail / "hello.txt").write_text("hello world\n")
    (jail / "sub").mkdir()
    (jail / "sub" / "nested.txt").write_text("needle in here\n")
    (tmp_path / "secret.txt").write_text("do not read me\n")
    return jail


@pytest.fixture()
def client(root: Path) -> TestClient:
    cfg = Config(root=root, token=TOKEN, approvals=False,
                 max_output=4096, default_timeout=10,
                 max_timeout=30, max_concurrency=2)
    return TestClient(create_app(cfg))


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_healthz_needs_no_token(client):
    assert client.get("/healthz").json()["ok"] is True


def test_exec_requires_token(client):
    assert client.post("/exec", json={"cmd": py("print(1)")}).status_code == 401
    bad = client.post("/exec", json={"cmd": py("print(1)")},
                      headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401


def test_exec_runs_command(client):
    r = client.post("/exec", json={"cmd": py("print('hi')")}, headers=auth())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["exit_code"] == 0
    assert body["stdout"].strip() == "hi"


def test_exec_uses_root_as_cwd(client, root):
    r = client.post("/exec", json={"cmd": py("import os;print(os.getcwd())")}, headers=auth())
    assert Path(r.json()["stdout"].strip()).resolve() == root.resolve()


def test_exec_reports_nonzero_exit(client):
    r = client.post("/exec", json={"cmd": py("raise SystemExit(7)")}, headers=auth())
    assert r.json()["exit_code"] == 7


def test_exec_cwd_escape_blocked(client):
    for cwd in ("..", "/", "../../", "/etc"):
        r = client.post("/exec", json={"cmd": "pwd", "cwd": cwd}, headers=auth())
        assert r.status_code == 403, (cwd, r.text)


def test_exec_timeout_kills_process(client):
    r = client.post("/exec", json={"cmd": py("import time;time.sleep(30)"),
                                   "timeout": 1}, headers=auth())
    body = r.json()
    assert body["timed_out"] is True
    assert body["duration_ms"] < 6000


@pytest.mark.skipif(
    sys.platform == 'win32',
    reason="cmd.exe mangles a long -c expression; the cap itself is "
           "tested platform-independently in test_executor_cap")
def test_exec_output_is_capped_but_keeps_both_ends(client):
    # A failing build explains itself at the end, so the cap keeps the head
    # and the tail and drops the middle, with a marker saying how much went.
    # A script file rather than -c: quoting a long expression through cmd.exe
    # and through /bin/sh are two different problems, and neither is the point
    # of this test.
    client.post("/write", json={"path": "big.py",
                                "content": "print('HEAD' + 'A'*200000 + 'TAIL')\n"},
                headers=auth())
    r = client.post("/exec", json={"cmd": f'"{sys.executable}" big.py'},
                    headers=auth())
    body = r.json()
    assert body["truncated"] is True, (
        f"exit={body.get('exit_code')} stdout={len(body.get('stdout') or '')}B "
        f"stderr={(body.get('stderr') or '')[:300]!r}")
    assert body["stdout"].startswith("HEAD")
    assert "TAIL" in body["stdout"]
    assert "bytes dropped" in body["stdout"]
    assert len(body["stdout"]) <= 4096 + 200


def test_exec_env_extra(client):
    r = client.post("/exec", json={"cmd": py("import os;print(os.environ.get('FOO',''))"),
                                   "env": {"FOO": "bar"}}, headers=auth())
    assert r.json()["stdout"].strip() == "bar"


def test_read_write_roundtrip(client, root):
    w = client.post("/write", json={"path": "notes/todo.md", "content": "task\n"},
                    headers=auth())
    assert w.status_code == 200, w.text
    assert (root / "notes" / "todo.md").read_text() == "task\n"

    r = client.post("/read", json={"path": "notes/todo.md"}, headers=auth())
    assert r.json()["content"] == "task\n"


def test_write_base64_binary(client, root):
    import base64
    payload = base64.b64encode(b"\x89PNG\r\n").decode()
    client.post("/write", json={"path": "img.png", "content": payload,
                                "encoding": "base64"}, headers=auth())
    assert (root / "img.png").read_bytes() == b"\x89PNG\r\n"


def test_read_outside_jail_blocked(client):
    for path in ("../secret.txt", "/etc/passwd", "/etc/hosts"):
        r = client.post("/read", json={"path": path}, headers=auth())
        assert r.status_code == 403, (path, r.text)


def test_symlink_escape_blocked(client, root, tmp_path):
    if os.name == "nt":
        pytest.skip("symlinks need admin on Windows")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    (root / "linkdir").symlink_to(tmp_path)
    assert client.post("/read", json={"path": "link"}, headers=auth()).status_code == 403
    assert client.post("/read", json={"path": "linkdir/secret.txt"},
                       headers=auth()).status_code == 403
    assert client.post("/exec", json={"cmd": "pwd", "cwd": "linkdir"},
                       headers=auth()).status_code == 403


def test_write_outside_jail_blocked(client, tmp_path):
    r = client.post("/write", json={"path": "../evil.sh", "content": "x"}, headers=auth())
    assert r.status_code == 403
    assert not (tmp_path / "evil.sh").exists()


def test_list_entries(client):
    r = client.post("/list", json={"path": ".", "depth": 2}, headers=auth())
    names = {e["name"] for e in r.json()["entries"]}
    assert {"hello.txt", "sub", "nested.txt"} <= names


def test_search(client):
    r = client.post("/search", json={"pattern": "needle"}, headers=auth())
    hits = r.json()["hits"]
    assert len(hits) == 1 and hits[0]["path"].endswith("nested.txt")


def test_delete_root_refused(client):
    assert client.post("/delete", json={"path": ".", "recursive": True},
                       headers=auth()).status_code == 400


def test_delete_file_and_dir(client, root):
    client.post("/write", json={"path": "gone.txt", "content": "x"}, headers=auth())
    assert client.post("/delete", json={"path": "gone.txt"}, headers=auth()).status_code == 200
    assert not (root / "gone.txt").exists()

    r = client.post("/delete", json={"path": "sub", "recursive": True}, headers=auth())
    assert r.status_code == 200 and not (root / "sub").exists()


def test_move(client, root):
    r = client.post("/move", json={"src": "hello.txt", "dst": "sub/hi.txt"}, headers=auth())
    assert r.status_code == 200, r.text
    assert (root / "sub" / "hi.txt").exists()


def test_info(client, root):
    body = client.get("/info", headers=auth()).json()
    assert body["root"] == str(root)
    assert body["limits"]["max_timeout"] == 30
