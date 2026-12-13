"""Command execution with a timeout, an output cap and an optional OS sandbox.

The jail (see :mod:`folderhost.security`) decides which *paths* the API may name.
It cannot stop a shell command from reading ``/etc/passwd`` - that needs a real
sandbox.  Two modes:

* ``FOLDERHOST_SANDBOX=none``  - commands run as your user, with the jail folder
  as the working directory and HOME.  Fast, works everywhere.
* ``FOLDERHOST_SANDBOX=bwrap`` - Linux only, needs the ``bubblewrap`` package.
  The process sees the jail folder writable, the system read-only, an empty
  /tmp, and nothing else.  This is what you want on a machine exposed to the
  internet.
"""

from __future__ import annotations

import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ExecResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool
    truncated: bool
    command: str
    cwd: str
    sandbox: str


# Environment variables passed through to the child.  Everything else is
# dropped so an API caller cannot inherit your shell's secrets.
#
# The Windows block is not cosmetic: Winsock needs SystemRoot to load its
# service provider, so without it every networked program inside /exec dies
# with WinError 10106 - "The requested service provider could not be loaded
# or initialized" - including pip, git, curl and python's urllib.
_PASSTHROUGH = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "TMPDIR",
    "PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX", "JAVA_HOME", "GOPATH",
    "CARGO_HOME", "NODE_PATH", "NVM_DIR", "SSH_AUTH_SOCK",
    # Windows
    "SystemRoot", "SYSTEMROOT", "windir", "SystemDrive", "ComSpec",
    "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER",
    "NUMBER_OF_PROCESSORS", "ProgramFiles", "ProgramFiles(x86)",
    "ProgramW6432", "CommonProgramFiles", "ProgramData", "APPDATA",
    "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "PUBLIC",
    "ALLUSERSPROFILE", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
)

_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Vars the jail sets itself; letting a caller override them would break the
# working-directory / HOME assumptions the jail relies on.
_RESERVED_ENV = {"HOME", "TMPDIR", "TMP", "TEMP", "PWD", "FOLDERHOST"}


def build_env(root: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _PASSTHROUGH:
        value = os.environ.get(key)
        if value:
            env[key] = value
    env.setdefault("PATH", _DEFAULT_PATH)
    scratch = str(root / ".folderhost-tmp")
    env["HOME"] = str(root)
    env["TMPDIR"] = scratch      # POSIX
    env["TMP"] = scratch         # Windows
    env["TEMP"] = scratch        # Windows
    env["PWD"] = str(root)
    env["FOLDERHOST"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        for key, value in extra.items():
            if not isinstance(key, str) or not key.isidentifier():
                raise ValueError(f"invalid env var name: {key!r}")
            if key.upper() in _RESERVED_ENV:
                raise ValueError(
                    f"{key} is managed by folderhost and cannot be overridden"
                )
            env[key] = str(value)
    return env


def _bwrap_available() -> bool:
    return sys.platform.startswith("linux") and shutil.which("bwrap") is not None


def build_argv(cmd: str, cwd: Path, root: Path, shell: str | None,
               sandbox: str, network: bool = True) -> tuple[list[str] | str, bool]:
    """Return (argv_or_command_string, use_shell)."""
    if sandbox == "bwrap":
        if not _bwrap_available():
            raise RuntimeError(
                "FOLDERHOST_SANDBOX=bwrap but bubblewrap is not installed. "
                "Install it (apt install bubblewrap / dnf install bubblewrap) "
                "or set FOLDERHOST_SANDBOX=none."
            )
        argv = ["bwrap", "--die-with-parent", "--unshare-all"]
        if network:
            # Needed for pip install / npm install / git fetch.
            argv.append("--share-net")
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        for base in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64",
                     "/etc", "/opt", "/run"):
            if Path(base).exists():
                argv += ["--ro-bind", base, base]
        argv += ["--bind", str(root), str(root), "--chdir", str(cwd)]
        argv += ["--setenv", "HOME", str(root), "--setenv", "TMPDIR", "/tmp"]
        argv += ["--", shell or "/bin/sh", "-lc", cmd]
        return argv, False
    return cmd, True


def run(cmd: str, cwd: Path, root: Path, timeout: int, max_output: int,
        shell: str | None = None, sandbox: str = "none",
        env_extra: dict[str, str] | None = None, network: bool = True) -> ExecResult:
    if not cmd or not cmd.strip():
        raise ValueError("cmd must not be empty")

    env = build_env(root, env_extra)
    (root / ".folderhost-tmp").mkdir(parents=True, exist_ok=True)
    argv, use_shell = build_argv(cmd, cwd, root, shell, sandbox, network)

    started = time.monotonic()
    if os.name == "nt":
        result = _run_windows(argv, cwd, env, timeout, max_output, use_shell)
    else:
        result = _run_posix(argv, cwd, env, timeout, max_output, use_shell)

    exit_code, out, err, timed_out, truncated = result
    return ExecResult(
        exit_code=exit_code,
        stdout=out,
        stderr=err,
        duration_ms=int((time.monotonic() - started) * 1000),
        timed_out=timed_out,
        truncated=truncated,
        command=cmd,
        cwd=str(cwd),
        sandbox=sandbox,
    )


def _kill(proc: subprocess.Popen) -> None:
    """Kill the whole tree, not just the shell we started."""
    try:
        if os.name != "nt":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_posix(argv, cwd: Path, env: dict[str, str], timeout: int,
               max_output: int, use_shell: bool):
    proc = subprocess.Popen(
        argv,
        shell=use_shell,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None and proc.stderr is not None

    sel = selectors.DefaultSelector()
    for stream, name in ((proc.stdout, "stdout"), (proc.stderr, "stderr")):
        os.set_blocking(stream.fileno(), False)
        sel.register(stream, selectors.EVENT_READ, name)

    buffers: dict[str, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    truncated = False
    timed_out = False
    exited = False
    open_streams = 2
    deadline = time.monotonic() + timeout
    hard_deadline = deadline

    while open_streams > 0:
        now = time.monotonic()
        if not exited and proc.poll() is not None:
            # Main process is done; children may still hold the pipes open.
            exited = True
            hard_deadline = min(deadline, now + 2.0)
        if now >= hard_deadline:
            if not exited:
                timed_out = True
            _kill(proc)
            break
        for key, _ in sel.select(min(hard_deadline - now, 0.25)):
            stream = key.fileobj
            try:
                chunk = os.read(stream.fileno(), 65536)
            except BlockingIOError:
                continue
            except OSError:
                chunk = b""
            if not chunk:
                sel.unregister(stream)
                open_streams -= 1
                continue
            total += len(chunk)
            if total <= max_output:
                buffers[key.data] += chunk
            else:
                truncated = True

    sel.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    # Drain whatever is already buffered in the pipes without blocking.  A
    # grandchild that escaped the process group can hold a pipe open forever,
    # and a blocking read() here would hang the whole request.
    for stream, name in ((proc.stdout, "stdout"), (proc.stderr, "stderr")):
        drain_until = time.monotonic() + 0.5
        while time.monotonic() < drain_until:
            try:
                chunk = os.read(stream.fileno(), 65536)
            except (BlockingIOError, OSError, ValueError):
                break
            if not chunk:
                break
            total += len(chunk)
            if total <= max_output:
                buffers[name] += chunk
            else:
                truncated = True
        try:
            stream.close()
        except (OSError, ValueError):
            pass

    return (
        proc.returncode,
        buffers["stdout"].decode("utf-8", "replace"),
        buffers["stderr"].decode("utf-8", "replace"),
        timed_out,
        truncated,
    )


def _run_windows(argv, cwd: Path, env: dict[str, str], timeout: int,
                 max_output: int, use_shell: bool):
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        argv,
        shell=use_shell,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill(proc)
        out, err = proc.communicate()
    truncated = len(out) + len(err) > max_output
    return (
        proc.returncode,
        out[:max_output].decode("utf-8", "replace"),
        err[:max_output].decode("utf-8", "replace"),
        timed_out,
        truncated,
    )
