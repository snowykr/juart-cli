"""Private bootstrap-launched helper. Never execute native tools before containment."""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
from pathlib import Path

from juart._memory_owner import (
    _alive,
    _identity,
    _linux_process,
    _owned,
    _safe_stat,
    _windows,
    _write,
)


def _parent(expected: dict) -> None:
    if sys.platform == "linux" and os.getppid() != expected["pid"]:
        raise RuntimeError("memory owner was lost before launcher registration")
    if not _alive(expected):
        raise RuntimeError("memory owner identity is no longer alive")


def _register(path: Path, operation: str, expected: dict) -> dict:
    record = _owned(path, operation)
    if (
        record["platform"] != sys.platform
        or record["owner"] != expected
        or record["phase"] != "launching"
        or record["child"] is not None
    ):
        raise RuntimeError("memory launch journal does not match its owner")
    record["child"] = _identity()
    record["phase"] = "contained"
    _write(path, record)
    return record


def _failed(path: Path, operation: str, expected: dict) -> None:
    # Called only when native execution is known not to have begun.
    try:
        record = _owned(path, operation)
        if record["owner"] != expected or record["phase"] not in {
            "launching",
            "contained",
            "exec-pending",
        }:
            return
        record["child"] = _identity()
        record["phase"] = "exec-failed"
        _write(path, record)
    except Exception:
        # An unchanged dirty journal is intentionally fail-closed.
        pass


def _linux(path: Path, operation: str, expected: dict, lease: int, argv: list[str]) -> int:
    # Arm before inspecting the owner; checking only before prctl has a death race.
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.restype = ctypes.c_int
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "cannot bind memory child to owner lifetime")
    _parent(expected)
    info = os.fstat(lease)
    _safe_stat(info)
    lock = path.with_suffix(path.suffix + ".lock").lstat()
    if (info.st_dev, info.st_ino) != (lock.st_dev, lock.st_ino):
        raise RuntimeError("launcher lease does not match the memory lock")
    # This PID and birth remain identical across exec of the native tool.
    if _linux_process(os.getpid())[2] != expected["pid"]:
        raise RuntimeError("unexpected memory child parent")
    record = _register(path, operation, expected)
    # The isolated bootstrap already made the startup lease non-inheritable.
    # Keep that invariant here too: registration is durable before exec closes
    # it, and native forked daemons must not retain the coordination lock.
    os.set_inheritable(lease, False)
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
    _parent(expected)
    record["phase"] = "exec-pending"
    _write(path, record)
    os.execvpe(argv[0], argv, os.environ)
    return 1  # exec never returns


class _NativeStartedError(RuntimeError):
    pass


def _win32(
    path: Path, operation: str, expected: dict, lease: int, job: int, argv: list[str]
) -> int:
    windows = _windows()
    if not lease or not job:
        raise RuntimeError("missing inherited memory containment handles")
    _parent(expected)
    # If the owner dies before assignment, our duplicate keeps the job alive.
    # Once assigned, closing the last handle kills us before native execution.
    windows.assign(job)
    windows.close(job)
    _parent(expected)
    record = _register(path, operation, expected)
    record["phase"] = "exec-pending"
    _write(path, record)
    # Do not pass the lease to the vendor. Its lifetime is owned by this launcher,
    # which remains inside the job until after native wait/reap.
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, close_fds=True)
    try:
        record["phase"] = "running"
        _write(path, record)
        return child.wait()
    except BaseException as exc:
        # Parent retains the job and observes our exit. Do not mark exec-failed
        # after Popen: native execution may already have touched hardware.
        try:
            child.kill()
            child.wait(timeout=5)
        except Exception:
            pass  # The retained job/journal still prevents claiming release.
        raise _NativeStartedError(str(exc)) from exc
    # The OS closes the lease when this launcher exits, after native wait.


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 9 or args[7] != "--":
        print("Invalid private memory launcher arguments.", file=sys.stderr)
        return 125
    path = Path(args[0])
    operation = args[1]
    expected = {"pid": int(args[2]), "start": args[3], "boot": args[4]}
    lease, job = int(args[5]), int(args[6])
    native = args[8:]
    try:
        if sys.platform == "linux":
            return _linux(path, operation, expected, lease, native)
        if sys.platform == "win32":
            return _win32(path, operation, expected, lease, job, native)
        raise RuntimeError("unsupported native memory platform")
    except BaseException as exc:
        # Only Linux exec failure and Windows Popen failure can reach here after
        # exec-pending without execution. Running is never downgraded to failed.
        if not isinstance(exc, _NativeStartedError):
            _failed(path, operation, expected)
        print(f"Memory launcher refused execution: {exc}", file=sys.stderr)
        return 125


if __name__ == "__main__":
    raise SystemExit(main())
