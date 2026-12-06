"""Fail-closed hardware leases and native memory ownership.

The memory journal is evidence, not a PID kill list. Linux binds the directly
exec'd native tool, not descendants which deliberately escape its lifetime.
The inherited lease covers unregistered launchers and journal-free UART workers.
On macOS a journal without process identities marks a memory operation as in
progress; the lease alone proves that its first-party holders are gone.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

from juart._private_temp import validate_directory
from juart.backends.base import TransportError

_RECOVERY = (
    "Hardware ownership is busy or uncertain; disconnect the owning juart session "
    "and stop any prior operation before retrying :disconnect."
)
_PHASES = {
    "acquired",
    "launching",
    "contained",
    "exec-pending",
    "running",
    "exec-failed",
    "spawn-failed",
}


def _error(detail: str) -> TransportError:
    return TransportError(f"{detail} {_RECOVERY}", code="release")


def _configuration_error(detail: str) -> TransportError:
    # Where the state lives is the user's setup; no session holds anything to release.
    return TransportError(detail, code="release")


def state_directory() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise _configuration_error("LOCALAPPDATA is unavailable.")
        if not Path(base).is_absolute():
            raise _configuration_error("LOCALAPPDATA must be an absolute path.")
        return Path(base) / "juart"
    base = os.environ.get("XDG_STATE_HOME")
    if base and Path(base).is_absolute():
        return Path(base) / "juart"
    return Path.home() / ".local" / "state" / "juart"


def _state_path(path: Path | None = None) -> Path:
    if path is not None:
        return Path(path).absolute()
    directory = state_directory()
    if not directory.is_absolute():
        raise _configuration_error("Default memory state directory must be an absolute path.")
    return directory / "memory.json"


def _safe_stat(info: os.stat_result, *, directory: bool = False) -> None:
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not valid_type or getattr(info, "st_file_attributes", 0) & 0x400:
        raise _error("Memory state contains a link or non-regular file.")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise _error("Memory state must be private to the current user (0700/0600).")


def _directory(path: Path) -> Path:
    ancestor = path.parent
    missing = []
    while True:
        try:
            ancestor.lstat()
        except FileNotFoundError:
            missing.append(ancestor.name)
            ancestor = ancestor.parent
        else:
            break
    if not missing:
        # Resolving must not silently accept an existing symlink state leaf.
        _safe_stat(ancestor.lstat(), directory=True)
    try:
        directory = validate_directory(ancestor)
        for name in reversed(missing):
            directory = directory / name
            # mkdir(parents=True) gives intermediate directories the umask default, which
            # the validation below then refuses on this run and on every later one.
            directory.mkdir(mode=0o700, exist_ok=True)
        _safe_stat(directory.lstat(), directory=True)
        directory = validate_directory(directory, private_windows=True)
    except OSError as exc:
        variable = "LOCALAPPDATA" if sys.platform == "win32" else "XDG_STATE_HOME"
        raise _configuration_error(
            f"Memory state directory ancestry cannot be trusted: {exc}. Correct the ownership "
            f"and permissions of that directory, or set {variable} to a directory that only "
            "your account can modify."
        ) from exc
    return directory / path.name


def _read(path: Path) -> dict | None:
    try:
        _safe_stat(path.lstat())
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    try:
        _safe_stat(os.fstat(fd))
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(16385)
        if not raw:
            return None
        if len(raw) > 16384:
            raise _error("Memory journal is oversized.")
        record = json.loads(raw)
        _validate(record)
        return record
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise _error("Memory journal is invalid; preserve it for manual recovery.") from exc
    finally:
        os.close(fd)


def _validate_identity(identity: object, platform: str) -> None:
    if not isinstance(identity, dict) or set(identity) != {"pid", "start", "boot"}:
        raise ValueError("invalid process identity")
    if type(identity["pid"]) is not int or identity["pid"] <= 0:
        raise ValueError("invalid PID")
    birth = identity["start"]
    if (
        not isinstance(birth, str)
        or not birth.isascii()
        or not birth.isdigit()
        or str(int(birth)) != birth
        or int(birth) <= 0
    ):
        raise ValueError("invalid process birth")
    if platform == "linux":
        if str(uuid.UUID(identity["boot"])) != identity["boot"]:
            raise ValueError("invalid boot ID")
    elif identity["boot"] != "":
        raise ValueError("invalid Windows boot ID")


def _validate(record: object) -> None:
    if not isinstance(record, dict) or set(record) != {
        "version",
        "platform",
        "operation",
        "owner",
        "child",
        "phase",
        "job",
    }:
        raise ValueError("invalid journal fields")
    if type(record["version"]) is not int or record["version"] != 1:
        raise ValueError("unsupported journal version")
    if record["platform"] not in {"linux", "win32", "darwin"}:
        raise ValueError("unsupported journal")
    if str(uuid.UUID(record["operation"])) != record["operation"]:
        raise ValueError("invalid operation identity")
    if record["phase"] not in _PHASES:
        raise ValueError("invalid phase")
    if record["platform"] == "darwin":
        # Only the shared lease proves release on macOS; no process identity is kept.
        if (record["owner"], record["child"], record["phase"], record["job"]) != (
            None,
            None,
            "acquired",
            None,
        ):
            raise ValueError("invalid macOS journal")
        return
    _validate_identity(record["owner"], record["platform"])
    if record["child"] is not None:
        _validate_identity(record["child"], record["platform"])
        if record["phase"] in {"acquired", "launching", "spawn-failed"}:
            raise ValueError("unexpected launcher identity")
    if record["phase"] in {"contained", "exec-pending", "running", "exec-failed"}:
        if record["child"] is None:
            raise ValueError("missing launcher identity")
    expected_job = "Global\\juart-memory-" + record["operation"]
    if record["job"] != (expected_job if record["platform"] == "win32" else None):
        raise ValueError("invalid job identity")


def _write(path: Path, record: dict) -> None:
    _validate(record)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
            json.dump(record, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(fd)
        # Windows does not permit replacing a file whose CRT descriptor is open.
        os.close(fd)
        fd = None
        os.replace(temporary, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if fd is not None:
            os.close(fd)
        temporary.unlink(missing_ok=True)


def _linux_process(pid: int) -> tuple[dict, str, int]:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    # comm can contain spaces and closing parentheses.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return {"pid": pid, "start": fields[19], "boot": boot}, fields[0], int(fields[1])


def _identity(pid: int | None = None) -> dict:
    pid = os.getpid() if pid is None else pid
    if sys.platform == "linux":
        return _linux_process(pid)[0]
    if sys.platform == "win32":
        return _windows().identity(pid)
    raise _error("Native memory containment supports only Windows and Linux.")


def _alive(identity: dict) -> bool:
    """False only on proven death/reuse; unreadable process evidence raises."""
    try:
        if sys.platform == "linux":
            # Check the boot before /proc/PID, including when the PID is absent.
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if boot != identity["boot"]:
                return False
            current, state, _ = _linux_process(identity["pid"])
            return current == identity and state not in {"Z", "X"}
        if sys.platform == "win32":
            return _windows().alive(identity)
        raise _error("Cannot verify process ownership on this platform.")
    except ProcessLookupError:
        return False
    except FileNotFoundError as exc:
        if sys.platform == "linux" and Path("/proc/sys/kernel/random/boot_id").is_file():
            return False
        raise _error("Process identity is unavailable.") from exc
    except (OSError, ValueError, IndexError) as exc:
        raise _error("Cannot verify process identity.") from exc


class _Lease:
    def __init__(self, path: Path):
        self.fd: int | None = None
        self.handle: int | None = None
        if sys.platform == "win32":
            self.handle = _windows().lease(path)
        elif sys.platform in {"linux", "darwin"}:
            import fcntl

            self.fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                _safe_stat(os.fstat(self.fd))
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                self.close()
                raise
        else:
            raise _error("Native memory containment supports only Windows and Linux.")

    def duplicate(self) -> int:
        if self.handle is not None:
            return _windows().duplicate(self.handle)
        assert self.fd is not None
        return os.dup(self.fd)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.handle is not None:
            _windows().close(self.handle)
            self.handle = None


def _reserve(path: Path) -> tuple[Path, _Lease]:
    path = _directory(path)
    try:
        return path, _Lease(path.with_suffix(path.suffix + ".lock"))
    except OSError as exc:
        raise _error("Hardware is in use or its lease cannot be acquired.") from exc


def _owned(path: Path, operation: str) -> dict:
    record = _read(path)
    if record is None or record["operation"] != operation:
        raise _error("Memory journal ownership changed.")
    return record


def _helper_argv(module: str, lease: int) -> list[str]:
    # Windows venv redirectors may retain inherited handles outside the real
    # interpreter. The base executable and isolated script avoid that leak and
    # never resolve helper imports through CWD, PYTHONPATH or site startup hooks.
    interpreter = sys._base_executable if sys.platform == "win32" else sys.executable
    return [
        interpreter,
        "-I",
        "-S",
        str(Path(__file__).resolve().with_name("_bootstrap.py")),
        module,
        str(lease),
        "--",
    ]


def signal_isolation() -> dict:
    """Process-creation arguments that keep the terminal's signals from a helper.

    Ctrl+C in a cooked-mode window, ``kill -INT -<pgid>`` and the hangup of a
    closed terminal go to the foreground process group. A helper in its own
    session (POSIX) or process group (Windows, where this covers Ctrl+C) leaves
    that group, so only its owner ends it: by protocol, by closing its pipes, or
    by kill. Every helper started this way follows its owner's death by itself:
    workers end on stdin end-of-file or watch their parent, the Linux memory
    launcher holds a parent-death signal and the Windows one a job object.
    Discovery (jtagconfig) has no such tie and is not started this way.

    On POSIX the helper leads a process group of its own. Whatever it starts, such
    as a child of a custom memory script, stays in that group unless it leaves by
    itself, so a memory owner ends the whole group with _end_group().
    """
    if sys.platform == "win32":
        return {"creationflags": 0x00000200}  # CREATE_NEW_PROCESS_GROUP
    return {"start_new_session": True}


def _end_group(pid: int) -> int | None:
    """SIGKILL the process group that the live, unreaped helper ``pid`` leads.

    Returns the group to confirm with _group_ended(), or None when the helper
    leads no group of its own and nothing was signalled. Only a group whose id
    is the helper's PID is signalled, never this process's own group, and only
    before the helper is reaped: afterwards the number may name something else.
    """
    try:
        if os.getpgid(pid) != pid or pid == os.getpgrp():
            return None
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass  # Nothing could be signalled; _group_ended() decides.
    return pid


def _group_running(pgid: int) -> bool:
    """Whether the group has a member that still runs; one that has exited does not count."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS answers this while members that have exited wait to be collected.
        return True
    if sys.platform != "linux":
        return True
    # Linux counts exited members until their parent collects them, which no one
    # may do in a container without an init process.
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            fields = Path(entry.path, "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(fields[2]) == pgid and fields[0] not in {"Z", "X"}:
            return True
    return False


def _group_ended(pgid: int, timeout: float = 1.0) -> bool:
    """Wait for every member of a group ended by _end_group() to be gone."""
    deadline = time.monotonic() + timeout
    while _group_running(pgid):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))
    return True


def _close_handles(handles: list[int]) -> None:
    while handles:
        handle = handles[-1]
        if sys.platform == "win32":
            _windows().close(handle)
        else:
            os.close(handle)
        handles.pop()


def _require_linux_pidfds() -> None:
    fd = None
    try:
        fd = os.pidfd_open(os.getpid())
        signal.pidfd_send_signal(fd, 0)
    except (AttributeError, OSError) as exc:
        raise TransportError(
            "Memory operations require Linux kernel >=5.3 and working pidfds "
            "(pidfd_open and pidfd_send_signal must be permitted).",
            code="release",
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


class HardwareLease:
    """Hardware exclusion without a memory journal or process-killing authority.

    Call spawned() only once creation has resolved, and close() only after the
    caller has waited/reaped every worker or discovery process using this lease.
    The inherited child copy protects hardware even if this parent dies.
    """

    def __init__(self, state_path: Path | None = None):
        self.path = _state_path(state_path)
        self._lease: _Lease | None = None
        self._launch_handles: list[int] = []
        self._process = None
        self._spawn_pending = False
        self._closed = False

    def acquire(self) -> None:
        if self._lease is not None or self._closed:
            raise _error("Hardware lease cannot be reused.")
        self.path, lease = _reserve(self.path)
        try:
            if _read(self.path) is not None:
                raise _error("An unreconciled memory journal blocks hardware access.")
            self._lease = lease
        except BaseException:
            lease.close()
            raise

    def _launch(self, env: dict, *, isolate: bool = True) -> tuple[int, dict]:
        if self._lease is None or self._spawn_pending or self._launch_handles:
            raise _error("Hardware lease is not ready to launch a child.")
        if self._process is not None and self._process.returncode is None:
            raise _error("Hardware child has not been waited/reaped.")
        lease = self._lease.duplicate()
        self._launch_handles.append(lease)
        try:
            kwargs: dict = {"env": env, "close_fds": True}
            if isolate:
                kwargs.update(signal_isolation())
            if sys.platform == "win32":
                startup = subprocess.STARTUPINFO()
                startup.lpAttributeList = {"handle_list": [lease]}
                kwargs["startupinfo"] = startup
            else:
                kwargs["pass_fds"] = (lease,)
        except BaseException:
            _close_handles(self._launch_handles)
            raise
        self._spawn_pending = True
        return lease, kwargs

    def launch_worker(
        self, env: dict, *, module: str = "juart.backends._quartus_worker"
    ) -> tuple[list[str], dict]:
        if module not in {
            "juart.backends._quartus_worker",
            "juart.backends._macos_worker",
            "juart.backends._macos_memory",
        }:
            raise ValueError("unsupported hardware worker module")
        lease, kwargs = self._launch(env)
        try:
            return _helper_argv(module, lease), kwargs
        except BaseException:
            self.spawned(None)
            raise

    def launch_discovery(self, argv: list[str], env: dict) -> tuple[list[str], dict]:
        if not argv or not all(isinstance(arg, str) and "\x00" not in arg for arg in argv):
            raise ValueError("discovery argv must contain non-NUL strings")
        # Unlike the isolated worker bootstrap, native discovery must keep the
        # inherited copy open across exec to protect hardware after parent death.
        # It is a vendor executable with no tie to this process's life, and it
        # holds that copy of the lease, so it stays in the terminal's process
        # group: the signal that ends this process there ends discovery too.
        _, kwargs = self._launch(env, isolate=False)
        return argv, kwargs

    def spawned(self, process=None) -> None:
        """Resolve creation (None means failure), closing parent duplicates."""
        _close_handles(self._launch_handles)
        if not self._spawn_pending:
            return
        self._spawn_pending = False
        self._process = process

    def check_released(self) -> None:
        """Raise unless every child using this lease has been adopted and reaped."""
        if self._spawn_pending:
            raise _error("Hardware child spawn has not been adopted.")
        if self._process is not None and self._process.returncode is None:
            raise _error("Hardware child has not been waited/reaped.")

    def close(self) -> None:
        """Release only after the caller confirms worker/discovery wait/reap."""
        self.check_released()
        if self._lease is not None:
            self._lease.close()
            self._lease = None
        self._process = None
        self._closed = True


class LeasedToolOwner:
    """macOS memory ownership: the first-party tool child holds the inherited lease.

    The tool loads no vendor code and starts no children of its own, so the
    shared hardware lease plus waiting/reaping the adopted process is complete
    release evidence for a run that ends by itself. A custom script can start
    processes; they stay in the tool's process group, which terminate() ends as
    a whole and finish() confirms gone. Once spawned, the tool may have changed
    memory.

    A journal written under the lease before any launch marks the operation as in
    progress. Only finish() clears it, after the child is reaped and while this
    owner can still report the outcome. If the owner dies first, the journal blocks
    later hardware access until reconcile() reports the memory state as unknown.
    """

    def __init__(self, state_path: Path | None = None):
        self._lease = HardwareLease(state_path)
        self._process = None
        self._group: int | None = None
        self._started = False
        self._operation: str | None = None

    def acquire(self) -> None:
        self._lease.acquire()
        try:
            operation = str(uuid.uuid4())
            _write(
                self._lease.path,
                {
                    "version": 1,
                    "platform": "darwin",
                    "operation": operation,
                    "owner": None,
                    "child": None,
                    "phase": "acquired",
                    "job": None,
                },
            )
            self._operation = operation
        except BaseException:
            self._lease.close()
            raise

    def launch(self, argv: list[str], env: dict) -> tuple[list[str], dict]:
        module, *arguments = argv
        if not all(isinstance(arg, str) and "\x00" not in arg for arg in arguments):
            raise ValueError("memory argv must contain non-NUL strings")
        helper, kwargs = self._lease.launch_worker(env, module=module)
        return [*helper, *arguments], kwargs

    def spawned(self, process=None) -> None:
        self._lease.spawned(process)
        if process is not None:
            self._process = process
            self._started = True

    @property
    def started(self) -> bool:
        return self._started

    def terminate(self) -> None:
        if self._process is not None and self._process.returncode is None:
            if sys.platform != "win32":
                # The tool and everything a custom script started.
                self._group = _end_group(self._process.pid) or self._group
            try:
                self._process.kill()
            except ProcessLookupError:
                pass

    def finish(self) -> None:
        """Only after the adopted child (or failed spawn) has been waited/reaped."""
        self._lease.check_released()
        if self._group is not None:
            if not _group_ended(self._group):
                raise _error("Memory tool process group still has live processes.")
            self._group = None
        if self._operation is not None:
            _owned(self._lease.path, self._operation)
            # Cleared while the lease is still held, so no other process can observe
            # hardware access between the operation and its record disappearing.
            self._lease.path.unlink()
            self._operation = None
        self._lease.close()
        self._process = None


class MemoryOwner:
    def __init__(self, state_path: Path | None = None):
        self.path = _state_path(state_path)
        self._lease: _Lease | None = None
        self._job: int | None = None
        self._launch_handles: list[int] = []
        self._operation: str | None = None
        self._pidfd: int | None = None
        self._group: int | None = None
        self._process = None
        self._launcher_argv: tuple[str, ...] | None = None
        self._attempted = False
        self._started = False
        self._finished = False
        self._spawn_pending = False

    def acquire(self) -> None:
        if sys.platform not in {"linux", "win32"}:
            raise _error("Native memory containment supports only Windows and Linux.")
        if self._lease is not None or self._finished:
            raise _error("Memory owner cannot be reused.")
        if sys.platform == "linux":
            _require_linux_pidfds()
        self.path, lease = _reserve(self.path)
        try:
            if _read(self.path) is not None:
                raise _error("An unreconciled memory journal blocks hardware access.")
            operation = str(uuid.uuid4())
            record = {
                "version": 1,
                "platform": sys.platform,
                "operation": operation,
                "owner": _identity(),
                "child": None,
                "phase": "acquired",
                # Global is visible across desktop/SSH logon sessions. Unlike
                # global file mappings/symlinks, jobs need no SeCreateGlobalPrivilege.
                "job": "Global\\juart-memory-" + operation if sys.platform == "win32" else None,
            }
            if sys.platform == "win32":
                self._job = _windows().create_job(record["job"])
            _write(self.path, record)
            self._operation = operation
            self._lease = lease
        except BaseException:
            if self._job is not None:
                _windows().close(self._job)
                self._job = None
            lease.close()
            raise

    def launch(self, argv: list[str], env: dict) -> tuple[list[str], dict]:
        if sys.platform not in {"linux", "win32"}:
            raise _error("Native memory containment supports only Windows and Linux.")
        if self._lease is None or self._attempted or self._operation is None:
            raise _error("Memory owner is not ready to launch.")
        if not argv or not all(isinstance(arg, str) and "\x00" not in arg for arg in argv):
            raise ValueError("memory argv must contain non-NUL strings")
        record = _owned(self.path, self._operation)
        lease = self._lease.duplicate()
        self._launch_handles.append(lease)
        job = 0
        kwargs: dict = {"env": env, "close_fds": True, **signal_isolation()}
        if sys.platform == "win32":
            assert self._job is not None
            job = _windows().duplicate(self._job)
            self._launch_handles.append(job)
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": self._launch_handles.copy()}
            kwargs["startupinfo"] = startup
        else:
            kwargs["pass_fds"] = (lease,)
        owner = record["owner"]
        launcher = [
            *_helper_argv("juart._memory_child", lease),
            str(self.path),
            self._operation,
            str(owner["pid"]),
            owner["start"],
            owner["boot"],
            str(lease),
            str(job),
            "--",
            *argv,
        ]
        record["phase"] = "launching"
        _write(self.path, record)
        self._attempted = True
        self._spawn_pending = True
        self._launcher_argv = tuple(launcher)
        return launcher, kwargs

    def spawned(self, process=None) -> None:
        """Adopt a resolved spawn, including failed spawn (None), and drop duplicates."""
        self._close_launch_handles()
        if not self._spawn_pending:
            return
        self._spawn_pending = False
        if process is None:
            assert self._operation is not None
            record = _owned(self.path, self._operation)
            if record["phase"] != "launching" or record["child"] is not None:
                raise _error("Failed spawn has unexpected launcher evidence.")
            record["phase"] = "spawn-failed"
            _write(self.path, record)
        else:
            # returncode can lag waitpid in an asyncio watcher. Do not open a
            # pidfd here: the numeric PID might already belong to another task.
            self._process = process

    def _close_launch_handles(self) -> None:
        _close_handles(self._launch_handles)

    @property
    def started(self) -> bool:
        if self._finished:
            return self._started
        if self._operation is None:
            return False
        try:
            record = _owned(self.path, self._operation)
            return record["phase"] in {"exec-pending", "running"}
        except (OSError, TransportError):
            return self._attempted

    def terminate(self) -> None:
        if self._lease is None:
            return
        if self._spawn_pending:
            raise _error("Memory spawn has not been adopted.")
        if sys.platform == "win32":
            try:
                if self._job is not None:
                    _windows().terminate(self._job)
            finally:
                # The bootstrap may not yet have assigned itself to the job.
                # Windows Popen/asyncio kill targets its retained process HANDLE.
                if self._process is not None and self._process.returncode is None:
                    try:
                        self._process.kill()
                    except ProcessLookupError:
                        pass
        elif self._process is not None and self._process.returncode is None:
            if self._pidfd is None:
                self._pin_linux_child()
            if self._pidfd is not None:
                if not _pidfd_exited(self._pidfd):
                    # The pinned launcher is alive, so its PID still names its own
                    # group: the native tool and everything a script started.
                    self._group = _end_group(self._process.pid) or self._group
                try:
                    signal.pidfd_send_signal(self._pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        # No journal PID is ever signalled. The caller reaps its adopted child.

    def _pin_linux_child(self) -> None:
        """Pin a registered birth or exact owned bootstrap, never a bare PID."""
        assert self._process is not None and self._operation is not None
        deadline = time.monotonic() + 1.0
        while self._process.returncode is None:
            record = _owned(self.path, self._operation)
            if record["platform"] != "linux" or record["owner"] != _identity():
                raise _error("Memory launcher ownership changed.")
            child = record["child"]
            if child is not None:
                if child["pid"] != self._process.pid:
                    raise _error("Memory launcher PID does not match the adopted process.")
                try:
                    candidate = os.pidfd_open(child["pid"])
                except ProcessLookupError:
                    return
                try:
                    if _pidfd_exited(candidate):
                        return
                    try:
                        current, state, _ = _linux_process(child["pid"])
                    except FileNotFoundError:
                        return
                    # The fd must remain live across reading /proc; otherwise
                    # /proc could describe a replacement after the pinned task died.
                    if _pidfd_exited(candidate):
                        return
                    if current != child:
                        raise _error("Memory launcher process birth no longer matches.")
                    if state in {"Z", "X"}:
                        return
                    self._pidfd = candidate
                    candidate = None
                    return
                finally:
                    if candidate is not None:
                        os.close(candidate)
            else:
                try:
                    candidate = os.pidfd_open(self._process.pid)
                except ProcessLookupError:
                    return
                try:
                    if _pidfd_exited(candidate):
                        return
                    try:
                        _, state, parent = _linux_process(self._process.pid)
                        cmdline = Path(f"/proc/{self._process.pid}/cmdline").read_bytes()
                    except FileNotFoundError:
                        return
                    if _pidfd_exited(candidate):
                        return
                    expected = b"".join(
                        os.fsencode(arg) + b"\x00" for arg in self._launcher_argv or ()
                    )
                    if (
                        record["phase"] == "launching"
                        and parent == os.getpid()
                        and state not in {"Z", "X"}
                        and expected
                        and cmdline == expected
                    ):
                        self._pidfd = candidate
                        candidate = None
                        return
                finally:
                    if candidate is not None:
                        os.close(candidate)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _error("Memory launcher has not committed its process identity.")
            time.sleep(min(0.01, remaining))

    def finish(self) -> None:
        """Only call after waiting/reaping the adopted child (or a failed spawn)."""
        if self._lease is None:
            return
        if self._spawn_pending:
            raise _error("Memory spawn has not been adopted.")
        assert self._operation is not None
        record = _owned(self.path, self._operation)
        if record["owner"] != _identity() or record["platform"] != sys.platform:
            raise _error("Memory owner identity changed.")
        # Windows can publish an exit code before its process HANDLE is signalled.
        # A completed wait/returncode is not by itself proof of kernel rundown.
        deadline = time.monotonic() + (
            1.0 if self._process is not None and self._process.returncode is not None else 0
        )
        while record["child"] is not None and _alive(record["child"]):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _error("Memory launcher or native child is still alive.")
            time.sleep(min(0.01, remaining))
        if self._pidfd is not None:
            if not _pidfd_exited(self._pidfd):
                raise _error("Adopted memory child has not exited.")
        if self._job is not None and not _job_clear(self._job):
            raise _error("Memory job still contains live processes.")
        if self._group is not None:
            if not _group_ended(self._group):
                raise _error("Memory launcher process group still has live processes.")
            self._group = None
        self._started = self.started
        # Check all release evidence before clearing anything.
        self.path.unlink()
        if self._job is not None:
            _windows().close(self._job)
            self._job = None
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None
        self._close_launch_handles()
        self._lease.close()
        self._lease = None
        self._process = None
        self._finished = True


def _pidfd_exited(fd: int) -> bool:
    import select

    poller = select.poll()
    poller.register(fd, select.POLLIN)
    events = poller.poll(0)
    if any(event & (select.POLLNVAL | select.POLLERR) for _, event in events):
        raise _error("Cannot verify memory child pidfd readiness.")
    return bool(events)


def assert_hardware_clear() -> None:
    """Raise unless the lease is free and no journal remains; the lease is not kept.

    Nothing in juart calls this: hardware access goes through the acquire() methods,
    which apply the same gate and keep the lease. The ownership tests use it, in-process
    and from fresh processes, as their oracle for "hardware is released".
    """
    path = _state_path()
    path, lease = _reserve(path)
    try:
        if _read(path) is not None:
            raise _error("An unreconciled memory journal blocks hardware access.")
    finally:
        lease.close()


# Another juart process (or its tool) holds the lease and may still own the record; it
# stays in place and keeps blocking hardware access until then.
_HELD = "Another juart process holds the hardware; its memory operation record remains."
_RECOVERED = "Recovered an interrupted memory operation; its hardware result is unknown."


def reconcile() -> str | None:
    """Explicit recovery only; a free lease alone does not erase process evidence."""
    path = _state_path()
    if sys.platform not in {"linux", "win32"}:
        # An idle CLI may still be used for local editing/shell access on macOS.
        # Never erase a copied native-platform recovery record here.
        record = _read(path)
        if record is None:
            return None
        if sys.platform == "darwin" and record["platform"] == "darwin":
            return _reconcile_darwin(path)
        raise _error("Memory recovery requires the original native platform.")
    path = _directory(path)
    # A session that owns nothing has nothing to recover, whoever holds the lease.
    if _read(path) is None:
        return None
    try:
        lease = _Lease(path.with_suffix(path.suffix + ".lock"))
    except OSError as exc:
        # flock reports a held lease as EWOULDBLOCK, CreateFileW as ERROR_SHARING_VIOLATION.
        if isinstance(exc, BlockingIOError) or getattr(exc, "winerror", None) == 32:
            return _HELD
        raise _error("Hardware is in use or its lease cannot be acquired.") from exc
    job = None
    try:
        # The record read above may have been finished or replaced before the lease was
        # granted; only one read under the lease is evidence.
        record = _read(path)
        if record is None:
            return None
        if record["platform"] != sys.platform:
            raise _error("Memory journal belongs to another platform.")
        if _alive(record["owner"]):
            raise _error("The recorded memory owner is still alive.")
        if record["child"] is not None and _alive(record["child"]):
            raise _error("The recorded memory launcher or native child is still alive.")
        if sys.platform == "win32":
            job = _windows().open_job(record["job"])
            if job is not None and _windows().active(job):
                # Only the unpredictable named containment of a proven-dead owner.
                # A bounded query wait must prove zero before claiming release.
                _windows().terminate(job)
                if not _job_clear(job):
                    raise _error("Prior memory job termination is not yet confirmed.")
        # The lease covers every unregistered launcher. Linux closes it at exec
        # only after committing child birth, so the identity checks above remain
        # mandatory even with a free lease. Windows retains it until child wait.
        path.unlink()
        return _RECOVERED
    finally:
        if job is not None:
            _windows().close(job)
        lease.close()


def _reconcile_darwin(path: Path) -> str | None:
    path = _directory(path)
    try:
        lease = _Lease(path.with_suffix(path.suffix + ".lock"))
    except BlockingIOError:
        return _HELD
    except OSError as exc:
        raise _error("Hardware is in use or its lease cannot be acquired.") from exc
    try:
        record = _read(path)
        if record is None:
            return None
        if record["platform"] != "darwin":
            raise _error("Memory recovery requires the original native platform.")
        # The owner held this lease for the whole operation and its tool child
        # inherited it; holding it now proves both are gone.
        path.unlink()
        return _RECOVERED
    finally:
        lease.close()


def recover_at_startup() -> str | None:
    """reconcile() for a process that has not used the hardware yet.

    Returns the notice only when an interrupted operation was recovered. A refusal
    (a live owner, an unreadable or untrusted state directory, an invalid record) is
    left to the hardware access that follows, which applies the same gate and reports
    it. Without a record nothing is validated, created or locked.
    """
    try:
        _state_path().lstat()
        notice = reconcile()
    except Exception:
        return None
    return notice if notice == _RECOVERED else None


def _job_clear(job: int) -> bool:
    deadline = time.monotonic() + 1.0
    while _windows().active(job):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))
    return True


class _Windows:
    """Small typed Win32 surface; imported lazily so other platforms stay usable."""

    def __init__(self):
        from ctypes import wintypes as w

        self.w = w
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateFileW": (
                w.HANDLE,
                [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE],
            ),
            "CloseHandle": (w.BOOL, [w.HANDLE]),
            "GetCurrentProcess": (w.HANDLE, []),
            "DuplicateHandle": (
                w.BOOL,
                [w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD],
            ),
            "CreateJobObjectW": (w.HANDLE, [w.LPVOID, w.LPCWSTR]),
            "OpenJobObjectW": (w.HANDLE, [w.DWORD, w.BOOL, w.LPCWSTR]),
            "SetInformationJobObject": (w.BOOL, [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]),
            "QueryInformationJobObject": (
                w.BOOL,
                [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPVOID],
            ),
            "AssignProcessToJobObject": (w.BOOL, [w.HANDLE, w.HANDLE]),
            "TerminateJobObject": (w.BOOL, [w.HANDLE, w.UINT]),
            "OpenProcess": (w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
            "GetProcessTimes": (
                w.BOOL,
                [
                    w.HANDLE,
                    ctypes.POINTER(w.FILETIME),
                    ctypes.POINTER(w.FILETIME),
                    ctypes.POINTER(w.FILETIME),
                    ctypes.POINTER(w.FILETIME),
                ],
            ),
            "WaitForSingleObject": (w.DWORD, [w.HANDLE, w.DWORD]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(self.api, name)
            function.restype = result
            function.argtypes = args

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit),
                ("IoInfo", IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong),
                ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", w.DWORD),
                ("TotalProcesses", w.DWORD),
                ("ActiveProcesses", w.DWORD),
                ("TotalTerminatedProcesses", w.DWORD),
            ]

        self.ExtendedLimit = ExtendedLimit
        self.Accounting = Accounting

    def check(self, ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return ok

    def close(self, handle: int) -> None:
        self.check(self.api.CloseHandle(handle))

    def lease(self, path: Path) -> int:
        handle = self.api.CreateFileW(str(path), 0xC0000000, 0, None, 4, 0x00200080, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            _safe_stat(path.lstat())
        except BaseException:
            self.close(handle)
            raise
        return handle

    def duplicate(self, handle: int) -> int:
        result = self.w.HANDLE()
        process = self.api.GetCurrentProcess()
        self.check(
            self.api.DuplicateHandle(process, handle, process, ctypes.byref(result), 0, True, 2)
        )
        return result.value

    def create_job(self, name: str) -> int:
        ctypes.set_last_error(0)
        handle = self.check(self.api.CreateJobObjectW(None, name))
        try:
            if ctypes.get_last_error() == 183:
                raise _error("Memory job name already exists.")
            limits = self.ExtendedLimit()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
            self.check(
                self.api.SetInformationJobObject(
                    handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
                )
            )
            return handle
        except BaseException:
            self.close(handle)
            raise

    def open_job(self, name: str) -> int | None:
        handle = self.api.OpenJobObjectW(0x0004 | 0x0008, False, name)  # QUERY | TERMINATE
        if not handle:
            if ctypes.get_last_error() == 2:
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def assign(self, handle: int) -> None:
        self.check(self.api.AssignProcessToJobObject(handle, self.api.GetCurrentProcess()))

    def active(self, handle: int) -> int:
        accounting = self.Accounting()
        self.check(
            self.api.QueryInformationJobObject(
                handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None
            )
        )
        return accounting.ActiveProcesses

    def terminate(self, handle: int) -> None:
        self.check(self.api.TerminateJobObject(handle, 1))

    def _process(self, pid: int) -> int:
        handle = self.api.OpenProcess(0x1000 | 0x00100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                raise ProcessLookupError(pid)
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def _birth(self, handle: int) -> str:
        values = [self.w.FILETIME() for _ in range(4)]
        self.check(self.api.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)))
        return str((values[0].dwHighDateTime << 32) | values[0].dwLowDateTime)

    def identity(self, pid: int) -> dict:
        handle = self._process(pid)
        try:
            return {"pid": pid, "start": self._birth(handle), "boot": ""}
        finally:
            self.close(handle)

    def alive(self, identity: dict) -> bool:
        try:
            handle = self._process(identity["pid"])
        except ProcessLookupError:
            return False
        try:
            status = self.api.WaitForSingleObject(handle, 0)
            if status == 0:
                return False
            if status != 258:
                raise _error("Cannot query Windows process lifetime.")
            return self._birth(handle) == identity["start"]
        finally:
            self.close(handle)


_win_api: _Windows | None = None


def _windows() -> _Windows:
    global _win_api
    if _win_api is None:
        _win_api = _Windows()
    return _win_api
