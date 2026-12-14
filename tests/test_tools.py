"""Phase 6: the closed developer-tool catalogue.

Run with: pytest -q
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config
from folderhost.tools import BY_NAME, ToolError, catalogue, run, summarise_ports

TOKEN = "test-token-1234567890"


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    box = tmp_path / "box"
    box.mkdir()
    if not subprocess.run(["git", "--version"], capture_output=True).returncode == 0:
        pytest.skip("git is not installed")
    for argv in (["git", "init", "-q", "-b", "main"],
                 ["git", "config", "user.email", "t@example.com"],
                 ["git", "config", "user.name", "T"]):
        subprocess.run(argv, cwd=box, check=True, capture_output=True)
    (box / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=box, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=box, check=True,
                   capture_output=True)
    return box


def make(root: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    return TestClient(create_app(Config(root=root, token=TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# the catalogue
# --------------------------------------------------------------------------- #
def test_the_catalogue_is_closed_and_describes_availability():
    listing = catalogue()
    names = {t["name"] for t in listing}
    assert {"git.status", "git.diff", "git.log", "ports"} <= names
    # there is no tool that takes a command
    assert not any("command" in t["name"] or "exec" in t["name"] for t in listing)
    for entry in listing:
        assert entry["kind"] in ("read", "mutate")
        if not entry["available"]:
            assert entry["reason"], "an unavailable tool must say why"


def test_only_one_tool_mutates():
    assert [t.name for t in BY_NAME.values() if t.kind == "mutate"] == ["git.pull"]


def test_an_unknown_tool_is_named(repo):
    with pytest.raises(ToolError) as exc:
        run("rm.everything", {}, repo)
    assert "unknown tool" in str(exc.value)


def test_a_missing_binary_is_reported_not_crashed(repo, monkeypatch):
    import folderhost.tools as tools_module
    monkeypatch.setattr(tools_module.shutil, "which", lambda name: None)
    with pytest.raises(ToolError) as exc:
        run("git.status", {}, repo)
    assert "not installed" in str(exc.value)


# --------------------------------------------------------------------------- #
# running them
# --------------------------------------------------------------------------- #
def test_git_status_reports_the_branch(repo):
    result = run("git.status", {}, repo)
    assert result["ok"] is True
    assert "main" in result["output"]
    assert result["argv"][0] == "git"          # no shell in front of it


def test_git_log_shows_the_commit(repo):
    result = run("git.log", {"count": 5}, repo)
    assert result["ok"] is True and "first" in result["output"]


def test_git_diff_sees_an_edit(repo):
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    result = run("git.diff", {}, repo)
    assert result["ok"] is True and "changed" in result["output"]


def test_a_hostile_ref_is_refused_before_git_sees_it(repo):
    """A ref with a space is not a ref; the guard stops it at the door."""
    with pytest.raises(ToolError):
        run("git.show", {"ref": "main; rm -rf /"}, repo)


def test_a_semicolon_in_a_path_is_one_argument_not_a_command(repo):
    """No shell: a path is a path, however it is spelled."""
    (repo / "a;b.txt").write_text("x\n", encoding="utf-8")
    result = run("git.diff", {"path": "a;b.txt"}, repo)
    assert result["argv"][-1] == "a;b.txt"     # passed through as one element
    assert result["argv"][0] == "git"


def test_an_option_shaped_ref_is_refused_before_git_sees_it(repo):
    with pytest.raises(ToolError):
        run("git.show", {"ref": "--upload-pack=touch /tmp/x"}, repo)


def test_a_timeout_is_reported(repo, monkeypatch):
    import folderhost.tools as tools_module
    slow = tools_module.Tool("slow", "sleeps", "read", "git",
                             lambda args: ["git", "--version"], timeout=0)
    monkeypatch.setitem(tools_module.BY_NAME, "slow", slow)
    result = run("slow", {}, repo)
    assert result["ok"] is False and result["timed_out"] is True


def test_ports_are_parsed_into_sockets():
    if os.name == "nt":
        # netstat -ano -p TCP: proto, local, foreign, state, pid
        text = ("  Proto  Local Address          Foreign Address        State           PID\n"
                "  TCP    0.0.0.0:22             0.0.0.0:0              LISTENING       4242\n")
        rows = summarise_ports(text)
        assert rows == [{"proto": "tcp", "local": "0.0.0.0:22", "pid": "4242"}]
    else:
        # ss -ltnp: state, recv-q, send-q, local, peer, process
        text = ("State  Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
                "LISTEN 0      128    0.0.0.0:22         0.0.0.0:*\n")
        rows = summarise_ports(text)
        assert rows == [{"proto": "tcp", "local": "0.0.0.0:22", "process": ""}]


# --------------------------------------------------------------------------- #
# over HTTP
# --------------------------------------------------------------------------- #
def test_tools_lists_the_catalogue(repo):
    body = make(repo).post("/tools", json={}, headers=auth()).json()
    assert {t["name"] for t in body["tools"]} >= {"git.status", "git.log"}


def test_tool_runs_a_read_tool(repo):
    body = make(repo).post("/tool", json={"name": "git.status"}, headers=auth()).json()
    assert body["ok"] is True and "main" in body["output"]


def test_an_unknown_tool_over_http_is_404(repo):
    assert make(repo).post("/tool", json={"name": "nope"},
                           headers=auth()).status_code == 404


def test_a_mutating_tool_waits_for_approval(repo):
    client = make(repo, approvals=True, approval_timeout=1)
    response = client.post("/tool", json={"name": "git.pull"}, headers=auth())
    # nobody clicked within a second, and the default is deny
    assert response.status_code == 403


def test_a_mutating_tool_runs_when_the_gate_is_off(repo):
    # no remote configured, so git pull fails — but it *ran*, which is the point
    body = make(repo).post("/tool", json={"name": "git.pull"}, headers=auth()).json()
    assert body["name"] == "git.pull"
    assert body["ok"] is False and "remote" in body["output"].lower()


def test_a_reader_is_refused_a_mutating_tool_by_role(repo):
    client = make(repo, named_tokens=(f"alice:alice-token-1234567890:viewer",))
    response = client.post("/tool", json={"name": "git.pull"},
                           headers={"Authorization": "Bearer alice-token-1234567890"})
    assert response.status_code == 403
    assert "cannot" in response.json()["detail"]
