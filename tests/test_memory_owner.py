"""Ownership tests use Python sleepers, never Quartus or physical hardware."""

import errno
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from juart import _bootstrap as bootstrap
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
    monkeypatch.setattr(ownership, "_require_linux_pidfds", lambda: None)
    return tmp_path / "memory.json", identity, locked


@pytest.mark.parametrize("xdg", [None, "", ".", "relative/state", "absolute"])
def test_xdg_state_path_is_independent_of_cwd(monkeypatch, tmp_path, xdg):
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    if xdg is None:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg") if xdg == "absolute" else xdg)
    base = tmp_path / "xdg" if xdg == "absolute" else home / ".local" / "state"
    expected = base / "juart" / "memory.json"
    for name in ("first", "second"):
        cwd = tmp_path / name
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        assert ownership.state_directory() == expected.parent
        assert ownership._state_path() == expected
        assert ownership.HardwareLease().path == expected
        assert ownership.MemoryOwner().path == expected


def test_default_state_path_rejects_relative_home_across_cwd(monkeypatch, tmp_path):
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: Path("relative-home"))
    for name in ("first", "second"):
        cwd = tmp_path / name
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        for factory in (ownership._state_path, ownership.HardwareLease, ownership.MemoryOwner):
            with pytest.raises(
                TransportError, match="state directory must be an absolute path"
            ) as error:
                factory()
            assert error.value.code == "release"
            assert ownership._RECOVERY not in str(error.value)
        assert ownership._state_path(Path("explicit.json")) == cwd / "explicit.json"
        assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("xdg", [None, "", "relative/state"])
@pytest.mark.parametrize("hardware_first", [True, False])
def test_xdg_fallback_excludes_hardware_and_memory_across_cwd(
    monkeypatch, tmp_path, xdg, hardware_first
):
    if os.name == "nt":
        pytest.skip("XDG state and flock leases apply to POSIX platforms")
    # Exercise real flock exclusion; only process identity/preflight are synthetic.
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    monkeypatch.setattr(ownership, "_require_linux_pidfds", lambda: None)
    identity = {"pid": 123, "start": "456", "boot": BOOT}
    monkeypatch.setattr(ownership, "_identity", lambda pid=None: identity.copy())
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    if xdg is None:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_STATE_HOME", xdg)
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    monkeypatch.chdir(first)
    holder = ownership.HardwareLease() if hardware_first else ownership.MemoryOwner()
    release = holder.close if hardware_first else holder.finish
    holder.acquire()
    try:
        monkeypatch.chdir(second)
        contender = ownership.MemoryOwner() if hardware_first else ownership.HardwareLease()
        assert contender.path == holder.path == home / ".local" / "state" / "juart" / "memory.json"
        with pytest.raises(TransportError, match="lease"):
            contender.acquire()
    finally:
        release()
    contender.acquire()
    if hardware_first:
        contender.finish()
    else:
        contender.close()
    assert not holder.path.exists()


def test_windows_state_path_uses_localappdata_not_xdg(monkeypatch, tmp_path):
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert ownership._state_path() == tmp_path / "local" / "juart" / "memory.json"


@pytest.mark.parametrize("localappdata", [None, "", ".", "relative/state"])
def test_windows_state_path_rejects_unavailable_or_relative_localappdata(
    monkeypatch, tmp_path, localappdata
):
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    if localappdata is None:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
    else:
        monkeypatch.setenv("LOCALAPPDATA", localappdata)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    detail = "absolute path" if localappdata else "unavailable"
    for name in ("first", "second"):
        cwd = tmp_path / name
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        with pytest.raises(TransportError, match=f"LOCALAPPDATA.*{detail}") as error:
            ownership._state_path()
        assert error.value.code == "release"
        assert ownership._RECOVERY not in str(error.value)
        assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077])
def test_state_directory_components_are_private_whatever_the_umask(monkeypatch, tmp_path, umask):
    if os.name == "nt":
        pytest.skip("POSIX umask and mode-based ancestry policy")
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o700)
    state = home / ".local" / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    previous = os.umask(umask)
    try:
        # The second acquisition is a later run validating what the first one created.
        for _ in range(2):
            lease = ownership.HardwareLease()
            lease.acquire()
            lease.close()
    finally:
        os.umask(previous)
    for directory in (home / ".local", state, state / "juart"):
        assert stat.S_IMODE(directory.lstat().st_mode) == 0o700, directory
    assert stat.S_IMODE(home.lstat().st_mode) == 0o700


@pytest.mark.parametrize("mode", [0o770, 0o777])
@pytest.mark.parametrize("higher", [False, True])
@pytest.mark.parametrize("existing_leaf", [False, True])
def test_state_directory_rejects_replaceable_ancestors_before_creation(
    journal, tmp_path, mode, higher, existing_leaf
):
    if os.name == "nt":
        pytest.skip("POSIX mode-based ancestry policy")
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o700)
    parent = unsafe / "higher" if higher else unsafe
    parent.mkdir(mode=0o700, exist_ok=True)
    directory = parent / "state"
    if existing_leaf:
        directory.mkdir(mode=0o700)
    unsafe.chmod(mode)
    path = directory / "memory.json"
    try:
        with pytest.raises(TransportError, match="directory ancestry") as error:
            ownership.HardwareLease(path).acquire()
        assert error.value.code == "release"
        message = str(error.value)
        assert f"can be replaced by another account: {unsafe.resolve()}" in message
        assert "XDG_STATE_HOME" in message and "LOCALAPPDATA" not in message
        assert ownership._RECOVERY not in message
        assert not path.with_suffix(".json.lock").exists()
        assert not path.exists()
        assert directory.exists() is existing_leaf
    finally:
        unsafe.chmod(0o700)


def test_state_directory_does_not_change_existing_directories(journal, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX mode-based ancestry policy")
    parent = tmp_path / "parent"
    parent.mkdir()
    parent.chmod(0o755)
    lease = ownership.HardwareLease(parent / "created" / "state" / "memory.json")
    lease.acquire()
    lease.close()
    assert stat.S_IMODE(parent.lstat().st_mode) == 0o755
    assert stat.S_IMODE((parent / "created").lstat().st_mode) == 0o700


def test_windows_state_directory_error_names_localappdata(journal, monkeypatch, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX mode-based ancestry policy stands in for a Windows ACL fault")
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(0o777)
    try:
        with pytest.raises(TransportError, match="directory ancestry") as error:
            ownership._directory(unsafe / "juart" / "memory.json")
    finally:
        unsafe.chmod(0o700)
    message = str(error.value)
    assert str(unsafe.resolve()) in message
    assert "LOCALAPPDATA" in message and "XDG_STATE_HOME" not in message
    assert ownership._RECOVERY not in message
    assert not (unsafe / "juart").exists()


@pytest.mark.parametrize("mode", [0o700, 0o1777])
def test_state_directory_allows_private_and_sticky_ancestors(journal, tmp_path, mode):
    if os.name == "nt":
        pytest.skip("POSIX mode-based ancestry policy")
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    parent.chmod(mode)
    path = parent / "state" / "memory.json"
    lease = ownership.HardwareLease(path)
    lease.acquire()
    try:
        assert lease.path == path.resolve()
        assert path.with_suffix(".json.lock").is_file()
    finally:
        lease.close()


def test_state_directory_rejects_unsafe_alias_route_to_safe_target(journal, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink routing and mode-based ancestry policy")
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    (safe / "state").mkdir(mode=0o700)
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o700)
    (unsafe / "alias").symlink_to(safe, target_is_directory=True)
    unsafe.chmod(0o777)
    try:
        with pytest.raises(TransportError, match="directory ancestry"):
            ownership.HardwareLease(unsafe / "alias" / "state" / "memory.json").acquire()
        assert not (safe / "state" / "memory.json.lock").exists()
    finally:
        unsafe.chmod(0o700)


def test_state_directory_still_rejects_symlink_leaf(journal, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink creation")
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    alias = tmp_path / "state"
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(TransportError, match="link or non-regular"):
        ownership.HardwareLease(alias / "memory.json").acquire()
    assert not (target / "memory.json.lock").exists()


@pytest.mark.parametrize("consumer", ["hardware", "memory", "gate", "reconcile"])
def test_state_consumers_use_canonical_path_after_reservation(
    journal, monkeypatch, tmp_path, consumer
):
    if os.name == "nt":
        pytest.skip("POSIX symlink creation")
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    original = alias / "state" / "memory.json"
    canonical = target.resolve() / "state" / "memory.json"
    monkeypatch.setattr(ownership, "state_directory", lambda: original.parent)
    read = Mock(wraps=ownership._read)
    write = Mock(wraps=ownership._write)
    monkeypatch.setattr(ownership, "_read", read)
    monkeypatch.setattr(ownership, "_write", write)
    if consumer in {"hardware", "memory"}:
        holder = (
            ownership.HardwareLease(original)
            if consumer == "hardware"
            else ownership.MemoryOwner(original)
        )
        holder.acquire()
        try:
            assert holder.path == canonical
        finally:
            if consumer == "hardware":
                holder.close()
            else:
                holder.finish()
    elif consumer == "gate":
        ownership.assert_hardware_clear()
    else:
        assert ownership.reconcile() is None
    assert read.call_count
    assert all(call.args[0] == canonical for call in read.call_args_list)
    assert all(call.args[0] == canonical for call in write.call_args_list)
    # With nothing to recover, reconcile never opens the lease.
    assert canonical.with_suffix(".json.lock").is_file() is (consumer != "reconcile")
    assert not canonical.exists()


@pytest.mark.parametrize("entry", ["acquire", "launch"])
def test_darwin_memory_ownership_rejects_before_reserve_or_journal(monkeypatch, tmp_path, entry):
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    forbidden = Mock(side_effect=AssertionError("Darwin must not reserve or journal memory"))
    for name in ("_reserve", "_read", "_write", "_identity", "_require_linux_pidfds"):
        monkeypatch.setattr(ownership, name, forbidden)
    path = tmp_path / "absent" / "memory.json"
    owner = ownership.MemoryOwner(path)
    with pytest.raises(TransportError, match="only Windows and Linux") as error:
        if entry == "acquire":
            owner.acquire()
        else:
            owner.launch(["native"], {})
    assert error.value.code == "release"
    forbidden.assert_not_called()
    assert not path.parent.exists()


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


def test_macos_tool_owner_records_the_operation_until_finish(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    record = ownership._read(path)
    assert (record["platform"], record["owner"], record["child"], record["phase"]) == (
        "darwin",
        None,
        None,
        "acquired",
    )
    # The record precedes any launch, so a child can never write without it.
    owner.launch(["juart.backends._macos_memory", "1"], {})
    process = SimpleNamespace(returncode=None, pid=1, kill=lambda: None)
    owner.spawned(process)
    with pytest.raises(TransportError, match="waited/reaped"):
        owner.finish()
    assert ownership._read(path) == record and locked
    process.returncode = 0
    owner.finish()
    assert not path.exists() and not locked


def test_macos_owner_death_blocks_hardware_until_recovery_reports_unknown(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    # Another session's :d while the owner still holds the lease is not a failure,
    # and the record stays for the owner.
    assert ownership.reconcile() == (
        "Another juart process holds the hardware; its memory operation record remains."
    )
    assert path.exists()
    owner._lease._lease.close()  # the owner dies: its descriptor closes without finish()
    with pytest.raises(TransportError, match="unreconciled memory journal"):
        ownership.HardwareLease().acquire()
    with pytest.raises(TransportError, match="unreconciled memory journal"):
        ownership.LeasedToolOwner().acquire()
    assert ownership.reconcile() == (
        "Recovered an interrupted memory operation; its hardware result is unknown."
    )
    assert not path.exists() and not locked
    assert ownership.reconcile() is None
    lease = ownership.HardwareLease()
    lease.acquire()
    lease.close()


def test_macos_record_is_not_recovered_on_another_platform(journal, monkeypatch):
    path, _, _ = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    owner._lease._lease.close()
    record = path.read_bytes()
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    with pytest.raises(TransportError, match="another platform"):
        ownership.reconcile()
    with pytest.raises(TransportError, match="unreconciled memory journal"):
        ownership.MemoryOwner().acquire()
    assert path.read_bytes() == record


@pytest.mark.parametrize(
    "change",
    [
        {"owner": {"pid": 123, "start": "456", "boot": ""}},
        {"child": {"pid": 123, "start": "456", "boot": ""}},
        {"phase": "running"},
        {"job": "Global\\juart-memory-x"},
    ],
)
def test_macos_record_with_process_evidence_is_invalid(journal, change):
    path, _, _ = journal
    record = {
        "version": 1,
        "platform": "darwin",
        "operation": "8d6f2f7e-4a36-4c1e-9f55-0d8f6b0a7a11",
        "owner": None,
        "child": None,
        "phase": "acquired",
        "job": None,
    }
    ownership._validate(record)
    path.write_text(json.dumps({**record, **change}))
    path.chmod(0o600)  # independent of the umask: only the contents are invalid
    with pytest.raises(TransportError, match="journal is invalid"):
        ownership.reconcile()
    assert path.exists()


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
    assert argv[:5] == [
        sys.executable,
        "-I",
        "-S",
        str(Path(ownership.__file__).resolve().with_name("_bootstrap.py")),
        "juart._memory_child",
    ]
    assert argv[6] == "--"
    assert argv[7:12] == [str(path), ownership._read(path)["operation"], "123", "456", BOOT]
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


_HELD = "Another juart process holds the hardware; its memory operation record remains."
_RECOVERED = "Recovered an interrupted memory operation; its hardware result is unknown."


def _sharing_violation():
    # The shape of ctypes.WinError(32) from CreateFileW on a lease that is already open.
    error = PermissionError(errno.EACCES, "The process cannot access the file")
    error.winerror = 32
    return error


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_idle_reconcile_needs_no_lease_while_another_process_holds_it(
    journal, monkeypatch, platform
):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", platform)
    holder = ownership.HardwareLease()
    holder.acquire()
    try:
        assert ownership.reconcile() is None
        assert locked == {path.with_suffix(".json.lock")}
    finally:
        holder.close()
    assert ownership.reconcile() is None
    assert not path.exists()


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_reconcile_reports_a_record_whose_lease_is_held(journal, monkeypatch, platform):
    path, _, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    record = path.read_bytes()
    monkeypatch.setattr(ownership.sys, "platform", platform)
    if platform == "win32":
        monkeypatch.setattr(ownership, "_Lease", Mock(side_effect=_sharing_violation()))
    # The owner is alive and holds the lease: another session's :d is not a failure.
    assert ownership.reconcile() == _HELD
    assert path.read_bytes() == record
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    owner.finish()


@pytest.mark.parametrize(
    "failure", [PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "failed")]
)
def test_reconcile_still_fails_when_the_lease_cannot_be_opened(journal, monkeypatch, failure):
    path, _, _ = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    owner._lease.close()
    owner._lease = None
    record = path.read_bytes()
    monkeypatch.setattr(ownership, "_Lease", Mock(side_effect=failure))
    with pytest.raises(TransportError, match="lease cannot be acquired"):
        ownership.reconcile()
    assert path.read_bytes() == record


def test_reconcile_rechecks_the_record_after_acquiring_the_lease(journal, monkeypatch):
    path, _, locked = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    owner._lease.close()
    owner._lease = None
    lease = ownership._Lease
    alive = Mock(side_effect=AssertionError("a finished operation has no evidence to check"))

    def finishing(lock):
        # The owner finishes between the first read and the lease being granted.
        path.unlink()
        return lease(lock)

    monkeypatch.setattr(ownership, "_Lease", finishing)
    monkeypatch.setattr(ownership, "_alive", alive)
    assert ownership.reconcile() is None
    assert not locked
    alive.assert_not_called()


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


@pytest.mark.parametrize(
    "failure",
    ["missing-open", "missing-send", "open-enosys", "open-eperm", "send-enosys", "send-eperm"],
)
def test_linux_pidfd_preflight_refuses_before_state_or_launch(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(ownership.sys, "platform", "linux")
    opener = Mock(return_value=901)
    sender = Mock()
    monkeypatch.setattr(os, "pidfd_open", opener, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", sender, raising=False)
    if failure == "missing-open":
        monkeypatch.delattr(os, "pidfd_open")
    elif failure == "missing-send":
        monkeypatch.delattr(signal, "pidfd_send_signal")
    else:
        target, error = failure.split("-")
        number = errno.ENOSYS if error == "enosys" else errno.EPERM
        (opener if target == "open" else sender).side_effect = OSError(number, failure)
    closed = []
    monkeypatch.setattr(os, "close", closed.append)
    reserve = Mock(side_effect=AssertionError("must not reserve before capability check"))
    monkeypatch.setattr(ownership, "_reserve", reserve)
    spawn = Mock(side_effect=AssertionError("must not launch without pidfds"))
    monkeypatch.setattr(subprocess, "Popen", spawn)
    path = tmp_path / "absent" / "memory.json"
    with pytest.raises(TransportError, match=r"Linux kernel >=5\.3 and working pidfds"):
        ownership.MemoryOwner(path).acquire()
    reserve.assert_not_called()
    spawn.assert_not_called()
    assert not path.parent.exists()
    assert closed == ([901] if failure.startswith("send-") or failure == "missing-send" else [])


def test_linux_pidfd_preflight_probes_self_and_closes_descriptor(monkeypatch):
    opener, sender, close = Mock(return_value=901), Mock(), Mock()
    monkeypatch.setattr(os, "pidfd_open", opener, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", sender, raising=False)
    monkeypatch.setattr(os, "close", close)
    ownership._require_linux_pidfds()
    opener.assert_called_once_with(os.getpid())
    sender.assert_called_once_with(901, 0)
    close.assert_called_once_with(901)


def test_hardware_lease_excludes_memory_without_pidfds_or_journal(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(
        ownership,
        "_require_linux_pidfds",
        Mock(side_effect=AssertionError("UART must not require pidfds")),
    )
    lease = ownership.HardwareLease(path)
    lease.acquire()
    assert not path.exists()
    with pytest.raises(TransportError, match="lease") as busy:
        ownership.assert_hardware_clear()
    assert "Hardware" in str(busy.value)
    assert "disconnect the owning juart session" in str(busy.value)
    assert ":disconnect" in str(busy.value)
    # Recovery has nothing to do without a record; only hardware access needs the lease.
    assert ownership.reconcile() is None
    lease.close()
    assert not locked and not path.exists()
    ownership.assert_hardware_clear()


def test_hardware_lease_rejects_dirty_memory_journal(journal):
    path, _, locked = journal
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    contents = path.read_bytes()
    owner._lease.close()
    owner._lease = None
    with pytest.raises(TransportError, match="unreconciled"):
        ownership.HardwareLease(path).acquire()
    assert not locked and path.read_bytes() == contents


def _launch(path, name):
    """Spawn arguments of one kind of hardware child, and the owner that built them."""
    if name == "memory launcher":
        owner = ownership.MemoryOwner(path)
        owner.acquire()
        return owner, owner.launch(["quartus_stp"], {})[1]
    if name == "macos memory tool":
        owner = ownership.LeasedToolOwner(path)
        owner.acquire()
        return owner, owner.launch(["juart.backends._macos_memory", "1"], {})[1]
    owner = ownership.HardwareLease(path)
    owner.acquire()
    if name == "discovery":
        return owner, owner.launch_discovery(["jtagconfig", "--listhardware"], {})[1]
    return owner, owner.launch_worker({}, module=f"juart.backends._{name}")[1]


_LAUNCHES = ["quartus_worker", "macos_worker", "memory launcher", "macos memory tool"]


def test_discovery_stays_in_the_terminal_process_group(journal, monkeypatch):
    """jtagconfig holds a copy of the lease and nothing ties it to this process.

    A terminal signal that ends this process must end discovery as well, or a stalled
    discovery would keep the hardware lease after its owner is gone.
    """
    path, _, locked = journal
    owner, kwargs = _launch(path, "discovery")
    assert "start_new_session" not in kwargs and "creationflags" not in kwargs
    assert "preexec_fn" not in kwargs
    assert kwargs["close_fds"] is True and len(kwargs["pass_fds"]) == 1
    owner.spawned(None)
    owner.close()
    assert not locked


@pytest.mark.parametrize("name", _LAUNCHES)
def test_posix_children_start_in_their_own_session(journal, name):
    path, _, locked = journal
    owner, kwargs = _launch(path, name)
    # Terminal signals go to the foreground process group of the terminal's session.
    assert kwargs["start_new_session"] is True
    assert "creationflags" not in kwargs and "preexec_fn" not in kwargs
    assert kwargs["close_fds"] is True and len(kwargs["pass_fds"]) == 1
    owner.spawned(None)
    owner.close() if isinstance(owner, ownership.HardwareLease) else owner.finish()
    assert not locked


@pytest.mark.parametrize("name", _LAUNCHES)
def test_windows_children_start_in_their_own_process_group(journal, monkeypatch, name):
    path, identity, _ = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    identity["boot"] = ""
    handles = iter(range(700, 800))
    windows = SimpleNamespace(
        create_job=Mock(return_value=600),
        duplicate=Mock(side_effect=lambda handle: next(handles)),
        close=Mock(),
    )
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    monkeypatch.setattr(subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    monkeypatch.setattr(ownership.sys, "_base_executable", "actual-cpython", raising=False)

    class Lease:
        handle = 500

        def __init__(self, lock):
            pass

        def duplicate(self):
            return windows.duplicate(self.handle)

        def close(self):
            pass

    monkeypatch.setattr(ownership, "_Lease", Lease)
    _, kwargs = _launch(path, name)
    # CREATE_NEW_PROCESS_GROUP, beside the handle list that carries the lease.
    assert kwargs["creationflags"] == 0x00000200
    assert getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) == 0x00000200
    assert "start_new_session" not in kwargs and "pass_fds" not in kwargs
    assert kwargs["startupinfo"].lpAttributeList["handle_list"][0] == 700
    assert kwargs["close_fds"] is True


@pytest.mark.parametrize(
    "module", ["juart.backends._quartus_worker", "juart.backends._macos_worker"]
)
def test_hardware_worker_spawn_and_reap_contract(journal, module):
    path, _, locked = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    argv, kwargs = lease.launch_worker(
        {"PYTHONPATH": "untrusted", "OTHER": "preserved"}, module=module
    )
    assert argv[:5] == [
        sys.executable,
        "-I",
        "-S",
        str(Path(ownership.__file__).resolve().with_name("_bootstrap.py")),
        module,
    ]
    descriptor = kwargs["pass_fds"][0]
    assert argv[5:] == [str(descriptor), "--"]
    assert kwargs["env"] == {"PYTHONPATH": "untrusted", "OTHER": "preserved"}
    assert kwargs["close_fds"] is True
    assert os.fstat(descriptor)
    with pytest.raises(TransportError, match="adopted"):
        lease.close()
    process = SimpleNamespace(returncode=None)
    lease.spawned(process)
    with pytest.raises(OSError):
        os.fstat(descriptor)
    with pytest.raises(TransportError, match="waited/reaped"):
        lease.close()
    assert locked and not path.exists()
    process.returncode = 0  # Caller has completed wait/reap.
    lease.close()
    lease.close()
    assert not locked and not path.exists()
    with pytest.raises(TransportError, match="reused"):
        lease.acquire()


@pytest.mark.parametrize(
    "module",
    [
        "juart._memory_child",
        "juart.backends.macos",
        "juart.backends._macos_worker.extra",
        "juart.backends._macos_worker ",
        "attacker_module",
    ],
)
def test_hardware_worker_rejects_unpermitted_module_before_duplicate(journal, module):
    path, _, locked = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    try:
        with pytest.raises(ValueError, match="unsupported hardware worker module"):
            lease.launch_worker({}, module=module)
        assert not lease._spawn_pending and not lease._launch_handles
        assert locked and not path.exists()
        lease.launch_worker({}, module="juart.backends._macos_worker")
        lease.spawned(None)
    finally:
        lease.close()
    assert not locked


def test_hardware_failed_spawn_releases_duplicate_but_retains_original(journal):
    path, _, locked = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    _, kwargs = lease.launch_worker({})
    descriptor = kwargs["pass_fds"][0]
    lease.spawned(None)
    with pytest.raises(OSError):
        os.fstat(descriptor)
    assert locked and not path.exists()
    lease.close()
    assert not locked


def test_hardware_discovery_preserves_native_argv_and_sequential_lease(journal):
    path, _, locked = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    native = ["/vendor tools/jtagconfig", "--nodes", "argument with spaces", ""]
    environment = {"OTHER": "preserved"}
    children = []
    for _ in range(2):
        argv, kwargs = lease.launch_discovery(native, environment)
        assert argv is native and kwargs["env"] is environment
        assert kwargs["close_fds"] is True
        descriptor = kwargs["pass_fds"][0]
        assert os.fstat(descriptor)
        with pytest.raises(TransportError, match="ready to launch"):
            lease.launch_worker({})
        with pytest.raises(TransportError, match="ready to launch"):
            lease.launch_discovery(native, environment)
        process = SimpleNamespace(returncode=None)
        lease.spawned(process)
        children.append(process)
        with pytest.raises(OSError):
            os.fstat(descriptor)
        for launch in (lambda: lease.launch_worker({}), lambda: lease.launch_discovery(native, {})):
            with pytest.raises(TransportError, match="waited/reaped"):
                launch()
        with pytest.raises(TransportError, match="waited/reaped"):
            lease.close()
        process.returncode = 0
        assert locked and not path.exists()
    _, kwargs = lease.launch_worker(environment)
    lease.spawned(None)
    with pytest.raises(OSError):
        os.fstat(kwargs["pass_fds"][0])
    assert all(process.returncode == 0 for process in children)
    lease.close()
    assert not locked and not path.exists()


def test_hardware_discovery_failed_spawn_retains_original_and_can_retry(journal):
    path, _, locked = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    _, kwargs = lease.launch_discovery(["native", "--listhardware"], {})
    descriptor = kwargs["pass_fds"][0]
    lease.spawned(None)
    with pytest.raises(OSError):
        os.fstat(descriptor)
    assert locked and not path.exists()
    lease.launch_discovery(["native", "--nodes"], {})
    lease.spawned(SimpleNamespace(returncode=0))
    lease.close()
    assert not locked


def test_windows_hardware_discovery_inherits_handle_without_bootstrap(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    windows = SimpleNamespace(close=Mock(side_effect=os.close))
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    lease = ownership.HardwareLease(path)
    lease.acquire()
    native = [r"C:\vendor tools\jtagconfig.exe", "--listhardware"]
    argv, kwargs = lease.launch_discovery(native, {"PATH": "vendor"})
    assert argv is native
    handles = kwargs["startupinfo"].lpAttributeList["handle_list"]
    assert len(handles) == 1 and os.fstat(handles[0])
    assert kwargs["close_fds"] is True and "pass_fds" not in kwargs
    process = SimpleNamespace(returncode=None)
    lease.spawned(process)
    windows.close.assert_called_once_with(handles[0])
    assert locked and not path.exists()
    process.returncode = 0
    lease.close()
    assert not locked


def test_windows_hardware_worker_uses_base_executable_and_inherited_lease(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    monkeypatch.setattr(ownership.sys, "executable", "venv-redirector-python")
    monkeypatch.setattr(ownership.sys, "_base_executable", "actual-cpython")
    monkeypatch.setattr(subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    windows = SimpleNamespace(close=Mock(side_effect=os.close))
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    lease = ownership.HardwareLease(path)
    lease.acquire()
    environment = {"PYTHONPATH": "attacker-path"}
    argv, kwargs = lease.launch_worker(environment)
    assert argv[:3] == ["actual-cpython", "-I", "-S"]
    assert kwargs["env"] == environment
    handles = kwargs["startupinfo"].lpAttributeList["handle_list"]
    assert handles == [int(argv[5])]
    assert "pass_fds" not in kwargs and kwargs["close_fds"] is True
    lease.spawned(None)
    windows.close.assert_called_once_with(handles[0])
    lease.close()
    assert not path.exists() and not locked


@pytest.mark.parametrize(
    "module",
    ["juart._memory_child", "juart.backends._quartus_worker", "juart.backends._macos_worker"],
)
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_bootstrap_forwards_exact_arguments_and_marks_lease_non_inheritable(
    journal, monkeypatch, module, platform
):
    path, _, _ = journal
    lease = ownership.HardwareLease(path)
    lease.acquire()
    argv, kwargs = lease.launch_worker({})
    descriptor = kwargs["pass_fds"][0]
    os.set_inheritable(descriptor, True)
    forwarded = ["argument with spaces", "", "--", "λ"]
    helper_sys = SimpleNamespace(
        flags=SimpleNamespace(isolated=1, no_site=1),
        path=sys.path.copy(),
        argv=[argv[3], module, str(descriptor), "--", *forwarded],
        platform=platform,
    )
    monkeypatch.setattr(bootstrap, "sys", helper_sys)
    observations = []

    def run(name, *, run_name):
        observations.append(
            (name, run_name, helper_sys.argv.copy(), os.get_inheritable(descriptor))
        )

    monkeypatch.setattr(bootstrap.runpy, "run_module", run)
    try:
        bootstrap.main()
        assert observations == [(module, "__main__", [module, *forwarded], False)]
        assert helper_sys.path[0] == str(Path(bootstrap.__file__).resolve().parent.parent)
    finally:
        lease.spawned(None)
        lease.close()


def test_bootstrap_windows_marks_lease_handle_non_inheritable_before_import(monkeypatch):
    steps = []
    helper_sys = SimpleNamespace(
        flags=SimpleNamespace(isolated=1, no_site=1),
        path=sys.path.copy(),
        argv=["bootstrap", "juart.backends._quartus_worker", "701", "--"],
        platform="win32",
    )
    monkeypatch.setattr(bootstrap, "sys", helper_sys)
    monkeypatch.setattr(
        os,
        "set_handle_inheritable",
        lambda handle, value: steps.append((handle, value)),
        raising=False,
    )
    monkeypatch.setattr(
        bootstrap.runpy,
        "run_module",
        lambda module, **kwargs: steps.append((module, kwargs["run_name"])),
    )
    bootstrap.main()
    assert steps == [(701, False), ("juart.backends._quartus_worker", "__main__")]


@pytest.mark.parametrize(
    ("isolated", "no_site", "args"),
    [
        (0, 1, ["juart._memory_child", "1", "--"]),
        (1, 0, ["juart._memory_child", "1", "--"]),
        (1, 1, ["attacker_module", "1", "--"]),
        (1, 1, ["juart.cli", "1", "--"]),
        (1, 1, ["juart.backends._macos_worker.extra", "1", "--"]),
        (1, 1, ["juart.backends._macos_worker ", "1", "--"]),
        (1, 1, ["juart.backends.macos", "1", "--"]),
        (1, 1, ["juart.backends._macos_usbblaster", "1", "--"]),
        (1, 1, ["juart._memory_child", "1"]),
        (1, 1, ["juart._memory_child", "1", "wrong"]),
    ],
)
def test_bootstrap_refuses_nonisolated_or_nonwhitelisted_entry(
    monkeypatch, isolated, no_site, args
):
    monkeypatch.setattr(
        bootstrap,
        "sys",
        SimpleNamespace(
            flags=SimpleNamespace(isolated=isolated, no_site=no_site), argv=["bootstrap", *args]
        ),
    )
    run = Mock(side_effect=AssertionError("untrusted module must not import"))
    monkeypatch.setattr(bootstrap.runpy, "run_module", run)
    with pytest.raises(SystemExit, match="Invalid private isolated helper"):
        bootstrap.main()
    run.assert_not_called()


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


@pytest.mark.parametrize("events", [[], [(4096, 1)], [(4096, 8)], [(4096, 32)]])
def test_pidfd_readiness_uses_nonblocking_poll_for_high_descriptors(monkeypatch, events):
    import select

    poller = SimpleNamespace(register=Mock(), poll=Mock(return_value=events))
    monkeypatch.setattr(select, "poll", Mock(return_value=poller), raising=False)
    monkeypatch.setattr(select, "POLLIN", 1, raising=False)
    monkeypatch.setattr(select, "POLLERR", 8, raising=False)
    monkeypatch.setattr(select, "POLLNVAL", 32, raising=False)
    monkeypatch.setattr(select, "select", Mock(side_effect=AssertionError("FD_SETSIZE limit")))
    if events and events[0][1] != select.POLLIN:
        with pytest.raises(TransportError, match="pidfd readiness"):
            ownership._pidfd_exited(4096)
    else:
        assert ownership._pidfd_exited(4096) is bool(events)
    poller.register.assert_called_once_with(4096, 1)
    poller.poll.assert_called_once_with(0)
    select.select.assert_not_called()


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
    if evidence == "matching":
        polls.append(False)  # The check that precedes the group kill.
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
    record = ownership._read(path)
    assert record["job"] == "Global\\juart-memory-" + record["operation"]
    windows.create_job.assert_called_once_with(record["job"])
    environment = {"PYTHONPATH": "existing-import-path", "OTHER": "retained"}
    argv, kwargs = owner.launch(["native"], environment)
    assert argv[:5] == [
        "actual-cpython",
        "-I",
        "-S",
        str(Path(ownership.__file__).resolve().with_name("_bootstrap.py")),
        "juart._memory_child",
    ]
    assert kwargs["env"] == environment
    assert environment == {"PYTHONPATH": "existing-import-path", "OTHER": "retained"}
    handles = kwargs["startupinfo"].lpAttributeList["handle_list"]
    lease = handles[0]
    assert handles == [lease, 701]
    assert argv[13] == "701"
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
    assert record["job"] == "Global\\juart-memory-" + record["operation"]
    windows.open_job.assert_called_once_with(record["job"])
    windows.terminate.assert_called_once_with(701)
    windows.close.assert_any_call(701)


def test_windows_journal_rejects_session_local_job_namespace(journal, monkeypatch):
    path, identity, _ = journal
    monkeypatch.setattr(ownership.sys, "platform", "win32")
    identity["boot"] = ""
    windows = SimpleNamespace(
        create_job=Mock(return_value=700), close=Mock(), active=Mock(return_value=0)
    )
    monkeypatch.setattr(ownership, "_windows", lambda: windows)
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    record = ownership._read(path)
    record["job"] = "Local\\juart-memory-" + record["operation"]
    with pytest.raises(ValueError, match="invalid job identity"):
        ownership._validate(record)
    owner.finish()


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
    assert child.main(argv[7:]) == 125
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
code = r'''
import ctypes, json, os, sys, time
from pathlib import Path
assert sys.stdin.read() == ''
if sys.platform == "win32":
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    birth = kernel.GetProcessTimes
    birth.restype = w.BOOL
    birth.argtypes = [w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4)]
    times = [w.FILETIME() for _ in range(4)]
    assert birth(ctypes.c_void_p(-1), *(ctypes.byref(value) for value in times))
    identity = {"pid": os.getpid(), "start": str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime), "boot": ""}
else:
    fields = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
    identity = {"pid": os.getpid(), "start": fields[19], "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
Path(sys.argv[1]).write_text(json.dumps(identity))
time.sleep(60)
'''
if str(mode) == "lost-cleanup":
    code = "pass"
environment = dict(os.environ)
if str(mode) == "venv":
    # The isolated bootstrap must import this installation even without an
    # existing PYTHONPATH or the venv's site-packages in its search path.
    environment.pop("PYTHONPATH", None)
argv, kwargs = owner.launch([sys.executable, "-c", code, str(tool_marker)], environment)
if str(mode) == "delayed":
    wrapper = "import runpy,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text('ready'); deadline=time.monotonic()+8\nwhile not Path(sys.argv[2]).exists() and time.monotonic()<deadline: time.sleep(.01)\nsys.argv=sys.argv[3:]; runpy.run_path(sys.argv[0],run_name='__main__')"
    argv = [*argv[:3], "-c", wrapper, str(ready), str(release), *argv[3:]]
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


def _hostile_imports(directory, environment):
    cwd, pythonpath = directory / "attacker cwd", directory / "attacker pythonpath"
    markers = []
    for root in (cwd, pythonpath):
        package = root / "juart"
        package.mkdir(parents=True)
        marker = root / "executed"
        markers.append(marker)
        payload = (
            f"from pathlib import Path; Path({str(marker)!r}).write_text('unsafe import'); "
            "raise RuntimeError('attacker import executed')"
        )
        (package / "__init__.py").write_text(payload)
        (root / "sitecustomize.py").write_text(payload)
        (root / "usercustomize.py").write_text(payload)
        (root / "attacker.pth").write_text("import sitecustomize\n")
    return cwd, {**environment, "PYTHONPATH": str(pythonpath)}, markers


def _bootstrap_layout(argv, directory, layout):
    if layout == "installed":
        # A wheel installs this same self-contained package tree, without the
        # source checkout or its PYTHONPATH. No build tooling is used here.
        installed = directory / "installed site-packages" / "juart"
        shutil.copytree(
            Path(ownership.__file__).resolve().parent,
            installed,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        argv[3] = str(installed / "_bootstrap.py")
    return argv


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
@pytest.mark.parametrize("layout", ["source", "installed"])
def test_native_memory_bootstrap_ignores_attacker_imports_and_preserves_native_args(
    native_state, layout
):
    path, environment, directory = native_state
    cwd, environment, markers = _hostile_imports(directory, environment)
    arguments = ["relative/file name", "", "--", "UTF-8 λ"]
    code = "import json,os,sys; print(json.dumps([os.getcwd(),sys.argv[1:]]))"
    # The fake native tool is isolated independently: this regression tests our
    # private bootstrap, not a sandbox for arbitrary external tools or Tcl.
    native = [sys._base_executable, "-I", "-S", "-c", code, *arguments]
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    argv, kwargs = owner.launch(native, environment)
    argv = _bootstrap_layout(argv, directory, layout)
    process = subprocess.Popen(
        argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs
    )
    owner.spawned(process)
    try:
        output, errors = process.communicate(timeout=8)
        assert process.returncode == 0, errors.decode()
        assert json.loads(output) == [str(cwd), arguments]
        assert owner.started
        assert not any(marker.exists() for marker in markers)
    finally:
        if process.poll() is None:
            owner.terminate()
            process.wait(timeout=8)
        owner.finish()
        process.stdout.close()
        process.stderr.close()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
@pytest.mark.parametrize("layout", ["source", "installed"])
def test_native_uart_worker_lease_and_isolated_bootstrap(native_state, layout):
    path, environment, directory = native_state
    cwd, environment, markers = _hostile_imports(directory, environment)
    lease = ownership.HardwareLease(path)
    lease.acquire()
    argv, kwargs = lease.launch_worker(environment)
    argv = _bootstrap_layout(argv, directory, layout)
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **kwargs,
    )
    lease.spawned(process)
    try:
        assert not path.exists()
        with pytest.raises(TransportError, match="lease"):
            ownership.assert_hardware_clear()
        assert ownership.reconcile() is None
        with pytest.raises(TransportError, match="lease"):
            ownership.MemoryOwner(path).acquire()
        with pytest.raises(TransportError, match="waited/reaped"):
            lease.close()
        if sys.platform == "linux":
            descriptor = int(argv[5])

            def protected():
                info = Path(f"/proc/{process.pid}/fdinfo/{descriptor}")
                try:
                    flags = next(
                        line.split()[1]
                        for line in info.read_text().splitlines()
                        if line.startswith("flags:")
                    )
                except FileNotFoundError:
                    return False
                return bool(int(flags, 8) & os.O_CLOEXEC)

            _until(protected)
            assert os.readlink(f"/proc/{process.pid}/fd/{descriptor}") == str(
                path.with_suffix(".json.lock")
            )
        # A disconnected protocol request exercises trusted worker imports but
        # never loads a vendor DLL or touches hardware.
        output, errors = process.communicate(b'{"id":7,"op":"read","length":1}\n', timeout=8)
        assert process.returncode == 0, errors.decode()
        response = json.loads(output)
        assert response["id"] == 7 and response["error"]["code"] == "closed"
        assert not any(marker.exists() for marker in markers)
        # Parent retains the original lease even after worker rundown.
        with pytest.raises(TransportError, match="lease"):
            ownership.assert_hardware_clear()
    finally:
        if process.poll() is None:
            process.kill()  # Retained Popen identity; HardwareLease never kills.
            process.wait(timeout=8)
        lease.close()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
    ownership.assert_hardware_clear()
    assert ownership.reconcile() is None and not path.exists()


_HARDWARE_OWNER_SCRIPT = r"""
import json, os, subprocess, sys, time
from pathlib import Path
from juart._memory_owner import HardwareLease, _identity
state, ready = map(Path, sys.argv[1:])
lease = HardwareLease(state)
lease.acquire()
argv, kwargs = lease.launch_worker(dict(os.environ))
process = subprocess.Popen(argv, stdin=sys.stdin, stdout=subprocess.DEVNULL, **kwargs)
lease.spawned(process)
ready.write_text(json.dumps(_identity(process.pid)))
process.wait(timeout=20)
lease.close()
"""


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_uart_worker_retains_lease_after_cli_parent_death(native_state):
    path, environment, directory = native_state
    ready = directory / "uart-ready"
    process = subprocess.Popen(
        [sys._base_executable, "-c", _HARDWARE_OWNER_SCRIPT, str(path), str(ready)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=environment,
    )
    try:
        _until(ready.exists)
        worker = json.loads(ready.read_text())
        assert ownership._alive(worker)
        if sys.platform == "linux":
            # Outside the owner's session; only the input pipe binds it to the owner.
            assert os.getsid(worker["pid"]) != os.getsid(process.pid)
        assert not path.exists()
        with pytest.raises(TransportError, match="lease"):
            ownership.MemoryOwner(path).acquire()
        process.kill()
        process.wait(timeout=8)
        assert ownership._alive(worker)
        # The test's writer keeps worker stdin open even after its CLI dies.
        with pytest.raises(TransportError, match="lease"):
            ownership.MemoryOwner(path).acquire()
        assert ownership.reconcile() is None
        process.stdin.close()  # EOF asks the real worker to exit normally.
        _until(lambda: not ownership._alive(worker))

        def released():
            try:
                ownership.assert_hardware_clear()
                return True
            except TransportError:
                return False

        _until(released)
        owner = ownership.MemoryOwner(path)
        owner.acquire()
        owner.finish()
        assert ownership.reconcile() is None
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
        process.stderr.close()


@pytest.mark.skipif(not NATIVE, reason="native Windows/Linux only")
def test_native_owner_crash_kills_tool_and_requires_explicit_recovery(native_state):
    process, ready, marker, release = _start_owner(native_state)
    try:
        _until(lambda: ready.exists() and marker.exists())
        tool = json.loads(marker.read_text())
        assert ownership._alive(tool)
        owner_identity = _assert_owner_process(process, native_state[0])
        if sys.platform == "linux":
            # Outside the owner's session: the parent-death signal alone ends the tool.
            assert os.getsid(tool["pid"]) != os.getsid(process.pid)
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
        assert ownership.reconcile() == _HELD
        assert ownership._read(native_state[0])["child"] is None
        _fresh_gate(native_state[1])
        release.touch()

        def recovered():
            try:
                return ownership.reconcile() == _RECOVERED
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux real high-numbered pidfd regression")
def test_native_linux_high_pidfd_terminate_reaps_only_owned_child(native_state, monkeypatch):
    import fcntl
    import resource

    limits = resource.getrlimit(resource.RLIMIT_NOFILE)
    if limits[0] <= 2048:
        resource.setrlimit(resource.RLIMIT_NOFILE, (2049, limits[1]))
    path, env, directory = native_state
    owner = ownership.MemoryOwner(path)
    owner.acquire()
    marker = directory / "high-pidfd-native-entered"
    argv, kwargs = owner.launch(
        [
            sys._base_executable,
            "-c",
            "from pathlib import Path; import sys,time; Path(sys.argv[1]).touch(); time.sleep(60)",
            str(marker),
        ],
        env,
    )
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
    owner.spawned(process)
    unrelated = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(60)"])
    opener = os.pidfd_open
    descriptors = []

    def high_pidfd(pid):
        assert pid == process.pid
        original = opener(pid)
        try:
            descriptor = fcntl.fcntl(original, fcntl.F_DUPFD_CLOEXEC, 2048)
        finally:
            os.close(original)
        descriptors.append(descriptor)
        return descriptor

    try:
        _until(marker.exists)
        with monkeypatch.context() as guarded:
            guarded.setattr(os, "pidfd_open", high_pidfd)
            guarded.setattr(os, "kill", Mock(side_effect=AssertionError("no numeric PID kill")))
            owner.terminate()
            assert len(descriptors) == 1 and descriptors[0] >= 2048
            assert owner._pidfd == descriptors[0]
            assert os.get_inheritable(descriptors[0]) is False
            assert process.wait(timeout=8) == -signal.SIGKILL
            assert unrelated.poll() is None
            owner.finish()
        ownership.assert_hardware_clear()
    finally:
        if process.poll() is None:
            owner.terminate()
            process.wait(timeout=8)
        owner.finish()
        process.stderr.close()
        if unrelated.poll() is None:
            unrelated.kill()
        unrelated.wait(timeout=8)
        resource.setrlimit(resource.RLIMIT_NOFILE, limits)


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


def _abandon(owner):
    """The owner process died: its lease closes and nothing clears the record."""
    lease = owner._lease
    (lease._lease if isinstance(lease, ownership.HardwareLease) else lease).close()


def test_startup_recovery_without_a_record_touches_nothing(journal, monkeypatch, tmp_path):
    absent = tmp_path / "absent" / "juart"
    monkeypatch.setattr(ownership, "state_directory", lambda: absent)
    reconcile = Mock(wraps=ownership.reconcile)
    monkeypatch.setattr(ownership, "reconcile", reconcile)
    assert ownership.recover_at_startup() is None
    # Neither the directory nor the lease file is created, and nothing is validated.
    reconcile.assert_not_called()
    assert not absent.parent.exists()


def test_startup_recovery_recovers_only_a_proven_dead_owner(journal, monkeypatch):
    path, _, locked = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    _abandon(owner)
    record = path.read_bytes()
    # The lease is free but the recorded owner is still alive: nothing is recovered,
    # and hardware access reports it as before.
    assert ownership.recover_at_startup() is None
    assert path.read_bytes() == record and not locked
    with pytest.raises(TransportError, match="unreconciled memory journal"):
        ownership.HardwareLease().acquire()
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    assert ownership.recover_at_startup() == _RECOVERED
    assert not path.exists() and not locked
    assert ownership.recover_at_startup() is None
    lease = ownership.HardwareLease()
    lease.acquire()
    lease.close()


def test_startup_recovery_on_macos_recovers_once_the_lease_is_free(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    _abandon(owner)
    assert ownership.recover_at_startup() == _RECOVERED
    assert not path.exists() and not locked
    assert ownership.recover_at_startup() is None


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_startup_recovery_leaves_a_live_owner_alone(journal, monkeypatch, platform):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", platform)
    owner = ownership.MemoryOwner() if platform == "linux" else ownership.LeasedToolOwner()
    owner.acquire()
    record = path.read_bytes()
    # :disconnect in another session shows this notice; startup shows nothing.
    assert ownership.reconcile() == _HELD
    assert ownership.recover_at_startup() is None
    assert path.read_bytes() == record and locked
    with pytest.raises(TransportError, match="Hardware is in use or its lease cannot"):
        ownership.HardwareLease().acquire()
    owner.finish()
    assert not path.exists() and not locked


@pytest.mark.parametrize(
    "refusal",
    ["invalid", "foreign", "public", "unreadable", "unwritable", "configuration", "unexpected"],
)
def test_startup_recovery_leaves_every_refusal_to_hardware_access(journal, monkeypatch, refusal):
    path, _, locked = journal
    restricted = {"public", "unreadable", "unwritable"}
    if refusal in restricted and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("POSIX permission bits that bind the current user")
    owner = ownership.MemoryOwner()
    owner.acquire()
    _abandon(owner)
    monkeypatch.setattr(ownership, "_alive", lambda value: False)
    expected = "unreconciled memory journal"
    if refusal == "invalid":
        path.write_text("{not json")
        path.chmod(0o600)
        expected = "journal is invalid"
    elif refusal == "foreign":
        # A valid record of another platform, as left by a copied state directory.
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "platform": "darwin", "owner": None}))
        path.chmod(0o600)
        with pytest.raises(TransportError, match="another platform"):
            ownership.reconcile()
    elif refusal == "public":
        path.chmod(0o644)
        expected = "must be private"
    elif refusal == "unreadable":
        path.parent.chmod(0o000)
        expected = "Hardware is in use or its lease cannot be acquired"
    elif refusal == "unwritable":
        # The record is readable and its owner is dead, but it cannot be removed.
        path.parent.chmod(0o500)
    elif refusal == "configuration":
        unavailable = ownership._configuration_error("LOCALAPPDATA is unavailable.")
        monkeypatch.setattr(ownership, "state_directory", Mock(side_effect=unavailable))
        expected = "LOCALAPPDATA is unavailable"
    else:
        monkeypatch.setattr(ownership, "reconcile", Mock(side_effect=RuntimeError("unexpected")))
    try:
        assert ownership.recover_at_startup() is None
        # The same message as before startup recovery existed.
        with pytest.raises(TransportError, match=expected):
            ownership.HardwareLease().acquire()
    finally:
        if refusal in {"unreadable", "unwritable"}:
            path.parent.chmod(0o700)
    assert path.exists() and not locked


_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
# A helper that starts what a custom script's `exec ... &` starts: a child with no
# terminal streams that stays in the helper's process group.
_HELPER_WITH_CHILD = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
    "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(60)\n"
)


def _helper_with_child(**kwargs):
    helper = subprocess.Popen(
        [sys.executable, "-c", _HELPER_WITH_CHILD], stdout=subprocess.PIPE, **kwargs
    )
    return helper, int(helper.stdout.readline())


def _running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        # Linux: exited, and its new parent has not collected the status yet.
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return True
    return state not in {"Z", "X"}


def _wait_gone(pid):
    deadline = time.monotonic() + 5
    while _running(pid):
        assert time.monotonic() < deadline, f"process {pid} is still running"
        time.sleep(0.01)


@_POSIX
@pytest.mark.real_process_group
def test_end_group_ends_an_isolated_helper_with_everything_it_started():
    helper, descendant = _helper_with_child(**ownership.signal_isolation())
    try:
        assert os.getpgid(descendant) == helper.pid != os.getpgrp()
        assert ownership._end_group(helper.pid) == helper.pid
        assert helper.wait(5) == -signal.SIGKILL
        assert ownership._group_ended(helper.pid)
        _wait_gone(descendant)
    finally:
        helper.kill()
        helper.stdout.close()


@_POSIX
@pytest.mark.real_process_group
def test_end_group_signals_nothing_for_a_helper_in_this_process_group():
    # Such a helper shares the group of juart itself and of the user's shell job.
    helper, descendant = _helper_with_child()
    try:
        assert os.getpgid(helper.pid) == os.getpgrp()
        assert ownership._end_group(helper.pid) is None
        time.sleep(0.1)
        assert helper.poll() is None and _running(descendant)
    finally:
        os.kill(descendant, signal.SIGKILL)
        helper.kill()
        helper.wait(5)
        helper.stdout.close()


@_POSIX
@pytest.mark.real_process_group
def test_end_group_signals_nothing_once_the_helper_is_collected():
    helper = subprocess.Popen([sys.executable, "-c", "pass"], **ownership.signal_isolation())
    helper.wait(5)
    # The number names no process of ours any more.
    assert ownership._end_group(helper.pid) is None


@_POSIX
@pytest.mark.real_process_group
def test_group_counts_as_running_until_its_last_member_has_exited():
    helper, descendant = _helper_with_child(**ownership.signal_isolation())
    try:
        os.kill(helper.pid, signal.SIGKILL)
        helper.wait(5)
        # The helper is gone and collected; what it started still runs in its group.
        assert _running(descendant)
        assert ownership._group_running(helper.pid)
        assert not ownership._group_ended(helper.pid, 0.05)
        os.killpg(helper.pid, signal.SIGKILL)
        assert ownership._group_ended(helper.pid)
    finally:
        helper.stdout.close()


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.real_process_group
def test_exited_but_uncollected_members_do_not_keep_a_group_running():
    helper, descendant = _helper_with_child(**ownership.signal_isolation())
    try:
        os.killpg(helper.pid, signal.SIGKILL)
        _wait_gone(descendant)
        # The helper has exited and this test has not collected it: the kernel still
        # lists it in the group, as it lists an orphan in a container without init.
        deadline = time.monotonic() + 5
        while _running(helper.pid):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        os.killpg(helper.pid, 0)
        assert not ownership._group_running(helper.pid)
        assert ownership._group_ended(helper.pid, 0)
    finally:
        helper.wait(5)
        helper.stdout.close()


def test_macos_tool_owner_ends_the_tool_group_and_confirms_it_before_release(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    ended, group_gone = [], [False]
    monkeypatch.setattr(ownership, "_end_group", lambda pid: ended.append(pid) or pid)
    monkeypatch.setattr(ownership, "_group_ended", lambda pgid: group_gone[0] and pgid == 4321)
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    record = ownership._read(path)
    owner.launch(["juart.backends._macos_memory", "1"], {})
    process = SimpleNamespace(returncode=None, pid=4321, kill=Mock())
    owner.spawned(process)
    owner.terminate()
    assert ended == [4321]
    process.kill.assert_called_once_with()
    process.returncode = -9
    # The tool is collected, but something a script started is still running: the
    # operation record and the lease stay.
    for _ in range(2):
        with pytest.raises(TransportError, match="process group still has live processes"):
            owner.finish()
        assert ownership._read(path) == record and locked
    # A retry signals nothing again: the tool's PID no longer names it.
    owner.terminate()
    assert ended == [4321]
    group_gone[0] = True
    owner.finish()
    assert not path.exists() and not locked


def test_macos_tool_owner_checks_no_group_after_a_run_that_ended_by_itself(journal, monkeypatch):
    path, _, locked = journal
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    monkeypatch.setattr(ownership, "_end_group", Mock(side_effect=AssertionError))
    monkeypatch.setattr(ownership, "_group_ended", Mock(side_effect=AssertionError))
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    owner.launch(["juart.backends._macos_memory", "1"], {})
    process = SimpleNamespace(returncode=0, pid=4321, kill=Mock())
    owner.spawned(process)
    owner.terminate()
    owner.finish()
    process.kill.assert_not_called()
    assert not path.exists() and not locked


@pytest.mark.parametrize("launcher_exited", [False, True])
def test_linux_owner_ends_the_launcher_group_only_while_the_launcher_is_pinned_alive(
    journal, monkeypatch, launcher_exited
):
    path, _, locked = journal
    owner = ownership.MemoryOwner()
    owner.acquire()
    argv, _ = owner.launch(["native"], {})
    process = SimpleNamespace(pid=456, returncode=None)
    owner.spawned(process)
    monkeypatch.setattr(os, "pidfd_open", Mock(return_value=901), raising=False)
    monkeypatch.setattr(ownership, "_linux_process", lambda pid: ({}, "S", os.getpid()))
    cmdline = b"".join(os.fsencode(arg) + b"\x00" for arg in argv)
    monkeypatch.setattr(Path, "read_bytes", lambda path: cmdline)
    send = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send, raising=False)
    close = os.close
    monkeypatch.setattr(os, "close", lambda fd: None if fd == 901 else close(fd))
    # Pinning sees a live launcher; the check just before the group kill may not.
    polls = iter([False, False, launcher_exited])
    monkeypatch.setattr(ownership, "_pidfd_exited", lambda fd: next(polls, True))
    ended, group_gone = [], [False]
    monkeypatch.setattr(ownership, "_end_group", lambda pid: ended.append(pid) or pid)
    monkeypatch.setattr(ownership, "_group_ended", lambda pgid: group_gone[0] and pgid == 456)
    owner.terminate()
    assert ended == ([] if launcher_exited else [456])
    send.assert_called_once_with(901, signal.SIGKILL)
    process.returncode = -9
    if not launcher_exited:
        with pytest.raises(TransportError, match="process group still has live processes"):
            owner.finish()
        assert path.exists() and locked
        group_gone[0] = True
    owner.finish()
    assert not path.exists() and not locked
