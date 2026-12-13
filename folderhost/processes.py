"""Detached, tracked processes - the ``/spawn`` family.

``/exec`` waits for a command and kills its process tree when the request ends,
so ``npm run dev`` or ``uvicorn`` can never survive it.  A spawned process is
different in four ways:

* it is started in its own process group (Windows
  ``CREATE_NEW_PROCESS_GROUP``, POSIX ``start_new_session``) so it outlives the
  request that started it and ignores Ctrl+C aimed at the server;
* its output goes through a pipe this module drains into a log file, so nothing
  can block the launcher and the log stops growing at a fixed size;
* it has a lifetime (``FOLDERHOST_SPAWN_TTL``, an hour by default) and is
  reaped when it runs out;
* it is tracked, so it can be listed, read and killed.

Two limits are worth stating plainly.  The registry is in memory: restart the
server and earlier processes are forgotten, though a crashed server leaves them
running as orphans.  And a spawned process is no more sandboxed than ``/exec``
is - with ``FOLDERHOST_SANDBOX=none`` it has the rights of your user account.
Neither the process cap nor the log cap is a security boundary: the cap counts
spawns, not descendants, and a child that calls ``setsid`` escapes its group.
"""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import executor
from .security import relpath

# Windows process creation flags.
#
# Only CREATE_NEW_PROCESS_GROUP.  DETACHED_PROCESS was tried first and dropped:
# a detached process gets no console, and its redirected stdout never reaches
# the pipe - measured on Windows 11, where the log stayed silent and empty for
# as long as the process ran.  A new process group is enough to survive the
# request, and it also means Ctrl+C in the server's console does not reach the
# child.
_CREATE_NEW_PROCESS_GROUP = 0x00000200

_IS_WINDOWS = os.name == "nt"
_CHUNK = 65_536


class SpawnDisabled(RuntimeError):
    """Raised when ``FOLDERHOST_ALLOW_SPAWN=0`` (the default)."""


class TooManyProcesses(RuntimeError):
    """Raised when the tracked-process cap is reached."""


class UnknownProcess(KeyError):
    """Raised for an id the registry does not know."""


def _clean_name(name: str | None, cmd: str) -> str:
    """A short label.  Never a path, never a log line: control characters out."""
    raw = (name or cmd.strip().split()[0] if cmd.strip() else "process") or "process"
    kept = "".join(ch for ch in str(raw) if ch.isprintable())[:64]
    return kept or "process"


@dataclass
class Spawned:
    id: str
    name: str
    cmd: str
    cwd: Path
    root: Path
    log: Path
    started_at: float
    proc: subprocess.Popen
    ttl_s: int | None = None
    expired: bool = False
    log_state: dict = field(default_factory=lambda: {"written": 0, "truncated": False})

    @property
    def pid(self) -> int | None:
        return self.proc.pid

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    @property
    def exit_code(self) -> int | None:
        return self.proc.poll()

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "pid": self.pid,
            "name": self.name,
            "cmd": self.cmd,
            "cwd": relpath(self.root, self.cwd),
            "started_at": self.started_at,
            "running": self.running,
            "exit_code": self.exit_code,
            "log": relpath(self.root, self.log),
            "age_s": round(time.time() - self.started_at, 3),
            "ttl_s": self.ttl_s,
            "expired": self.expired,
            "log_truncated": self.log_state["truncated"],
        }


class ProcessRegistry:
    """Starts, tracks, reaps and kills the processes behind ``/spawn``."""

    def __init__(self, root: Path, log_dir: Path | None = None,
                 max_processes: int = 5, enabled: bool = False,
                 ttl_s: int | None = 3600, log_bytes: int = 1_048_576) -> None:
        self.root = root.resolve()
        self.log_dir = (log_dir or (self.root / ".folderhost" / "logs")).resolve()
        self.max_processes = max(1, int(max_processes))
        self.enabled = bool(enabled)
        self.ttl_s = int(ttl_s) if ttl_s else None
        self.log_bytes = max(1024, int(log_bytes))
        self._items: dict[str, Spawned] = {}
        self._lock = threading.RLock()
        self._reaper: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ start
    def start(self, cmd: str, cwd: Path, name: str | None = None,
              env_extra: dict[str, str] | None = None,
              shell: str | None = None) -> Spawned:
        if not self.enabled:
            raise SpawnDisabled(
                "spawning is disabled on this server. Set FOLDERHOST_ALLOW_SPAWN=1 "
                "to allow it: a spawned process outlives the request and is not "
                "sandboxed, so it is off unless you ask for it."
            )
        if not cmd or not cmd.strip():
            raise ValueError("cmd must not be empty")

        # Reserve a slot under the lock so concurrent calls cannot all pass the
        # check and then all spawn.
        with self._lock:
            self._reap_once()
            if self.running_count() >= self.max_processes:
                raise TooManyProcesses(
                    f"{self.max_processes} processes are already running "
                    "(FOLDERHOST_MAX_PROCESSES)"
                )
            self.log_dir.mkdir(parents=True, exist_ok=True)
            pid_id = secrets.token_hex(4)
            log_path = self.log_dir / f"{pid_id}.log"
            # Create it here, not in the drain thread: /logs must find a file
            # the instant /spawn returns, even if the child has said nothing.
            try:
                os.close(os.open(log_path, os.O_CREAT | os.O_EXCL
                                 | os.O_WRONLY, 0o600))
            except OSError:
                pass
            env = executor.build_env(self.root, env_extra)

            kwargs: dict = {}
            if _IS_WINDOWS:
                kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True

            try:
                proc = subprocess.Popen(  # noqa: S602 - a shell is the point
                    cmd,
                    shell=True,
                    cwd=str(cwd),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    **kwargs,
                )
            except OSError as exc:
                raise ValueError(f"cannot start: {exc}") from exc

            item = Spawned(
                id=pid_id,
                name=_clean_name(name, cmd),
                cmd=cmd,
                cwd=cwd,
                root=self.root,
                log=log_path,
                started_at=time.time(),
                proc=proc,
                ttl_s=self.ttl_s,
            )
            self._items[pid_id] = item
            threading.Thread(target=self._drain, args=(item,),
                             daemon=True, name=f"folderhost-log-{pid_id}").start()
            self._ensure_reaper()
            return item

    # ------------------------------------------------------------------- logs
    def _drain(self, item: Spawned) -> None:
        """Copy the child's output to its log, stopping at the size cap.

        Reading continues past the cap and the surplus is discarded: the child
        must never block on a full pipe, and the disk must never fill.
        """
        try:
            fd = os.open(item.log, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_BINARY", 0), 0o600)
        except OSError:
            try:
                fd = os.open(item.log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                             | getattr(os, "O_BINARY", 0), 0o600)
            except OSError:
                return
        stream = item.proc.stdout
        if stream is None:
            os.close(fd)
            return
        written = 0
        raw = stream.fileno()
        try:
            while True:
                # os.read, not stream.read: a BufferedReader.read(n) waits for
                # all n bytes or EOF, so a server that prints one line and then
                # idles would never reach the log.  This returns as soon as
                # anything is available.
                try:
                    chunk = os.read(raw, _CHUNK)
                except (BlockingIOError, InterruptedError):
                    continue
                if not chunk:
                    break
                room = self.log_bytes - written
                if room > 0:
                    take = chunk[:room]
                    os.write(fd, take)
                    written += len(take)
                    if len(take) < len(chunk):
                        item.log_state["truncated"] = True
                else:
                    item.log_state["truncated"] = True
                item.log_state["written"] = written
        except (OSError, ValueError):
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def read_log(self, pid_id: str, max_bytes: int = 65_536,
                 tail: bool = True) -> dict:
        item = self.get(pid_id)
        try:
            size = item.log.stat().st_size
        except OSError:
            size = 0
        max_bytes = max(1, int(max_bytes))
        offset = max(0, size - max_bytes) if tail else 0
        try:
            with open(item.log, "rb") as fh:
                fh.seek(offset)
                data = fh.read(max_bytes)
        except OSError:
            data = b""
        return {
            "id": pid_id,
            "content": data.decode("utf-8", "replace"),
            "size": size,
            "truncated": size > len(data) or item.log_state["truncated"],
        }

    # ------------------------------------------------------------------- read
    def running_count(self) -> int:
        return sum(1 for item in self._items.values() if item.running)

    def list(self) -> list[dict]:
        with self._lock:
            self._reap_once()
            return [item.as_dict() for item in
                    sorted(self._items.values(), key=lambda i: i.started_at)]

    def get(self, pid_id: str) -> Spawned:
        with self._lock:
            try:
                return self._items[pid_id]
            except KeyError:
                raise UnknownProcess(pid_id) from None

    # ------------------------------------------------------------------- kill
    def kill(self, pid_id: str, force: bool = False,
             wait_s: float = 5.0) -> dict:
        item = self.get(pid_id)
        if not item.running:
            return {"id": pid_id, "killed": False, "running": False,
                    "exit_code": item.exit_code}

        # Only ever signal a process this registry still sees as running: a
        # bare PID could have been recycled by the OS in the meantime.
        self._signal(item, force)
        if self._wait(item, wait_s):
            return self._killed(pid_id, item)
        if not force:
            self._signal(item, True)
            self._wait(item, wait_s)
        return self._killed(pid_id, item)

    @staticmethod
    def _killed(pid_id: str, item: Spawned) -> dict:
        return {"id": pid_id, "killed": item.proc.poll() is not None,
                "running": item.running, "exit_code": item.exit_code}

    @staticmethod
    def _wait(item: Spawned, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if item.proc.poll() is not None:
                return True
            time.sleep(0.05)
        return item.proc.poll() is not None

    @staticmethod
    def _signal(item: Spawned, force: bool) -> None:
        pid = item.pid
        if pid is None:
            return
        if _IS_WINDOWS:
            # The child has no console of its own to send CTRL_BREAK to, so
            # there is no graceful signal: taskkill is the only option, and
            # "force" only decides whether it gets /F.
            args = ["taskkill", "/T", "/PID", str(pid)]
            if force:
                args.insert(1, "/F")
            try:
                subprocess.run(args, capture_output=True, timeout=15)
            except (OSError, subprocess.SubprocessError):
                pass
            return
        try:
            # start_new_session made the child a process-group leader, so the
            # whole tree goes with one signal - unless a grandchild called
            # setsid, which is documented as a residual risk.
            os.killpg(os.getpgid(pid), signal.SIGKILL if force else signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                item.proc.send_signal(signal.SIGKILL if force else signal.SIGTERM)
            except (ProcessLookupError, OSError):
                pass

    # --------------------------------------------------------------- lifecycle
    def _ensure_reaper(self) -> None:
        if self.ttl_s is None or (self._reaper and self._reaper.is_alive()):
            return
        self._stop.clear()
        self._reaper = threading.Thread(target=self._reap_loop, daemon=True,
                                        name="folderhost-reaper")
        self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop.wait(5.0):
            try:
                self._reap_once()
            except Exception:  # noqa: BLE001 - a reaper must never die
                pass

    def _reap_once(self) -> None:
        if not self.ttl_s:
            return
        now = time.time()
        for item in list(self._items.values()):
            if item.running and now - item.started_at > self.ttl_s:
                item.expired = True
                try:
                    self.kill(item.id, force=True, wait_s=2.0)
                except (UnknownProcess, OSError):
                    pass

    def shutdown(self) -> None:
        """Kill everything this server started.  Called on server shutdown."""
        self._stop.set()
        for item in list(self._items.values()):
            if item.running:
                try:
                    self.kill(item.id, force=True, wait_s=2.0)
                except (UnknownProcess, OSError):
                    pass

    def _evict_finished(self) -> None:
        """Drop the oldest finished entries once the table grows past the cap."""
        finished = [i for i in self._items.values() if not i.running]
        keep = max(self.max_processes, 1) * 2
        while len(self._items) > keep and finished:
            oldest = min(finished, key=lambda i: i.started_at)
            finished.remove(oldest)
            self._items.pop(oldest.id, None)
