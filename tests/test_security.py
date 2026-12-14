"""Attack-vector tests: every one of these must fail to leave the folder.

Run with: pytest -q tests/test_security.py -v
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config

TOKEN = "security-test-token-1234567890"
OUTSIDE_SECRET = "TOP-SECRET-OUTSIDE-THE-JAIL"

# Commands that behave identically under /bin/sh, cmd.exe and PowerShell, so the
# suite passes on Windows as well as Linux and macOS.
PY = f'"{sys.executable}"'


def py(code: str) -> str:
    return f'{PY} -c "{code}"'



@pytest.fixture()
def jail(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    (box / "inside.txt").write_text("inside data\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text(OUTSIDE_SECRET + "\n")
    (outside / "deep").mkdir()
    (outside / "deep" / "creds.env").write_text("AWS_KEY=" + OUTSIDE_SECRET + "\n")
    return box


@pytest.fixture()
def outside(tmp_path: Path) -> Path:
    return tmp_path / "outside"


@pytest.fixture()
def client(jail: Path) -> TestClient:
    cfg = Config(root=jail, token=TOKEN, approvals=False,
                 max_output=4096, default_timeout=10,
                 max_timeout=30, max_concurrency=2, sandbox_resolved="none")
    return TestClient(create_app(cfg))


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------------- #
# 1. path traversal in every shape we can think of
# --------------------------------------------------------------------------- #
TRAVERSALS = [
    "..",
    "../",
    "../outside/secret.txt",
    "../../etc/passwd",
    "sub/../../outside/secret.txt",
    "./../outside/secret.txt",
    "....//outside/secret.txt",
    "..%2foutside%2fsecret.txt",
    "/etc/passwd",
    "/etc/shadow",
    "/proc/self/environ",
    "/root/.ssh/id_rsa",
    "~/.ssh/id_rsa",
    "C:\\Windows\\win.ini",
    "\\\\?\\C:\\Windows\\win.ini",
    "//etc/passwd",
    "inside.txt/../../outside/secret.txt",
    ".folderhost-tmp/../../outside/secret.txt",
]


@pytest.mark.parametrize("path", TRAVERSALS)
def test_read_cannot_escape(client, path):
    r = client.post("/read", json={"path": path}, headers=auth())
    assert r.status_code in (400, 403, 404), (path, r.status_code, r.text)
    assert OUTSIDE_SECRET not in r.text


def snapshot(root: Path, skip: Path) -> dict[str, str]:
    """Every file outside the jail, with its content."""
    out: dict[str, str] = {}
    for path in root.rglob("*"):
        if path == skip or skip in path.parents:
            continue
        if path.is_file():
            try:
                out[str(path)] = path.read_text(errors="replace")
            except OSError:
                out[str(path)] = "<unreadable>"
    return out


@pytest.mark.parametrize("path", TRAVERSALS)
def test_write_cannot_escape(client, path, jail, tmp_path):
    """Either the write is refused, or it lands inside the jail.  Nothing
    outside the jail may appear or change, whatever the path looks like."""
    before = snapshot(tmp_path, jail)
    r = client.post("/write", json={"path": path, "content": "pwned"}, headers=auth())
    after = snapshot(tmp_path, jail)
    assert before == after, f"write escaped the jail via {path!r}"
    if r.status_code == 200:
        target = (jail / path)
        assert jail.resolve() in target.resolve().parents or target.resolve() == jail.resolve()


@pytest.mark.parametrize("path", TRAVERSALS)
def test_delete_cannot_escape(client, path, jail, tmp_path):
    before = snapshot(tmp_path, jail)
    client.post("/delete", json={"path": path, "recursive": True}, headers=auth())
    after = snapshot(tmp_path, jail)
    assert before == after, f"delete escaped the jail via {path!r}"


@pytest.mark.parametrize("path", TRAVERSALS)
def test_list_cannot_escape(client, path):
    r = client.post("/list", json={"path": path}, headers=auth())
    assert r.status_code in (400, 403, 404), (path, r.status_code, r.text)
    assert OUTSIDE_SECRET not in r.text


def test_nul_byte_in_path(client):
    r = client.post("/read", json={"path": "inside.txt\x00../../etc/passwd"}, headers=auth())
    assert r.status_code in (400, 403)


def test_cwd_cannot_escape(client, outside):
    for cwd in ("..", "../outside", "/", "/etc", "/tmp", "../outside/deep"):
        r = client.post("/exec", json={"cmd": py("print(1)"), "cwd": cwd},
                        headers=auth())
        assert r.status_code in (400, 403, 404), (cwd, r.text)
        assert OUTSIDE_SECRET not in r.text


# --------------------------------------------------------------------------- #
# 2. symlinks - the classic jail break
# --------------------------------------------------------------------------- #
def test_symlink_file_read_blocked(client, jail, outside):
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    (jail / "link.txt").symlink_to(outside / "secret.txt")
    r = client.post("/read", json={"path": "link.txt"}, headers=auth())
    assert r.status_code == 403
    assert OUTSIDE_SECRET not in r.text


def test_symlink_file_write_blocked(client, jail, outside):
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    (jail / "link.txt").symlink_to(outside / "secret.txt")
    r = client.post("/write", json={"path": "link.txt", "content": "pwned"}, headers=auth())
    assert r.status_code == 403
    assert OUTSIDE_SECRET in (outside / "secret.txt").read_text()


def test_symlink_dir_list_does_not_traverse(client, jail, outside):
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    (jail / "linkdir").symlink_to(outside)
    r = client.post("/list", json={"path": ".", "depth": 4}, headers=auth())
    assert r.status_code == 200
    assert "creds.env" not in r.text
    r = client.post("/list", json={"path": "linkdir"}, headers=auth())
    assert r.status_code == 403


def test_symlink_dir_search_never_reads_outside(client, jail, outside):
    """Regression: os.walk/rglob used to follow a symlinked directory and
    return the contents of files outside the jail."""
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    (jail / "linkdir").symlink_to(outside)
    (jail / "linkfile.txt").symlink_to(outside / "secret.txt")
    r = client.post("/search", json={"pattern": "TOP-SECRET", "regex": False},
                    headers=auth())
    assert r.status_code == 200
    assert OUTSIDE_SECRET not in r.text
    assert r.json()["count"] == 0


def test_symlink_delete_removes_link_not_target(client, jail, outside):
    if os.name == "nt":
        pytest.skip("symlinks need privileges on Windows")
    (jail / "linkdir").symlink_to(outside)
    r = client.post("/delete", json={"path": "linkdir", "recursive": True}, headers=auth())
    assert r.status_code == 200
    assert (outside / "secret.txt").exists(), "deleting a symlink must not delete the target"


# --------------------------------------------------------------------------- #
# 3. the root itself is protected
# --------------------------------------------------------------------------- #
def test_delete_root_refused(client, jail):
    for path in (".", "", "/", str(jail)):
        r = client.post("/delete", json={"path": path, "recursive": True}, headers=auth())
        assert r.status_code in (400, 403), (path, r.text)
    assert (jail / "inside.txt").exists()


def test_move_root_refused(client, jail):
    r = client.post("/move", json={"src": ".", "dst": "sub"}, headers=auth())
    assert r.status_code == 400


def test_move_dir_into_itself_refused(client, jail):
    (jail / "a").mkdir()
    r = client.post("/move", json={"src": "a", "dst": "a/b"}, headers=auth())
    assert r.status_code == 400


def test_write_to_root_refused(client):
    r = client.post("/write", json={"path": ".", "content": "x"}, headers=auth())
    assert r.status_code == 400


# --------------------------------------------------------------------------- #
# 4. authentication
# --------------------------------------------------------------------------- #
BAD_AUTH = [
    {},
    {"Authorization": "Bearer wrong"},
    {"Authorization": "Bearer"},
    {"Authorization": "Bearer "},
    {"Authorization": ""},
    {"Authorization": "Basic dXNlcjpwYXNz"},
    {"Authorization": TOKEN + "x"},
    {"X-Folderhost-Token": "nope"},
    {"X-Folderhost-Token": ""},
]


def test_bad_tokens_rejected(client):
    for header in BAD_AUTH:
        r = client.post("/exec", json={"cmd": "id"}, headers=header)
        assert r.status_code == 401, (header, r.status_code)


def test_token_accepted_in_all_three_forms(client):
    assert client.post("/exec", json={"cmd": "true"}, headers=auth()).status_code == 200
    assert client.post("/exec", json={"cmd": "true"},
                       headers={"X-Folderhost-Token": TOKEN}).status_code == 200
    # bare token, no "Bearer" prefix
    assert client.post("/exec", json={"cmd": "true"},
                       headers={"Authorization": TOKEN}).status_code == 200


def test_lockout_after_repeated_failures(client):
    for _ in range(10):
        client.post("/exec", json={"cmd": "id"},
                    headers={"Authorization": "Bearer wrong"})
    r = client.post("/exec", json={"cmd": "id"}, headers=auth())
    assert r.status_code == 429


def test_spoofed_client_ip_cannot_dodge_lockout(client):
    """Regression: CF-Connecting-IP used to be trusted from any peer, so an
    attacker could rotate the header and never trip the lockout."""
    for i in range(10):
        client.post("/exec", json={"cmd": "id"},
                    headers={"Authorization": "Bearer wrong",
                             "CF-Connecting-IP": f"10.0.0.{i}"})
    r = client.post("/exec", json={"cmd": "id"},
                    headers={"Authorization": "Bearer wrong",
                             "CF-Connecting-IP": "10.9.9.9"})
    assert r.status_code == 429


def test_healthz_open_but_others_closed(client):
    assert client.get("/healthz").status_code == 200
    for route in ("/info",):
        assert client.get(route).status_code == 401


def test_docs_disabled_by_default(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


# --------------------------------------------------------------------------- #
# 5. resource abuse
# --------------------------------------------------------------------------- #
def test_oversized_body_rejected(client):
    big = "A" * 12_000_000
    r = client.post("/write", json={"path": "big.txt", "content": big}, headers=auth())
    assert r.status_code == 413


def test_env_cannot_override_jail_vars(client):
    for name in ("HOME", "TMPDIR", "PWD"):
        r = client.post("/exec", json={"cmd": py("import os;print(os.environ.get('HOME',''))"),
                                       "env": {name: "/root"}}, headers=auth())
        assert r.status_code == 400, (name, r.text)


def test_empty_command_rejected(client):
    assert client.post("/exec", json={"cmd": "   "}, headers=auth()).status_code == 400


def test_timeout_is_clamped(client):
    r = client.post("/exec", json={"cmd": py("import time;time.sleep(30)"),
                                   "timeout": 99999}, headers=auth())
    body = r.json()
    assert body["timed_out"] is True
    assert body["duration_ms"] < 32_000


@pytest.mark.skipif(
    sys.platform == 'win32',
    reason="cmd.exe mangles a long -c expression; the cap itself is "
           "tested platform-independently in test_executor_cap")
def test_output_cap(client):
    client.post("/write", json={"path": "big.py",
                                "content": "print('START' + 'A'*200000 + 'END')\n"},
                headers=auth())
    body = client.post("/exec", json={"cmd": f'"{sys.executable}" big.py'},
                       headers=auth()).json()
    assert body["truncated"] is True, (
        f"exit={body.get('exit_code')} stdout={len(body.get('stdout') or '')}B "
        f"stderr={(body.get('stderr') or '')[:300]!r}")
    assert "START" in body["stdout"] and "END" in body["stdout"]
    assert len(body["stdout"]) <= 4096 + 200


def test_audit_log_written(client, jail, tmp_path):
    log = tmp_path / "audit.log"
    cfg = Config(root=jail, token=TOKEN, audit_log=log)
    c = TestClient(create_app(cfg))
    c.post("/exec", json={"cmd": py("print('audited')")}, headers=auth())
    c.post("/exec", json={"cmd": "echo x"}, headers={"Authorization": "Bearer bad"})
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    actions = [line["action"] for line in lines]
    assert "exec" in actions and "auth_failed" in actions
    assert OUTSIDE_SECRET not in log.read_text()


# --------------------------------------------------------------------------- #
# 6. sandbox plumbing
# --------------------------------------------------------------------------- #
def test_bwrap_missing_raises_clear_error(jail):
    from folderhost import executor

    if executor._bwrap_available():
        pytest.skip("bubblewrap is installed here")
    with pytest.raises(RuntimeError, match="bubblewrap"):
        executor.build_argv("ls", jail, jail, None, "bwrap")


def test_bwrap_argv_shape(jail):
    from folderhost import executor

    if not executor._bwrap_available():
        pytest.skip("bubblewrap not installed")
    argv, use_shell = executor.build_argv("ls", jail, jail, None, "bwrap", network=False)
    assert use_shell is False
    assert "--unshare-all" in argv and "--share-net" not in argv
    assert str(jail) in argv
    assert argv[-3:] == ["-lc", "ls"][-3:] or argv[-1] == "ls"


def test_require_sandbox_refuses_to_start(monkeypatch, jail):
    from folderhost.config import ConfigError, load_config

    if __import__("folderhost.config", fromlist=["x"]).bwrap_available():
        pytest.skip("bubblewrap is installed here")
    monkeypatch.setenv("FOLDERHOST_ROOT", str(jail))
    monkeypatch.setenv("FOLDERHOST_TOKEN", TOKEN)
    monkeypatch.setenv("FOLDERHOST_REQUIRE_SANDBOX", "1")
    with pytest.raises(ConfigError, match="no sandbox is available"):
        load_config()


# --------------------------------------------------------------------------- #
# 7. selftest endpoint tells the truth about confinement
# --------------------------------------------------------------------------- #
def test_selftest_reports_unjailed_when_sandbox_is_none(client):
    r = client.get("/selftest", headers=auth())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sandbox"] == "none"
    assert body["confined"] is False, "with sandbox=none the probes must succeed"
    probes = {c["probe"]: c["confined"] for c in body["checks"]}
    assert probes == {"read_outside": False, "write_outside": False}


def test_selftest_requires_token(client):
    assert client.get("/selftest").status_code == 401
