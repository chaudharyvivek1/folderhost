"""Tests for the friendly layer: .env handling, the tunnel URL scrape, the
handover text, and one real end-to-end launch on a local port."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from folderhost import envfile, launcher


# --------------------------------------------------------------------------- #
# .env parsing / creation
# --------------------------------------------------------------------------- #
def test_parse_env_shapes(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# a comment\n"
        "\n"
        "FOLDERHOST_ROOT=D:\\Vivek\\box\n"
        "export FOLDERHOST_TOKEN='abc123'\n"
        'FOLDERHOST_PORT="8787"\n'
        "FOLDERHOST_MAX_TIMEOUT=300  # trailing comment\n"
        "not a pair\n"
        "=nothing\n"
    )
    values = envfile.parse(path.read_text())
    assert values["FOLDERHOST_ROOT"] == "D:\\Vivek\\box"
    assert values["FOLDERHOST_TOKEN"] == "abc123"
    assert values["FOLDERHOST_PORT"] == "8787"
    assert values["FOLDERHOST_MAX_TIMEOUT"] == "300"
    assert "not a pair" not in values


def test_parse_keeps_hash_inside_quotes(tmp_path):
    values = envfile.parse('FOLDERHOST_TOKEN="a#b"')
    assert values["FOLDERHOST_TOKEN"] == "a#b"


def test_ensure_env_creates_a_usable_file(tmp_path):
    path = tmp_path / ".env"
    values, created = launcher.ensure_env(path, root=str(tmp_path / "box"), port=9999)
    assert created is True
    assert path.exists()
    text = path.read_text()
    assert "THE FOLDER" in text and "THE PASSWORD" in text
    assert values["FOLDERHOST_PORT"] == "9999"
    assert len(values["FOLDERHOST_TOKEN"]) >= 32
    # the file round-trips through our own parser
    assert envfile.read(path)["FOLDERHOST_TOKEN"] == values["FOLDERHOST_TOKEN"]


def test_ensure_env_never_overwrites_an_existing_password(tmp_path):
    path = tmp_path / ".env"
    first, _ = launcher.ensure_env(path, root=str(tmp_path / "box"))
    path.write_text(path.read_text().replace(
        f"FOLDERHOST_TOKEN={first['FOLDERHOST_TOKEN']}", "FOLDERHOST_TOKEN=mine"))
    second, created = launcher.ensure_env(path)
    assert created is False
    assert second["FOLDERHOST_TOKEN"] == "mine"


def test_ensure_env_fills_missing_keys_without_losing_comments(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# my notes\nFOLDERHOST_ROOT=/tmp/x\n")
    values, created = launcher.ensure_env(path)
    assert created is False
    assert values["FOLDERHOST_TOKEN"]
    assert "# my notes" in path.read_text()
    assert "FOLDERHOST_TOKEN=" in path.read_text()


# --------------------------------------------------------------------------- #
# tunnel URL scraping
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("line,expected", [
    ("2026-11-25T16:00:00Z INF |  https://random-words-here-1234.trycloudflare.com  |",
     "https://random-words-here-1234.trycloudflare.com"),
    ("INF Your quick Tunnel has been created! Visit it at https://abc-def-ghi.trycloudflare.com",
     "https://abc-def-ghi.trycloudflare.com"),
    ("INF |  https://a1.trycloudflare.com  |", "https://a1.trycloudflare.com"),
])
def test_tunnel_url_is_scraped(line, expected):
    match = launcher.TUNNEL_URL.search(line)
    assert match and match.group(0) == expected


def test_tunnel_url_ignores_unrelated_lines():
    assert launcher.TUNNEL_URL.search("INF cloudflared 2026.1.0 starting") is None
    assert launcher.TUNNEL_URL.search("https://example.com") is None


# --------------------------------------------------------------------------- #
# handover text
# --------------------------------------------------------------------------- #
def test_handover_contains_url_token_and_payload():
    text = launcher.render_handover(
        url="https://x.trycloudflare.com", token="tok_123", root="/home/me/box",
        sandbox="none", confined=False, exec_ok=True, exec_detail="exit 0",
    )
    assert "https://x.trycloudflare.com" in text
    assert "TERMINAL TEST: PASSED" in text
    assert "/exec" in text
    assert "NOT confined" in text
    # the secret is hidden by default
    assert "tok_123" not in text
    assert "hidden" in text


def test_handover_can_show_the_token_when_asked():
    text = launcher.render_handover(
        url="https://x.trycloudflare.com", token="tok_123", root="/box",
        sandbox="none", confined=False, exec_ok=True, exec_detail="exit 0",
        show_token=True,
    )
    assert "tok_123" in text
    assert "Authorization: Bearer tok_123" in text


def test_handover_says_failed_when_exec_failed():
    text = launcher.render_handover(
        url="https://x.trycloudflare.com", token="t", root="/box",
        sandbox="none", confined=None, exec_ok=False, exec_detail="request failed",
    )
    assert "TERMINAL TEST: FAILED" in text


def test_write_handover_creates_both_files(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path / "state")
    launcher.write_handover("https://x.trycloudflare.com", "tok", "/box", "HANDOVER")
    assert (tmp_path / "state" / "handover.txt").read_text().strip() == "HANDOVER"
    prompt = (tmp_path / "state" / "ai-prompt.md").read_text()
    assert "https://x.trycloudflare.com" in prompt and "tok" in prompt
    assert "/exec" in prompt


# --------------------------------------------------------------------------- #
# end to end: real server process, real HTTP, real exec
# --------------------------------------------------------------------------- #
def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_launcher_end_to_end_local(tmp_path):
    """Start `python -m folderhost serve`, then prove the terminal works."""
    port = _free_port()
    box = tmp_path / "box"
    box.mkdir()
    (box / "hello.txt").write_text("hi\n")
    token = "launcher-e2e-token-123456"

    env = {**os.environ,
           "FOLDERHOST_ROOT": str(box),
           "FOLDERHOST_TOKEN": token,
           "FOLDERHOST_PORT": str(port)}
    project = Path(launcher.__file__).resolve().parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "folderhost", "serve", "--log-level", "error"],
        cwd=str(project), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        assert launcher.wait_health(url, token, timeout=40), "server did not start"

        ok, detail = launcher.check_terminal(url, token)
        assert ok, detail

        confined, sandbox = launcher.check_confined(url, token)
        # Which sandbox is available is a property of the machine, not of the
        # code: a CI runner with bubblewrap installed reports "bwrap". What must
        # hold is that the answer is a known one and that "confined" agrees.
        assert sandbox in ("none", "bwrap", "sandbox-exec", "docker")
        assert confined is (sandbox != "none")

        info = launcher.http_json(url, token, "/info", method="GET")
        assert info["root"] == str(box.resolve())
    finally:
        launcher._stop(proc)


# --------------------------------------------------------------------------- #
# doctor: the report must be useful and must never contain the password
# --------------------------------------------------------------------------- #
def test_doctor_report_never_leaks_the_token(tmp_path, monkeypatch):
    from folderhost import doctor

    env_path = tmp_path / ".env"
    secret = "SUPER-SECRET-TOKEN-value-1234567890"
    env_path.write_text(
        f"FOLDERHOST_ROOT={tmp_path / 'box'}\n"
        f"FOLDERHOST_TOKEN={secret}\n"
        "FOLDERHOST_PORT=8799\n"
    )
    (tmp_path / "box").mkdir()
    (tmp_path / "box" / "hello.txt").write_text("hi")
    monkeypatch.setattr(doctor, "ENV_PATH", env_path)

    report, ok = doctor.build_report()
    assert secret not in report
    assert f"set, {len(secret)} characters (not shown)" in report
    assert "hello.txt" in report
    assert "CLOSED" in report          # nothing is listening on 8799
    assert not ok


def test_doctor_flags_a_missing_env(tmp_path, monkeypatch):
    from folderhost import doctor

    monkeypatch.setattr(doctor, "ENV_PATH", tmp_path / "nope.env")
    report, ok = doctor.build_report()
    assert ok is False
    assert "MISSING" in report
    assert "python -m folderhost up" in report


# --------------------------------------------------------------------------- #
# finding a cloudflared the user already downloaded (e.g. D:\cloudflared)
# --------------------------------------------------------------------------- #
def test_find_cloudflared_in_a_folder(tmp_path):
    exe = tmp_path / "cloudflared.exe"
    exe.write_text("")
    assert launcher.find_cloudflared(str(tmp_path)) == str(exe)


def test_find_cloudflared_with_the_downloaded_name(tmp_path):
    exe = tmp_path / "cloudflared-windows-amd64.exe"
    exe.write_text("")
    assert launcher.find_cloudflared(str(tmp_path)) == str(exe)


def test_find_cloudflared_explicit_file_path(tmp_path):
    exe = tmp_path / "whatever.exe"
    exe.write_text("")
    assert launcher.find_cloudflared(str(exe)) == str(exe)


def test_find_cloudflared_bad_path_falls_back_to_path_lookup(tmp_path):
    import shutil

    assert launcher.find_cloudflared(str(tmp_path / "missing")) in (
        None, shutil.which("cloudflared"))


# --------------------------------------------------------------------------- #
# the note that explains *why* cloudflared was not found
# --------------------------------------------------------------------------- #
def test_resolve_cloudflared_explains_an_empty_folder(tmp_path):
    path, note = launcher.resolve_cloudflared(str(tmp_path))
    assert path is None
    assert "is a folder, but it holds no cloudflared* file" in note
    assert "nothing" in note


def test_resolve_cloudflared_lists_what_the_folder_actually_has(tmp_path):
    (tmp_path / "cloudflared-windows-amd64.tgz").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    path, note = launcher.resolve_cloudflared(str(tmp_path))
    assert path is None
    assert "cloudflared-windows-amd64.tgz" in note
    assert "notes.txt" in note


def test_resolve_cloudflared_explains_a_missing_path(tmp_path):
    (tmp_path / "cloudflared-windows-amd64.zip").write_text("x")
    path, note = launcher.resolve_cloudflared(str(tmp_path / "cloudflared" / "cloudflared.exe"))
    assert path is None
    assert "does not exist" in note
    # the nearest existing folder is listed, so the user sees what they do have
    assert "cloudflared-windows-amd64.zip" in note


def test_resolve_cloudflared_finds_the_exe_inside_a_folder(tmp_path):
    exe = tmp_path / "cloudflared.exe"
    exe.write_text("")
    path, note = launcher.resolve_cloudflared(str(tmp_path))
    assert path == str(exe) and note == ""


# --------------------------------------------------------------------------- #
# rotate: new password, written to .env, never printed
# --------------------------------------------------------------------------- #
def test_rotate_changes_the_password_and_keeps_the_rest(tmp_path, capsys):
    path = tmp_path / ".env"
    path.write_text(
        "# my notes\n"
        "FOLDERHOST_ROOT=D:\\Vivek\\box\n"
        "FOLDERHOST_TOKEN=old-token-value-1234567890\n"
        "FOLDERHOST_PORT=8787\n"
    )
    old = envfile.read(path)["FOLDERHOST_TOKEN"]

    assert launcher.rotate_token(path) == 0
    out = capsys.readouterr().out
    values = envfile.read(path)

    assert values["FOLDERHOST_TOKEN"] != old
    assert len(values["FOLDERHOST_TOKEN"]) >= 32
    assert values["FOLDERHOST_ROOT"] == "D:\\Vivek\\box"
    assert values["FOLDERHOST_PORT"] == "8787"
    assert "# my notes" in path.read_text()
    # the secret must not appear in the output
    assert values["FOLDERHOST_TOKEN"] not in out
    assert "not shown" in out


def test_rotate_show_prints_it_when_asked(tmp_path, capsys):
    path = tmp_path / ".env"
    path.write_text("FOLDERHOST_ROOT=/tmp/x\nFOLDERHOST_TOKEN=old-token-value-1234567890\n")
    assert launcher.rotate_token(path, show=True) == 0
    out = capsys.readouterr().out
    assert envfile.read(path)["FOLDERHOST_TOKEN"] in out


def test_rotate_creates_the_file_when_missing(tmp_path):
    path = tmp_path / ".env"
    assert launcher.rotate_token(path) == 0
    assert envfile.read(path)["FOLDERHOST_TOKEN"]


# --------------------------------------------------------------------------- #
# the tunnel output filter: keep the signal, drop the pre-check noise
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("line", [
    "2026-11-25T16:49:56Z INF |  https://banners-behavioral-hung-many.trycloudflare.com  |",
    "2026-11-25T16:49:57Z INF Registered tunnel connection connIndex=0 location=bom08",
    "2026-11-25T16:49:56Z INF |  Your quick Tunnel has been created! Visit it at ...",
    "2026-11-25T16:50:00Z ERR failed to connect to origin: connection refused",
    "2026-11-25T16:50:00Z WRN something looks off",
])
def test_tunnel_filter_keeps_what_matters(line):
    assert launcher.tunnel_line_matters(line) is True


@pytest.mark.parametrize("line", [
    "2026-11-25T16:49:56Z INF Version 2026.9.1 (Checksum 2837888)",
    "2026-11-25T16:49:56Z INF GOOS: windows, GOVersion: go1.26.8, GoArch: amd64",
    "2026-11-25T16:49:56Z INF ICMP proxy will use 192.168.1.3 as source for IPv4",
    "2026-11-25T16:49:56Z INF Cannot determine default configuration path.",
    "2026-11-25T16:49:56Z INF |  DNS Resolution    region1.v2.argotunnel.com  PASS  |",
    "2026-11-25T16:49:56Z INF |  SUMMARY: Environment is healthy.  |",
])
def test_tunnel_filter_drops_the_noise(line):
    assert launcher.tunnel_line_matters(line) is False


# --------------------------------------------------------------------------- #
# share: publish one folder, refuse to publish secrets
# --------------------------------------------------------------------------- #
def test_share_refuses_a_folder_holding_dot_env(tmp_path, capsys):
    (tmp_path / ".env").write_text("FOLDERHOST_TOKEN=secret\n")
    (tmp_path / "index.html").write_text("<h1>hi</h1>")
    code = launcher.share(str(tmp_path), port=8911)
    out = capsys.readouterr().out
    assert code == 1
    assert "Refusing" in out and ".env" in out
    assert "secret" not in out


def test_share_refuses_folderhost_state_and_keys(tmp_path, capsys):
    (tmp_path / ".folderhost").mkdir()
    (tmp_path / "server.pem").write_text("key")
    code = launcher.share(str(tmp_path), port=8912)
    out = capsys.readouterr().out
    assert code == 1
    assert ".folderhost" in out and "server.pem" in out


def test_share_rejects_a_missing_folder(tmp_path, capsys):
    assert launcher.share(str(tmp_path / "nope"), port=8913) == 1
    assert "Not a folder" in capsys.readouterr().err


def test_risky_entries_ignores_normal_files(tmp_path):
    (tmp_path / "index.html").write_text("x")
    (tmp_path / "style.css").write_text("x")
    (tmp_path / "data.json").write_text("x")
    assert launcher.risky_entries(tmp_path) == []


def test_share_serves_a_clean_folder(tmp_path):
    """The static server really serves the file; no tunnel in this test."""
    import urllib.request

    (tmp_path / "index.html").write_text("<h1>hello from the test</h1>")
    port = 8914
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        if not launcher._wait_port(port, 25):
            # The reason matters more than the assertion: on a CI runner the
            # errno and the child's own message are the only clues.
            import socket as _socket
            try:
                _socket.create_connection(("127.0.0.1", port), timeout=2).close()
                detail = "connected on a second attempt"
            except OSError as exc:
                detail = f"{type(exc).__name__}: {exc}"
            try:
                _, err = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                err = b"(child still running)"
            raise AssertionError(
                f"static server did not start on port {port}: {detail}; "
                f"child stderr={err.decode('utf-8', 'replace')[:400]!r}")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
            assert response.status == 200
            assert b"hello from the test" in response.read()
    finally:
        launcher._stop(proc)


# --------------------------------------------------------------------------- #
# the live check: real 200, real 404, and an honest reason when it cannot reach
# --------------------------------------------------------------------------- #
def test_http_status_reports_200_from_a_real_server(tmp_path):
    (tmp_path / "index.html").write_text("<h1>ok</h1>")
    port = 8921
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--directory", str(tmp_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher._wait_port(port, 20)
        status, size, reason = launcher._http_status(
            f"http://127.0.0.1:{port}/", timeout=10, settle=0)
        assert status == 200 and size > 0 and reason == ""
    finally:
        launcher._stop(proc)


def test_http_status_reports_404_as_a_status_not_a_failure(tmp_path):
    (tmp_path / "index.html").write_text("x")
    port = 8922
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--directory", str(tmp_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher._wait_port(port, 20)
        status, size, reason = launcher._http_status(
            f"http://127.0.0.1:{port}/missing.html", timeout=10, settle=0)
        assert status == 404 and reason == ""
    finally:
        launcher._stop(proc)


def test_http_status_explains_an_unreachable_host():
    status, size, reason = launcher._http_status(
        "http://127.0.0.1:9/", timeout=2, settle=0)
    assert status is None and size == 0
    assert reason and reason != "no response"      # a real error string, not a shrug


# --------------------------------------------------------------------------- #
# an empty folder is served as a listing, and share should say so
# --------------------------------------------------------------------------- #
def test_has_index_detects_a_page(tmp_path):
    assert launcher.has_index(tmp_path) is False
    (tmp_path / "index.html").write_text("<h1>x</h1>")
    assert launcher.has_index(tmp_path) is True


def test_has_index_accepts_htm(tmp_path):
    (tmp_path / "index.htm").write_text("<h1>x</h1>")
    assert launcher.has_index(tmp_path) is True


def test_has_index_ignores_other_files(tmp_path):
    (tmp_path / "about.html").write_text("<h1>x</h1>")
    assert launcher.has_index(tmp_path) is False


def test_empty_folder_returns_a_listing_not_a_404(tmp_path):
    """Documents the surprise: 200 + ~250 bytes of auto-generated listing."""
    port = 8925
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--directory", str(tmp_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher._wait_port(port, 20)
        status, size, reason = launcher._http_status(
            f"http://127.0.0.1:{port}/", timeout=10, settle=0)
        assert status == 200 and reason == ""
        assert 100 < size < 1000          # a listing, not a real page
    finally:
        launcher._stop(proc)


# --------------------------------------------------------------------------- #
# page: the built-in index.html, written without pasting anything
# --------------------------------------------------------------------------- #
def test_write_page_creates_a_real_page(tmp_path, capsys):
    code = launcher.write_page(str(tmp_path))
    out = capsys.readouterr().out
    target = tmp_path / "index.html"
    assert code == 0 and target.is_file()
    text = target.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>")
    assert "{{FOLDER}}" not in text                 # placeholder was filled in
    assert str(tmp_path) in text
    assert str(target) in out
    assert "python -m folderhost share" in out


def test_write_page_creates_the_folder(tmp_path):
    target = tmp_path / "box" / "site"
    assert launcher.write_page(str(target)) == 0
    assert (target / "index.html").is_file()


def test_write_page_refuses_to_clobber(tmp_path, capsys):
    (tmp_path / "index.html").write_text("mine", encoding="utf-8")
    assert launcher.write_page(str(tmp_path)) == 1
    assert "already exists" in capsys.readouterr().out
    assert (tmp_path / "index.html").read_text() == "mine"


def test_write_page_force_replaces(tmp_path):
    (tmp_path / "index.html").write_text("mine", encoding="utf-8")
    assert launcher.write_page(str(tmp_path), force=True) == 0
    assert (tmp_path / "index.html").read_text().startswith("<!DOCTYPE html>")


def test_written_page_is_served_with_a_real_size(tmp_path):
    """The end the user cares about: no more 256-byte listing."""
    import urllib.request

    launcher.write_page(str(tmp_path))
    port = 8931
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--directory", str(tmp_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher._wait_port(port, 20)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
            body = response.read()
        assert response.status == 200
        assert len(body) > 2000, "still a directory listing?"
        assert b"It works." in body
    finally:
        launcher._stop(proc)


# --------------------------------------------------------------------------- #
# demo: write, run, fail, fix, re-run - through the API only
# --------------------------------------------------------------------------- #
def test_demo_end_to_end_against_a_live_server(tmp_path, capsys):
    """The claim the product makes, tested for real: an agent can write a file,
    run it, see the failure, fix it, and get a pass - all over HTTP."""
    port = _free_port()
    box = tmp_path / "box"
    box.mkdir()
    token = "demo-e2e-token-1234567890"

    env = {**os.environ,
           "FOLDERHOST_ROOT": str(box),
           "FOLDERHOST_TOKEN": token,
           "FOLDERHOST_PORT": str(port)}
    project = Path(launcher.__file__).resolve().parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "folderhost", "serve", "--log-level", "error"],
        cwd=str(project), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert launcher.wait_health(f"http://127.0.0.1:{port}", token, timeout=40)
        code = launcher.demo(base_url=f"http://127.0.0.1:{port}", token=token)
        out = capsys.readouterr().out
        assert code == 0, out
        assert "ALL PASSED" in out
        assert out.count("PASS") >= 6
        assert "FAIL" not in out
        # the agent really did write the file into the jail
        script = box / "folderhost-demo" / "calc.py"
        assert script.is_file()
        assert "a + b" in script.read_text()      # the fixed version survived
    finally:
        launcher._stop(proc)


def test_token_command_prints_the_live_token(tmp_path, monkeypatch, capsys):
    from folderhost import __main__ as cli

    path = tmp_path / ".env"
    path.write_text("FOLDERHOST_ROOT=/tmp/x\nFOLDERHOST_TOKEN=live-token-abcdef123456\n")
    monkeypatch.setattr(launcher, "ENV_PATH", path)
    assert cli.main(["token"]) == 0
    assert capsys.readouterr().out.strip() == "live-token-abcdef123456"


def test_token_new_generates_without_saving(tmp_path, monkeypatch, capsys):
    from folderhost import __main__ as cli

    path = tmp_path / ".env"
    path.write_text("FOLDERHOST_TOKEN=live-token-abcdef123456\n")
    monkeypatch.setattr(launcher, "ENV_PATH", path)
    assert cli.main(["token", "--new"]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed and printed != "live-token-abcdef123456"
    assert envfile.read(path)["FOLDERHOST_TOKEN"] == "live-token-abcdef123456"
