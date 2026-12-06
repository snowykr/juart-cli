"""Native Darwin lock oracles: private files and Python workers, never USB."""

import hashlib
import json
import os
import selectors
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from juart import _memory_owner as ownership
from juart.backends.base import TransportError

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="native Darwin flock lifetime")

# This replaces the worker only inside a disposable installation. Its bootstrap
# is production code; no engine constructor, enumeration or native loading runs.
_WORKER = r"""
import json, os, selectors, subprocess, sys
from pathlib import Path

fd, mode = int(sys.argv[1]), sys.argv[2]
assert not os.get_inheritable(fd)
cable = None
if mode == "both":
    import tempfile
    from juart.backends._macos_usbblaster import UsbBlaster
    tempfile.tempdir = os.environ["JUART_TEST_CABLE_TEMP"]
    cable = UsbBlaster.__new__(UsbBlaster)
    cable._lock_fd = None
    cable.cable_name = "holder serial metadata"
    cable._acquire_lock(0x6001, 12, 34)

def emit(value):
    print(json.dumps(value), flush=True)

emit({"ready": os.getpid(), "inheritable": os.get_inheritable(fd)})
poller = selectors.DefaultSelector()
poller.register(sys.stdin, selectors.EVENT_READ)
try:
    while poller.select(timeout=8):
        line = sys.stdin.readline()
        if not line:
            break
        command = json.loads(line)
        if command == "drop-global":
            os.close(fd)
            fd = None
        elif command == "drop-cable":
            os.close(cable._lock_fd)
            cable._lock_fd = None
        elif command == "exec":
            # Even close_fds=False must not leak the bootstrap's descriptor.
            check = "import os,sys\ntry: os.fstat(int(sys.argv[1]))\nexcept OSError: sys.exit(0)\nsys.exit(1)"
            child = subprocess.run(
                [sys.executable, "-I", "-S", "-c", check, str(fd)],
                close_fds=False, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=dict(os.environ), timeout=3,
            )
            emit({"exec_returncode": child.returncode})
            continue
        elif command == "exit":
            emit({"exiting": os.getpid()})
            break
        elif command != "ping":
            raise AssertionError(command)
        emit({"command": command, "pid": os.getpid()})
finally:
    poller.close()
    if cable is not None and cable._lock_fd is not None:
        os.close(cable._lock_fd)
    if fd is not None:
        os.close(fd)
"""

_OWNER = r"""
import json, os, subprocess, sys
from pathlib import Path
from juart._memory_owner import HardwareLease
state, bootstrap, mode = sys.argv[1:]
lease = HardwareLease(Path(state))
lease.acquire()
argv, kwargs = lease.launch_worker(dict(os.environ), module="juart.backends._macos_worker")
argv[3] = bootstrap
argv.extend([argv[5], mode])
process = subprocess.Popen(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr, **kwargs)
lease.spawned(process)
print(json.dumps({"owner": os.getpid()}), flush=True)
process.wait(timeout=12)
lease.close()
"""


@pytest.fixture
def darwin_state(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    cable_temp = tmp_path / "cable temp"
    cable_temp.mkdir(mode=0o700)
    installed = tmp_path / "installed package" / "juart"
    shutil.copytree(
        Path(ownership.__file__).resolve().parent,
        installed,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (installed / "backends" / "_macos_worker.py").write_text(_WORKER)
    environment = {
        **os.environ,
        "JUART_RUN_HARDWARE": "0",
        "JUART_TEST_CABLE_TEMP": str(cable_temp),
        "PYTHONPATH": str(Path(ownership.__file__).resolve().parent.parent),
    }
    return directory / "memory.json", installed / "_bootstrap.py", environment, cable_temp


def _reply(process):
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        assert selector.select(timeout=5), "worker did not acknowledge before deadline"
    line = process.stdout.readline()
    assert line, "worker closed without acknowledgement"
    return json.loads(line)


def _command(process, command):
    process.stdin.write(json.dumps(command).encode() + b"\n")
    process.stdin.flush()
    return _reply(process)


def _global_available(path):
    # Intentionally only the global lease: a cable lock cannot mask its failure.
    lease = ownership.HardwareLease(path)
    try:
        lease.acquire()
    except TransportError as exc:
        assert exc.code == "release" and "lease" in str(exc)
        return False
    lease.close()
    return True


def _cable_path(root):
    # Independent source-compatible consumer: fixed VID/PID/bus/address, no serial.
    digest = hashlib.sha256(b"09fb:6001:012:034").hexdigest()
    return root / f"intel-jtag-uart-{os.getuid()}" / f"{digest}.lock"


def _cable_available(root, environment):
    # A fresh exec opens only the cable inode; it never requests a juart lease.
    code = (
        "import fcntl,os,sys\n"
        "fd=os.open(sys.argv[1],os.O_RDWR|os.O_NOFOLLOW)\n"
        "try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
        "except BlockingIOError: sys.exit(2)\n"
        "finally: os.close(fd)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, str(_cable_path(root))],
        env=environment,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode in {0, 2}, result.stderr.decode()
    return result.returncode == 0


def _until(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("lock did not become available before deadline")


def _close_streams(process):
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None and not stream.closed:
            stream.close()


@pytest.mark.parametrize("mode", ["global", "both"])
def test_darwin_worker_bootstrap_inheritance_and_confirmed_reap(darwin_state, mode):
    path, bootstrap, environment, cable_temp = darwin_state
    lease = ownership.HardwareLease(path)
    lease.acquire()
    argv, kwargs = lease.launch_worker(environment, module="juart.backends._macos_worker")
    descriptor = kwargs["pass_fds"][0]
    assert not os.get_inheritable(descriptor)
    argv[3] = str(bootstrap)
    argv.extend([str(descriptor), mode])
    process = None
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs
        )
        lease.spawned(process)
        ready = _reply(process)
        assert ready == {"ready": process.pid, "inheritable": False}
        with pytest.raises(OSError):
            os.fstat(descriptor)
        assert not _global_available(path)
        if mode == "both":
            assert not _cable_available(cable_temp, environment)
        assert _command(process, "exec") == {"exec_returncode": 0}
        with pytest.raises(TransportError, match="waited/reaped"):
            lease.close()
        assert _command(process, "exit") == {"exiting": process.pid}
        assert process.wait(timeout=5) == 0
        # Child is confirmed reaped, but the CLI's original still excludes.
        assert not _global_available(path)
        lease.close()
        assert _global_available(path)
        if mode == "both":
            assert _cable_available(cable_temp, environment)
        assert not path.exists()
    finally:
        if process is None:
            lease.spawned(None)
        else:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            _close_streams(process)
        lease.close()


@pytest.mark.parametrize("drop", ["global", "cable"])
def test_darwin_parent_death_independent_lock_negative_controls(darwin_state, drop):
    path, bootstrap, environment, cable_temp = darwin_state
    # The global-only run needs no engine import. The cable run deliberately
    # retains the global lock while its independent cable probe changes outcome.
    mode = "global" if drop == "global" else "both"
    owner = subprocess.Popen(
        [sys.executable, "-c", _OWNER, str(path), str(bootstrap), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        bufsize=0,
    )
    try:
        messages = [_reply(owner), _reply(owner)]
        assert {"owner": owner.pid} in messages
        ready = next(message for message in messages if "ready" in message)
        assert ready["inheritable"] is False
        worker = ready["ready"]
        assert not _global_available(path)
        if drop == "cable":
            assert not _cable_available(cable_temp, environment)
            inode = _cable_path(cable_temp).stat().st_ino
        owner.kill()
        owner.wait(timeout=5)  # Reap the CLI; its worker deliberately survives.
        assert _command(owner, "ping") == {"command": "ping", "pid": worker}
        assert not _global_available(path)
        if drop == "cable":
            assert not _cable_available(cable_temp, environment)
        assert _command(owner, f"drop-{drop}") == {"command": f"drop-{drop}", "pid": worker}
        assert _command(owner, "ping") == {"command": "ping", "pid": worker}
        if drop == "global":
            assert _global_available(path)
        else:
            assert _cable_available(cable_temp, environment)
            assert not _global_available(path)  # Other lock cannot mask this oracle.
            assert _cable_path(cable_temp).stat().st_ino == inode
        assert _command(owner, "exit") == {"exiting": worker}
        # The orphan is not our waitable child on Darwin. Reacquisition proves
        # descriptor release only; the separate fresh test proves actual reap.
        _until(lambda: _global_available(path))
        if drop == "cable":
            _until(lambda: _cable_available(cable_temp, environment))
        assert not path.exists()
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(timeout=5)
        # EOF also releases the bounded fake orphan after an assertion failure.
        _close_streams(owner)


def test_darwin_source_cable_key_ignores_changed_serial_and_preserves_inode(
    darwin_state, monkeypatch
):
    from juart.backends import _macos_usbblaster as usb

    _, _, environment, cable_temp = darwin_state
    monkeypatch.setattr(usb.tempfile, "gettempdir", lambda: str(cable_temp))
    first = usb.CableDescriptor(0x6001, 12, 34, "USB-Blaster", "serial one")
    changed = first._replace(serial="different serial metadata")
    assert first.identity == changed.identity and first.serial != changed.serial
    holder = usb.UsbBlaster.__new__(usb.UsbBlaster)
    holder._lock_fd = None
    holder.cable_name = first.cable_name
    holder._acquire_lock(*first.identity)
    path = _cable_path(cable_temp)
    try:
        inode = path.stat().st_ino
        assert not _cable_available(cable_temp, environment)
        contender = usb.UsbBlaster.__new__(usb.UsbBlaster)
        contender._lock_fd = None
        contender.cable_name = changed.cable_name
        try:
            with pytest.raises(usb.CableError, match="already in use") as error:
                contender._acquire_lock(*changed.identity)
            assert error.value.code == -6
            assert path.stat().st_ino == inode
        finally:
            # The full constructor normally closes this failed acquisition.
            if contender._lock_fd is not None:
                os.close(contender._lock_fd)
                contender._lock_fd = None
    finally:
        os.close(holder._lock_fd)
        holder._lock_fd = None
    assert _cable_available(cable_temp, environment)
    assert path.stat().st_ino == inode


@pytest.mark.parametrize(
    "unsafe", ["lock-symlink", "lock-mode", "lock-directory", "state-symlink", "ancestor"]
)
def test_darwin_hardware_lease_rejects_unsafe_paths_before_journal(tmp_path, unsafe):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    path = state / "memory.json"
    lock = path.with_suffix(".json.lock")
    if unsafe == "lock-symlink":
        target = tmp_path / "target"
        target.write_bytes(b"preserved")
        target.chmod(0o600)
        lock.symlink_to(target)
    elif unsafe == "lock-mode":
        lock.touch(mode=0o600)
        lock.chmod(0o644)
    elif unsafe == "lock-directory":
        lock.mkdir(mode=0o700)
    elif unsafe == "state-symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(state, target_is_directory=True)
        path = alias / "memory.json"
    else:
        state.chmod(0o777)
        path = state / "nested" / "memory.json"
    try:
        with pytest.raises(TransportError):
            ownership.HardwareLease(path).acquire()
        assert not path.exists()
        if unsafe == "lock-symlink":
            assert target.read_bytes() == b"preserved"
        if unsafe == "ancestor":
            assert not path.parent.exists()
    finally:
        state.chmod(0o700)


def test_darwin_hardware_lease_rejects_foreign_descriptor_owner():
    info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=os.getuid() + 1)
    with pytest.raises(TransportError, match="private to the current user"):
        ownership._safe_stat(info)


@pytest.mark.parametrize("contents", [b"malformed", b'{"version":1}', b"x" * 16385])
def test_darwin_dirty_journal_blocks_hardware_without_recovery(tmp_path, monkeypatch, contents):
    path = tmp_path / "memory.json"
    path.write_bytes(contents)
    path.chmod(0o600)
    monkeypatch.setattr(ownership, "state_directory", lambda: tmp_path)
    for action in (
        lambda: ownership.HardwareLease(path).acquire(),
        ownership.assert_hardware_clear,
        ownership.reconcile,
    ):
        with pytest.raises(TransportError, match="journal"):
            action()
        assert path.read_bytes() == contents


# Appended to a disposable copy of the real worker: the production main() and its
# parent watcher run, but the scheduler blocks in a native call that never returns.
_BLOCKED_RUN = r"""

def _blocked_run(self):
    import ctypes
    Path_ = __import__("pathlib").Path
    Path_(os.environ["JUART_TEST_MARKER"]).write_text(str(os.getpid()))
    ctypes.CDLL(None).sleep(3600)  # releases the GIL, like a stuck libusb call


Worker.run = _blocked_run
"""

_BLOCKED_OWNER = r"""
import json, os, subprocess, sys
from pathlib import Path
from juart._memory_owner import HardwareLease
from juart.backends._macos_worker import PARENT_ENV
state, bootstrap = sys.argv[1:]
lease = HardwareLease(Path(state))
lease.acquire()
env = dict(os.environ)
env[PARENT_ENV] = str(os.getpid())
argv, kwargs = lease.launch_worker(env, module="juart.backends._macos_worker")
argv[3] = bootstrap
process = subprocess.Popen(
    argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kwargs
)
lease.spawned(process)
print(json.dumps({"owner": os.getpid(), "worker": process.pid}), flush=True)
process.wait(timeout=60)
lease.close()
"""


def test_darwin_orphaned_worker_blocked_in_native_code_releases_the_lease(tmp_path):
    from juart.backends import _macos_worker as worker

    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    path = state / "memory.json"
    installed = tmp_path / "installed package" / "juart"
    shutil.copytree(
        Path(ownership.__file__).resolve().parent,
        installed,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    module = installed / "backends" / "_macos_worker.py"
    source = module.read_text()
    marker_line = 'if __name__ == "__main__":'
    assert source.count(marker_line) == 1
    module.write_text(source.replace(marker_line, _BLOCKED_RUN + "\n\n" + marker_line))
    marker = tmp_path / "blocked"
    environment = {
        **os.environ,
        "JUART_RUN_HARDWARE": "0",
        "JUART_TEST_MARKER": str(marker),
        "PYTHONPATH": str(installed.parent),
    }
    owner = subprocess.Popen(
        [sys.executable, "-c", _BLOCKED_OWNER, str(path), str(installed / "_bootstrap.py")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )
    worker_pid = None
    try:
        started = json.loads(owner.stdout.readline())
        worker_pid = started["worker"]
        deadline = time.monotonic() + 10
        while not marker.exists():
            assert time.monotonic() < deadline, "worker never reached the native call"
            time.sleep(0.01)
        assert int(marker.read_text()) == worker_pid
        assert not _global_available(path)
        # No signal to the owner's process group or session reaches the worker.
        assert os.getsid(worker_pid) != os.getsid(owner.pid)
        assert os.getpgid(worker_pid) != os.getpgid(owner.pid)
        owner.kill()  # the CLI dies; its worker is stuck inside native code
        owner.wait(timeout=5)
        killed = time.monotonic()
        while not _global_available(path):
            # Without the watcher the worker would hold the lease for an hour.
            assert time.monotonic() - killed < worker.ORPHAN_GRACE + 5, "lease stranded"
            time.sleep(0.05)
        assert time.monotonic() - killed >= worker.ORPHAN_GRACE - 0.5
        with pytest.raises(ProcessLookupError):
            for _ in range(100):
                os.kill(worker_pid, 0)  # orphan reaped by launchd once it exits
                time.sleep(0.05)
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(timeout=5)
        _close_streams(owner)
        if worker_pid is not None:
            try:
                os.kill(worker_pid, 9)
            except ProcessLookupError:
                pass


def test_worker_expected_parent_comes_from_the_launcher(monkeypatch):
    from juart.backends import _macos_worker as worker

    monkeypatch.setenv(worker.PARENT_ENV, "4242")
    assert worker._expected_parent() == 4242
    monkeypatch.delenv(worker.PARENT_ENV)
    assert worker._expected_parent() == os.getppid()
