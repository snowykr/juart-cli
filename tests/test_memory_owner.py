"""Ownership tests use Python sleepers, never Quartus or physical hardware."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from juart import _memory_child as child
from juart import _memory_owner as ownership
from juart.backends.base import TransportError

NATIVE = sys.platform in {"linux", "win32"}
BOOT = "63adc168-a0fe-4205-bf4f-746aa114e5c8"


@pytest.fixture
def journal(monkeypatch, tmp_path):
    """Journal/protocol checks do not require a native containment platform."""
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    monkeypatch.setattr(signal, "SIGKILL", getattr(signal, "SIGKILL", 9), raising=False)
    monkeypatch.setattr(ownership, "state_directory", lambda: tmp_path)
    identity = {"pid": 123, "start": "456", "boot": BOOT}
    monkeypatch.setattr(ownership, "_identity", lambda pid=None: identity.copy())
    monkeypatch.setattr(child, "_identity", lambda pid=None: identity.copy())
    monkeypatch.setattr(ownership, "_alive", lambda value: value == identity)
    locked = set()

    class Lease:
        def __init__(self, path):
            if path in locked:
                raise BlockingIOError("lease is held")
            self.path = path
            self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            locked.add(path)

        def duplicate(self):
            return os.dup(self.fd)

        def close(self):
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
                locked.remove(self.path)

    monkeypatch.setattr(ownership, "_Lease", Lease)
    return tmp_path / "memory.json", identity, locked


def test_idle_reconcile_on_unsupported_platform_is_a_noop(monkeypatch, tmp_path):
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    monkeypatch.setattr(ownership, "state_directory", lambda: tmp_path)
    assert ownership.reconcile() is None
    assert list(tmp_path.iterdir()) == []


def test_unsupported_platform_preserves_native_recovery_record(journal, monkeypatch):
    path, _, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    with pytest.raises(TransportError, match="original native platform"):
        ownership.reconcile()
    assert path.exists()
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    owner.finish()


def test_acquire_journals_before_launch_and_serializes_hardware(journal):
    path, _, locked = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    assert ownership._read(path)["phase"] == "acquired"
    assert not owner.started
    with pytest.raises(TransportError, match="lease"):
        ownership.MemoryOwner().acquire()
    with pytest.raises(TransportError, match="lease"):
        ownership.assert_hardware_clear()
    owner.finish()
    assert not owner.started
    assert not locked
    assert not path.exists()
    assert path.with_suffix(".json.lock").exists()  # Never unlink the lock inode.
    ownership.assert_hardware_clear()


def test_launch_contract_failed_spawn_closes_duplicates_and_is_not_started(journal):
    path, identity, _ = journal
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    argv, kwargs = owner.launch(["native", "argument with spaces"], {"ONLY": "value"})
    assert argv[:3] == [sys.executable, "-m", "juart._memory_child"]
    assert argv[3:8] == [str(path), ownership._read(path)["operation"], "123", "456", BOOT]
    assert argv[-3:] == ["--", "native", "argument with spaces"]
    assert kwargs["env"] == {"ONLY": "value"}
    assert kwargs["close_fds"] is True
    descriptor = kwargs["pass_fds"][0]
    assert os.fstat(descriptor)
    assert ownership._read(path)["owner"] == identity
    assert not owner.started  # Native entry requires a committed exec-pending record.
    with pytest.raises(TransportError, match="adopted"):
        owner.finish()
    owner.spawned(None)
    with pytest.raises(OSError):
        os.fstat(descriptor)
    assert not owner.started
    owner.finish()
    assert not owner.started


def test_finish_waits_for_process_rundown_after_exit_code(journal, monkeypatch):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    record["child"] = {**identity, "pid": 456}
    record["phase"] = "running"
    ownership._write(path, record)
    owner._process = SimpleNamespace(returncode=1)
    liveness = iter([True, False])
    monkeypatch.setattr(ownership, "_alive", lambda value: next(liveness))
    sleeps = []
    monkeypatch.setattr(ownership.time, "sleep", sleeps.append)
    owner.finish()
    assert len(sleeps) == 1
    assert not path.exists()


def test_finish_retains_journal_and_lease_for_live_child(journal, monkeypatch):
    path, identity, locked = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    record.update(phase="exec-pending", child={**identity, "pid": 124})
    ownership._write(path, record)
    monkeypatch.setattr(ownership, "_alive", lambda value: True)
    with pytest.raises(TransportError, match="still alive"):
        owner.finish()
    assert path.exists() and locked
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    owner.finish()
    assert owner.started  # Cached after the journal is gone.
    assert not path.exists() and not locked


def test_clean_exec_failure_remains_not_started(journal):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    record.update(phase="exec-failed", child={**identity, "pid": 124})
    ownership._write(path, record)
    owner.finish()
    assert not owner.started


def test_dirty_gate_never_implicitly_reconciles(journal, monkeypatch):
    path, _, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    owner._lease.close()  # Simulate lost cleanup / owner death.
    owner._lease = None
    with pytest.raises(TransportError, match="unreconciled"):
        ownership.assert_hardware_clear()
    with pytest.raises(TransportError, match="unreconciled"):
        ownership.MemoryOwner().acquire()
    with pytest.raises(TransportError, match="owner is still alive"):
        ownership.reconcile()
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    assert "unknown" in ownership.reconcile()
    ownership.assert_hardware_clear()
    assert ownership.reconcile() is None
    assert not path.exists()


def test_reconcile_refuses_live_child_even_with_free_lock(journal, monkeypatch):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    record.update(phase="exec-pending", child={**identity, "pid": 124})
    ownership._write(path, record)
    owner._lease.close()
    owner._lease = None
    monkeypatch.setattr(ownership, "_alive", lambda value: value["pid"] == 124)
    with pytest.raises(TransportError, match="child is still alive"):
        ownership.reconcile()
    assert path.exists()


@pytest.mark.parametrize(
    "corruption",
    [
        b"{",
        b"null",
        b"[]",
        b"x" * 16385,
        b'{"version":1}',
    ],
)
def test_invalid_journal_blocks_gate_and_recovery(journal, corruption):
    path, _, _ = journal
    path.write_bytes(corruption)
    path.chmod(0o600)
    for action in (ownership.assert_hardware_clear, ownership.reconcile):
        with pytest.raises(TransportError, match="journal"):
            action()
        assert path.read_bytes() == corruption


def test_reconcile_does_not_kill_a_reused_pid(journal, monkeypatch):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    record.update(phase="exec-pending", child={**identity, "pid": 124})
    ownership._write(path, record)
    owner._lease.close()
    owner._lease = None
    # Same numeric PIDs now belong to different process births. No PID signalling.
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    monkeypatch.setattr(os, "kill", Mock(side_effect=AssertionError("must not kill by PID")))
    monkeypatch.setattr(
        signal,
        "pidfd_send_signal",
        Mock(side_effect=AssertionError("no adopted child")),
        raising=False,
    )
    assert ownership.reconcile()
    os.kill.assert_not_called()
    signal.pidfd_send_signal.assert_not_called()


def test_linux_identity_compares_boot_and_birth(monkeypatch):
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    expected = {"pid": 123, "start": "456", "boot": BOOT}
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: BOOT)
    monkeypatch.setattr(
        ownership, "_linux_process", lambda pid: ({**expected, "start": "457"}, "S", 1)
    )
    assert not ownership._alive(expected)
    monkeypatch.setattr(ownership, "_linux_process", lambda pid: (expected.copy(), "Z", 1))
    assert not ownership._alive(expected)
    monkeypatch.setattr(ownership, "_linux_process", lambda pid: (expected.copy(), "S", 1))
    assert ownership._alive(expected)
    assert not ownership._alive({**expected, "boot": "0941e451-222e-4b88-a74c-bba0428cb43b"})


@pytest.mark.parametrize("evidence", ["matching", "reused-birth", "dead-before", "dead-after"])
def test_linux_terminate_pins_only_verified_registered_birth(journal, monkeypatch, evidence):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    owner.launch(["native"], {})
    process = SimpleNamespace(pid=456, returncode=None)
    opener = Mock(return_value=901)
    monkeypatch.setattr(os, "pidfd_open", opener, raising=False)
    owner.spawned(process)
    opener.assert_not_called()  # returncode None does not imply an unreaped PID.
    record = ownership._read(path)
    registered = {**identity, "pid": process.pid}
    record.update(phase="exec-pending", child=registered)
    ownership._write(path, record)
    current = {**registered, "start": "999"} if evidence == "reused-birth" else registered
    monkeypatch.setattr(
        Path,
        "read_bytes",
        Mock(side_effect=AssertionError("registered birth must not fall back to argv")),
    )
    monkeypatch.setattr(ownership, "_linux_process", lambda pid: (current, "S", os.getpid()))
    polls = [True] if evidence == "dead-before" else [False, evidence == "dead-after"]
    monkeypatch.setattr(ownership, "_pidfd_exited", Mock(side_effect=polls))
    send = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send, raising=False)
    close = os.close
    closed = []
    monkeypatch.setattr(os, "close", lambda fd: closed.append(fd) if fd == 901 else close(fd))
    if evidence == "reused-birth":
        with pytest.raises(TransportError, match="birth no longer matches"):
            owner.terminate()
    else:
        owner.terminate()
    opener.assert_called_once_with(456)
    if evidence == "matching":
        send.assert_called_once_with(901, signal.SIGKILL)
        assert owner._pidfd == 901
        assert not closed
    else:
        send.assert_not_called()
        assert owner._pidfd is None
        assert closed == [901]
    owner._pidfd = None  # Fake descriptor; no native fd to close.
    process.returncode = -9
    owner.finish()


@pytest.mark.parametrize("argv_matches", [True, False])
def test_linux_unregistered_bootstrap_requires_exact_private_argv(
    journal, monkeypatch, argv_matches
):
    owner = ownership.MemoryOwner()
    owner.acquire()
    argv, _ = owner.launch(["native"], {})
    process = SimpleNamespace(pid=456, returncode=None)
    owner.spawned(process)
    monkeypatch.setattr(os, "pidfd_open", Mock(return_value=901), raising=False)
    monkeypatch.setattr(ownership, "_pidfd_exited", lambda fd: False)
    monkeypatch.setattr(ownership, "_linux_process", lambda pid: ({}, "S", os.getpid()))
    cmdline = b"".join(os.fsencode(arg) + b"\x00" for arg in argv)
    monkeypatch.setattr(Path, "read_bytes", lambda path: cmdline if argv_matches else b"other\x00")
    ticks = iter([0.0, 2.0])
    monkeypatch.setattr(ownership.time, "monotonic", lambda: next(ticks, 2.0))
    send = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send, raising=False)
    close = os.close
    monkeypatch.setattr(os, "close", lambda fd: None if fd == 901 else close(fd))
    if argv_matches:
        owner.terminate()
        send.assert_called_once_with(901, signal.SIGKILL)
    else:
        with pytest.raises(TransportError, match="not committed"):
            owner.terminate()
        send.assert_not_called()
    owner._pidfd = None
    process.returncode = -9
    owner.finish()


@pytest.mark.parametrize("reported_exit", [True, False])
def test_linux_unregistered_exited_bootstrap_never_signalled(journal, monkeypatch, reported_exit):
    owner = ownership.MemoryOwner()
    owner.acquire()
    owner.launch(["native"], {})
    process = SimpleNamespace(pid=456, returncode=125 if reported_exit else None)
    owner.spawned(process)
    opener = Mock(side_effect=ProcessLookupError)
    monkeypatch.setattr(os, "pidfd_open", opener, raising=False)
    send = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send, raising=False)
    owner.terminate()
    assert opener.call_count == (0 if reported_exit else 1)
    send.assert_not_called()
    process.returncode = 125
    owner.finish()


def test_windows_job_handle_contract_and_uncertain_release(journal, monkeypatch):
    path, identity, _ = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    identity["boot"] = ""
    windows = SimpleNamespace(
        create_job=Mock(return_value=700),
        duplicate=Mock(return_value=701),
        close=Mock(),
        active=Mock(return_value=1),
        terminate=Mock(),
    )
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    monkeypatch.setattr(subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    monkeypatch.setattr(ownership.sys, "executable", "venv-redirector-python")
    monkeypatch.setattr(ownership.sys, "_base_executable", "actual-cpython")
    owner = ownership.MemoryOwner()
    owner.acquire()
    environment = {"PYTHONPATH": "existing-import-path", "OTHER": "retained"}
    argv, kwargs = owner.launch(["native"], environment)
    assert argv[:3] == ["actual-cpython", "-m", "juart._memory_child"]
    package_parent = str(Path(ownership.__file__).resolve().parent.parent)
    assert kwargs["env"] == {
        "PYTHONPATH": package_parent + os.pathsep + "existing-import-path",
        "OTHER": "retained",
    }
    assert environment == {"PYTHONPATH": "existing-import-path", "OTHER": "retained"}
    handles = kwargs["startupinfo"].lpAttributeList["handle_list"]
    lease = handles[0]
    assert handles == [lease, 701]
    assert argv[9] == "701"
    assert kwargs["close_fds"] is True and "pass_fds" not in kwargs

    # Fake Win32 close must actually close the mocked POSIX lease duplicate.
    def close(handle):
        if handle == lease:
            os.close(handle)

    windows.close.side_effect = close
    process = SimpleNamespace(pid=456, returncode=None, kill=Mock())
    owner.spawned(process)
    owner.terminate()
    windows.terminate.assert_called_once_with(700)
    process.kill.assert_called_once_with()
    process.returncode = -9
    with pytest.raises(TransportError, match="job still contains"):
        owner.finish()
    assert path.exists()
    windows.active.return_value = 0
    owner.finish()
    assert not path.exists()
    windows.close.assert_any_call(701)
    windows.close.assert_any_call(700)


def test_windows_reconcile_only_terminates_dead_owners_named_job(journal, monkeypatch):
    path, identity, _ = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    identity["boot"] = ""
    windows = SimpleNamespace(
        create_job=Mock(return_value=700),
        close=Mock(),
        open_job=Mock(return_value=701),
        active=Mock(side_effect=[2, 0]),
        terminate=Mock(),
    )
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = ownership._read(path)
    owner._lease.close()
    owner._lease = None
    with pytest.raises(TransportError, match="owner is still alive"):
        ownership.reconcile()
    windows.open_job.assert_not_called()
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    assert ownership.reconcile()
    windows.open_job.assert_called_once_with(record["job"])
    windows.terminate.assert_called_once_with(701)
    windows.close.assert_any_call(701)


def test_launcher_parent_mismatch_never_invokes_native(journal, monkeypatch):
    path, identity, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    argv, _ = owner.launch(["native"], {})
    exec_native = Mock(side_effect=AssertionError("native must never execute"))
    monkeypatch.setattr(os, "execvpe", exec_native)
    monkeypatch.setattr(
        child.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=Mock(return_value=0))
    )
    monkeypatch.setattr(child, "_parent", Mock(side_effect=RuntimeError("lost owner")))
    assert child.main(argv[3:]) == 125
    exec_native.assert_not_called()
    assert ownership._read(path)["phase"] == "exec-failed"
    # A resolved real child, not a failed spawn, wrote the failure evidence.
    owner.spawned(SimpleNamespace(returncode=125))
    # Fixture's identity represents the owner; launcher PID is mocked identical.
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    owner.finish()
    assert not owner.started


def _until(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("native containment condition was not reached before deadline")


@pytest.fixture
def native_state(monkeypatch, tmp_path):
    if not NATIVE:
        pytest.skip("native containment requires Windows or Linux")
    directory = tmp_path / "state" / "juart"
    monkeypatch.setattr(ownership, "state_directory", lambda: directory)
    environment = os.environ.copy()
    environment["XDG_STATE_HOME"] = str(directory.parent)
    environment["LOCALAPPDATA"] = str(directory.parent)
    source = str(Path(__file__).resolve().parents[1] / "src")
    environment["PYTHONPATH"] = source + os.pathsep + environment.get("PYTHONPATH", "")
    return directory / "memory.json", environment, tmp_path


_OWNER_SCRIPT = r"""
import json, os, subprocess, sys, time
from pathlib import Path
from juart._memory_owner import MemoryOwner
state, ready, tool_marker, mode, release = map(Path, sys.argv[1:])
if str(mode) == "venv":
    sys.executable = os.environ["JUART_TEST_VENV_PYTHON"]
    assert Path(sys.executable).is_file()
    assert not os.path.samefile(sys.executable, sys._base_executable)
owner = MemoryOwner(state)
owner.acquire()
code = "import json,sys,time; from pathlib import Path; from juart._memory_owner import _identity; assert sys.stdin.read() == ''; Path(sys.argv[1]).write_text(json.dumps(_identity())); time.sleep(60)"
if str(mode) == "lost-cleanup":
    code = "pass"
environment = dict(os.environ)
if str(mode) == "venv":
    # The base launcher must import this installation even without an existing
    # PYTHONPATH or the venv's site-packages in its interpreter search path.
    environment.pop("PYTHONPATH", None)
argv, kwargs = owner.launch([sys.executable, "-c", code, str(tool_marker)], environment)
if str(mode) == "delayed":
    wrapper = "import runpy,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text('ready'); deadline=time.monotonic()+8\nwhile not Path(sys.argv[2]).exists() and time.monotonic()<deadline: time.sleep(.01)\nsys.argv=['juart._memory_child',*sys.argv[3:]]; runpy.run_module('juart._memory_child',run_name='__main__')"
    argv = [sys.executable, "-c", wrapper, str(ready), str(release), *argv[3:]]
process = subprocess.Popen(argv, **kwargs)
owner.spawned(process)
if str(mode) == "venv":
    ready.write_text(json.dumps({
        "spawn_pid": process.pid,
        "owner_python": sys.executable,
        "launcher_python": argv[0],
        "native_python": argv[-4],
    }))
elif str(mode) != "delayed":
    ready.write_text(str(process.pid))
if str(mode) == "lost-cleanup":
    process.wait(timeout=8)
    os._exit(0)
process.wait(timeout=20)
"""


def _start_owner(native_state, mode="normal"):
    path, env, directory = native_state
    ready, marker, release = [directory / name for name in ("ready", "tool", "release")]
    process = subprocess.Popen(
        # Windows venv python.exe can be a redirector with a different PID from
        # the interpreter holding the lease/job. Kill the real owner, not that
        # redirector; PYTHONPATH in native_state supplies this project's imports.
        [
            sys._base_executable,
            "-c",
            _OWNER_SCRIPT,
            str(path),
            str(ready),
            str(marker),
            mode,
            str(release),
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    return process, ready, marker, release


def _assert_owner_process(process, path):
    record = ownership._read(path)
    assert record is not None
    assert record["owner"]["pid"] == process.pid, (
        "Crash-test subprocess must be the actual memory owner, not a Python redirector",
        process.pid,
        record["owner"],
    )
    assert ownership._identity(process.pid) == record["owner"]
    assert ownership._alive(record["owner"])
    return record["owner"]


def _fresh_gate(env):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from juart._memory_owner import assert_hardware_clear; assert_hardware_clear()",
        ],
        env=env,
        capture_output=True,
        timeout=8,
    )
    assert result.returncode != 0
    assert b"unreconciled" in result.stderr or b"lease" in result.stderr


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_owner_crash_kills_tool_and_requires_explicit_recovery(native_state):
    process, ready, marker, release = _start_owner(native_state)
    try:
        _until(lambda: ready.exists() and marker.exists())
        tool = json.loads(marker.read_text())
        assert ownership._alive(tool)
        owner_identity = _assert_owner_process(process, native_state[0])
        process.kill()
        process.wait(timeout=8)
        assert not ownership._alive(owner_identity)
        _until(lambda: not ownership._alive(tool))
        _fresh_gate(native_state[1])
        assert ownership.reconcile()
        ownership.assert_hardware_clear()
    finally:
        release.touch()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows venv redirector regression")
def test_native_windows_venv_owner_crash_kills_tool_without_redirector_job_leak(native_state):
    import venv

    path, env, directory = native_state
    virtualenv = directory / "controlled-venv"
    venv.EnvBuilder(with_pip=False).create(virtualenv)
    venv_python = virtualenv / "Scripts" / "python.exe"
    assert venv_python.is_file()
    assert not os.path.samefile(venv_python, sys._base_executable)
    env["JUART_TEST_VENV_PYTHON"] = str(venv_python)
    process, ready, marker, release = _start_owner(native_state, "venv")
    try:
        _until(lambda: ready.exists() and marker.exists())
        evidence = json.loads(ready.read_text())
        assert os.path.samefile(evidence["owner_python"], venv_python)
        assert os.path.samefile(evidence["native_python"], venv_python)
        assert os.path.samefile(evidence["launcher_python"], sys._base_executable)
        record = ownership._read(path)
        assert record["child"]["pid"] == evidence["spawn_pid"]
        assert ownership._identity(evidence["spawn_pid"]) == record["child"]
        tool = json.loads(marker.read_text())
        assert ownership._alive(tool)
        owner_identity = _assert_owner_process(process, path)
        process.kill()
        process.wait(timeout=8)
        assert not ownership._alive(owner_identity)
        _until(lambda: not ownership._alive(tool))
        _fresh_gate(env)
        assert ownership.reconcile()
        ownership.assert_hardware_clear()
    finally:
        release.touch()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_pending_unregistered_launcher_retains_lease_after_owner_crash(native_state):
    process, ready, marker, release = _start_owner(native_state, "delayed")
    try:
        _until(ready.exists)
        owner_identity = _assert_owner_process(process, native_state[0])
        process.kill()
        process.wait(timeout=8)
        assert not ownership._alive(owner_identity)
        assert ownership._read(native_state[0])["child"] is None
        with pytest.raises(TransportError, match="lease"):
            ownership.reconcile()
        _fresh_gate(native_state[1])
        release.touch()

        def recovered():
            try:
                return ownership.reconcile() is not None
            except TransportError:
                return False

        _until(recovered)
        assert not marker.exists()
        ownership.assert_hardware_clear()
    finally:
        release.touch()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_lost_cleanup_remains_dirty_until_reconciled(native_state):
    process, _, _, release = _start_owner(native_state, "lost-cleanup")
    try:
        assert process.wait(timeout=8) == 0, process.stderr.read().decode()
        _fresh_gate(native_state[1])
        assert ownership.reconcile()
        ownership.assert_hardware_clear()
    finally:
        release.touch()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_terminate_wait_finish_proves_release(native_state):
    path, env, directory = native_state
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    marker = directory / "tool-entered"
    code = "from pathlib import Path; import sys,time; Path(sys.argv[1]).write_text('ready'); time.sleep(60)"
    argv, kwargs = owner.launch([sys.executable, "-c", code, str(marker)], env)
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
    owner.spawned(process)
    try:
        _until(marker.exists)
        assert owner.started
        with pytest.raises(TransportError, match="still alive"):
            owner.finish()
        owner.terminate()
        process.wait(timeout=8)
        owner.finish()
        assert owner.started
        ownership.assert_hardware_clear()
    finally:
        if process.poll() is None:
            owner.terminate()
            process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows unassigned bootstrap containment")
def test_native_windows_terminate_kills_bootstrap_before_job_assignment(native_state):
    path, env, directory = native_state
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    marker = directory / "bootstrap-running"
    _, kwargs = owner.launch(
        [sys._base_executable, "-c", "raise AssertionError('must not run')"], env
    )
    code = "from pathlib import Path; import sys,time; Path(sys.argv[1]).write_text('ready'); time.sleep(60)"
    process = subprocess.Popen(
        [sys._base_executable, "-c", code, str(marker)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        **kwargs,
    )
    owner.spawned(process)
    try:
        _until(marker.exists)
        assert ownership._read(path)["child"] is None
        assert ownership._windows().active(owner._job) == 0
        owner.terminate()
        process.wait(timeout=8)
        owner.finish()
        assert not owner.started
        ownership.assert_hardware_clear()
    finally:
        if process.poll() is None:
            owner.terminate()
            process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux lease CLOEXEC regression")
def test_native_linux_exec_does_not_inherit_memory_lease(native_state):
    path, env, directory = native_state
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    marker = directory / "native-descriptors"
    code = r"""
import json, os, sys, time
from pathlib import Path
links = []
for name in os.listdir('/proc/self/fd'):
    try:
        links.append(os.readlink('/proc/self/fd/' + name))
    except FileNotFoundError:
        pass
Path(sys.argv[1]).write_text(json.dumps(links))
time.sleep(60)
"""
    argv, kwargs = owner.launch([sys.executable, "-c", code, str(marker)], env)
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
    owner.spawned(process)
    try:
        _until(marker.exists)
        links = json.loads(marker.read_text())
        assert str(path.with_suffix(".json.lock")) not in links
        assert ownership._read(path)["child"] == ownership._identity(process.pid)
    finally:
        owner.terminate()
        process.wait(timeout=8)
        owner.finish()
        process.stderr.close()
    ownership.assert_hardware_clear()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_exec_failure_is_not_started_and_finish_releases(native_state):
    path, env, directory = native_state
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    argv, kwargs = owner.launch([str(directory / "does-not-exist")], env)
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
    owner.spawned(process)
    try:
        assert process.wait(timeout=8) == 125
        assert ownership._read(path)["phase"] == "exec-failed"
        owner.finish()
        assert not owner.started
        ownership.assert_hardware_clear()
    finally:
        if process.poll() is None:
            owner.terminate()
            process.wait(timeout=8)
        process.stderr.close()
