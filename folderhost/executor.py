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
    cancelled: bool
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


def _mask_app_dir(bound: list[str], app_dir: Path) -> list[str]:
    """Hide the server's own directory from the jail.

    It holds ``.env`` and therefore the token, and a command runs as the same
    account the server does - so without this it can read its own credential,
    call the API on loopback, and ``/spawn`` its way out of the jail it is
    standing in.  A tmpfs on top is the only way to hide a path bwrap has
    already bound.

    Nothing is masked when the app directory *is* the bound path (hiding it
    would hide the tool) or when it is not under a bound path at all (it is
    already invisible).
    """
    for base in bound:
        try:
            app_dir.relative_to(base)
        except ValueError:
            continue
        if app_dir == Path(base):
            return []
        return ["--tmpfs", str(app_dir)]
    return []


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
        # The server's own directory is masked after the bind, because it holds
        # .env and therefore the token. A command runs as the same account the
        # server does, so without this it can read its own credential, call the
        # API on loopback, and /spawn its way out of the jail it is standing in.
        # A tmpfs on top is the only way to hide a path bwrap has already bound.
        bound = [base for base in ("/usr", "/bin", "/sbin", "/lib", "/lib32",
                                   "/lib64", "/etc", "/opt", "/run")
                 if Path(base).exists()]
        argv += _mask_app_dir(bound, Path(__file__).resolve().parent.parent)
        argv += ["--bind", str(root), str(root), "--chdir", str(cwd)]
        argv += ["--setenv", "HOME", str(root), "--setenv", "TMPDIR", "/tmp"]
        argv += ["--", shell or "/bin/sh", "-lc", cmd]
        return argv, False
    return cmd, True


def run(cmd: str, cwd: Path, root: Path, timeout: int, max_output: int,
        shell: str | None = None, sandbox: str = "none",
        env_extra: dict[str, str] | None = None, network: bool = True,
        stop_event=None) -> ExecResult:
    """Run a command.  ``stop_event`` lets a caller give up on it.

    The API sets it when the client disconnects: without it, an abandoned
    request keeps its concurrency slot - and its process tree - until the
    timeout, which is long enough to take the whole API away from everybody.
    """
    if not cmd or not cmd.strip():
        raise ValueError("cmd must not be empty")

    env = build_env(root, env_extra)
    (root / ".folderhost-tmp").mkdir(parents=True, exist_ok=True)
    argv, use_shell = build_argv(cmd, cwd, root, shell, sandbox, network)

    started = time.monotonic()
    if os.name == "nt":
        result = _run_windows(argv, cwd, env, timeout, max_output, use_shell,
                              stop_event)
    else:
        result = _run_posix(argv, cwd, env, timeout, max_output, use_shell,
                            stop_event)

    exit_code, out, err, timed_out, truncated, cancelled = result
    return ExecResult(
        exit_code=exit_code,
        stdout=out,
        stderr=err,
        duration_ms=int((time.monotonic() - started) * 1000),
        timed_out=timed_out,
        truncated=truncated,
        cancelled=cancelled,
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



class _Capture:
    """Keep the first half and the last half of a stream, drop the middle.

    A failing build says why at the *end* of its output, so keeping only the
    first ``max_output`` bytes is the wrong half.  The middle is dropped and
    replaced by a marker that says how much went missing.
    """

    def __init__(self, limit: int) -> None:
        self.limit = max(2, int(limit))
        self.half = max(1, self.limit // 2)
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0
        self.dropped = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if len(self.head) < self.half:
            take = self.half - len(self.head)
            self.head += chunk[:take]
            chunk = chunk[take:]
        if chunk:
            self.tail += chunk
            excess = len(self.tail) - self.half
            if excess > 0:
                del self.tail[:excess]
                self.dropped += excess

    @property
    def truncated(self) -> bool:
        return self.dropped > 0

    def text(self) -> str:
        if not self.dropped:
            return bytes(self.head + self.tail).decode("utf-8", "replace")
        marker = f"\n… {self.dropped} bytes dropped …\n".encode()
        return (bytes(self.head) + marker + bytes(self.tail)).decode(
            "utf-8", "replace"
        )


def _clip(data: bytes, limit: int) -> tuple[str, bool]:
    """Head+tail for a buffer that arrived whole (the Windows path)."""
    if len(data) <= limit:
        return data.decode("utf-8", "replace"), False
    half = max(1, int(limit) // 2)
    dropped = len(data) - 2 * half
    marker = f"\n… {dropped} bytes dropped …\n".encode()
    return (data[:half] + marker + data[-half:]).decode("utf-8", "replace"), True


def _run_posix(argv, cwd: Path, env: dict[str, str], timeout: int,
               max_output: int, use_shell: bool, stop_event=None):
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

    caps = {"stdout": _Capture(max_output), "stderr": _Capture(max_output)}
    timed_out = False
    cancelled = False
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
        if stop_event is not None and stop_event.is_set() and not exited:
            cancelled = True
            _kill(proc)
            break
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
            caps[key.data].feed(chunk)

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
            caps[name].feed(chunk)
        try:
            stream.close()
        except (OSError, ValueError):
            pass

    return (
        proc.returncode,
        caps["stdout"].text(),
        caps["stderr"].text(),
        timed_out,
        caps["stdout"].truncated or caps["stderr"].truncated,
        cancelled,
    )


def _run_windows(argv, cwd: Path, env: dict[str, str], timeout: int,
                 max_output: int, use_shell: bool, stop_event=None):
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
    cancelled = False
    # Poll rather than block in communicate(): a cancelled request must be
    # able to kill the tree promptly, and communicate() cannot be interrupted.
    deadline = time.monotonic() + timeout
    while True:
        if stop_event is not None and stop_event.is_set():
            cancelled = True
            _kill(proc)
            break
        if proc.poll() is not None:
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill(proc)
            break
        time.sleep(0.1)
    try:
        # Bounded on purpose.  A grandchild that inherited the pipes - a dev
        # server started with `start /b`, a watcher - keeps them open after the
        # shell dies, and an unbounded communicate() here would hang for ever.
        out, err = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError, AttributeError):
                pass
        out, err = b"", b""
    out_text, cut_out = _clip(out, max_output)
    err_text, cut_err = _clip(err, max_output)
    return (
        proc.returncode,
        out_text,
        err_text,
        timed_out,
        cut_out or cut_err,
        cancelled,
    )
