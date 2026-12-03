import asyncio
import shutil
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from juart import memory
from juart.backends import quartus
from juart.backends.base import Target, TransportError

CABLE = "USB-Blaster [USB-0]"


class FakeMemoryOwner:
    def __init__(self):
        self.events = []
        self.started = False
        self.process = None
        self.finish_error = None

    def acquire(self):
        self.events.append("acquire")

    def launch(self, argv, env):
        self.events.append("launch")
        return argv, {"env": env, "close_fds": True}

    def spawned(self, process=None):
        self.events.append("spawned")
        self.process = process
        self.started = process is not None

    def terminate(self):
        self.events.append("terminate")
        if self.process is not None and self.process.returncode is None:
            self.process.kill()

    def finish(self):
        self.events.append("finish")
        if self.process is not None:
            assert self.process.returncode is not None
            assert self.process.stdout.at_eof()
        if self.finish_error:
            raise self.finish_error
        self.started = False


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "MemoryOwner", FakeMemoryOwner)
    monkeypatch.setattr(memory, "reconcile", lambda: None)
    monkeypatch.setattr(quartus.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus.platform, "machine", lambda: "x86_64")
    directory = tmp_path / "quartus" / "linux64"
    directory.mkdir(parents=True)
    for name in ("libjtag_client.so", "libjtag_atlantic.so", "jtagconfig", "quartus_stp"):
        (directory / name).write_bytes(b"")
    hdl = tmp_path / "teacher scripts"
    hdl.mkdir()
    for name in ("memset.tcl", "memget.tcl"):
        (hdl / name).write_text("# External script stand-in; no hardware operations.\n")
    source = tmp_path / "input with spaces.mif"
    source.write_text("memory input")
    runner = memory.QuartusMemory(str(directory.parent), str(hdl))
    return runner, source


class Child:
    pid = 2468

    def __init__(self, chunks=(), *, code=0, blocked=False):
        self.returncode = None
        self.stdout = asyncio.StreamReader()
        self.exited = asyncio.Event()
        self.reading = asyncio.Event()
        self.code = code
        self.kills = 0
        self.blocked = blocked
        for chunk in chunks:
            self.stdout.feed_data(chunk)
        if not blocked:
            self.stdout.feed_eof()
            self.exited.set()

    async def wait(self):
        self.reading.set()
        await self.exited.wait()
        self.returncode = self.code
        return self.code

    def kill(self):
        self.kills += 1
        self.code = -9
        if not self.stdout.at_eof():
            self.stdout.feed_eof()
        self.exited.set()


async def test_reap_does_not_signal_a_child_with_pending_exit_callback():
    child = Child()

    def forbidden_signal():
        pytest.fail("Reaping must not issue a second PID-based signal")

    child.kill = forbidden_signal
    await memory._reap(child)
    assert child.returncode == 0


def spawn_child(monkeypatch, child, on_spawn=None):
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        if on_spawn is not None:
            on_spawn(args, kwargs)
        return child

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    return calls


def test_prepare_is_immutable_and_does_not_spawn(configured, monkeypatch):
    runner, source = configured

    def forbidden(*args, **kwargs):
        pytest.fail("prepare must never spawn a child")

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", forbidden)
    request = runner.prepare("memeset", "RAM exact ; $name", str(source))
    assert request.operation == "memeset"
    assert request.filename == source
    assert request.script.name == "memset.tcl"
    with pytest.raises(FrozenInstanceError):
        request.operation = "memget"
    assert not runner.busy


@pytest.mark.parametrize("instance", ["", "*", "ram?", "ram[0]", "ram]", "ram\\name", "a\x00b"])
def test_prepare_rejects_nonexact_instance(configured, instance):
    runner, source = configured
    with pytest.raises(TransportError, match="exact"):
        runner.prepare("memeset", instance, str(source))


@pytest.mark.parametrize("operation", ["mset", "mget", "memset", "MEMGET", ""])
def test_prepare_requires_canonical_operation(configured, operation):
    runner, source = configured
    with pytest.raises(TransportError, match="operation"):
        runner.prepare(operation, "ram", str(source))


@pytest.mark.parametrize("suffix", [".MIF", ".HEX", ".txt", ".mif.bak", ""])
def test_prepare_requires_lowercase_memory_suffix(configured, suffix):
    runner, source = configured
    with pytest.raises(TransportError, match="lowercase"):
        runner.prepare("memget", "ram", str(source.with_suffix(suffix)))


def test_prepare_rejects_bad_source_and_destination(configured, tmp_path):
    runner, source = configured
    with pytest.raises(TransportError, match="existing readable"):
        runner.prepare("memeset", "ram", str(tmp_path / "absent.hex"))
    with pytest.raises(TransportError, match="already exists"):
        runner.prepare("memget", "ram", str(source))
    with pytest.raises(TransportError, match="parent"):
        runner.prepare("memget", "ram", str(tmp_path / "absent" / "new.hex"))
    with pytest.raises(TransportError, match="NUL"):
        runner.prepare("memget", "ram", str(tmp_path / "a\x00.hex"))
    directory = tmp_path / "directory.hex"
    directory.mkdir()
    with pytest.raises(TransportError):
        runner.prepare("memeset", "ram", str(directory))


def test_prepare_rejects_dangling_destination_symlink(configured, tmp_path):
    runner, source = configured
    link = tmp_path / "dangling.hex"
    try:
        link.symlink_to(tmp_path / "absent")
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(TransportError, match="already exists"):
        runner.prepare("memget", "ram", str(link))


@pytest.mark.parametrize("which", ["script", "tool"])
def test_prepare_requires_external_script_and_native_tool(configured, which):
    runner, source = configured
    if which == "script":
        (Path(runner.hdl_dir) / "memset.tcl").unlink()
    else:
        (Path(runner.root) / "linux64" / "quartus_stp").unlink()
    with pytest.raises(TransportError, match="not found"):
        runner.prepare("memeset", "ram", str(source))


@pytest.mark.parametrize("kind", ["source", "script"])
def test_prepare_rejects_unreadable_files(configured, monkeypatch, kind):
    runner, source = configured
    selected = source if kind == "source" else Path(runner.hdl_dir) / "memset.tcl"
    original = Path.open

    def open_path(path, *args, **kwargs):
        if path == selected:
            raise PermissionError("unreadable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    with pytest.raises(TransportError, match="unreadable"):
        runner.prepare("memeset", "ram", str(source))


def test_prepare_windows_tool_and_native_paths(configured, monkeypatch):
    runner, source = configured
    monkeypatch.setattr(quartus.platform, "system", lambda: "Windows")
    directory = Path(runner.root) / "bin64"
    directory.mkdir()
    for name in ("jtag_client.dll", "jtag_atlantic.dll", "jtagconfig.exe", "quartus_stp.exe"):
        (directory / name).write_bytes(b"")
    request = runner.prepare("memeset", "ram", str(source))
    assert request.executable == directory / "quartus_stp.exe"
    assert request.installation.system == "Windows"


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_invalid_timeout(timeout):
    with pytest.raises(ValueError):
        memory.QuartusMemory(timeout=timeout)


async def test_run_argv_environment_streaming_and_reaped_success(configured, monkeypatch):
    runner, source = configured
    request = runner.prepare("memeset", "ram ; $(not-shell)", str(source))
    child = Child([b"\x1b[31mnotice\n", b"utf8: \xe2", b"\x98\x83\n"])
    calls = spawn_child(monkeypatch, child)
    notices = []
    await runner.run(request, Target(CABLE, 1, 7), notices.append)
    args, kwargs = calls[0]
    assert args == (
        str(request.executable),
        "-t",
        str(memory._GUARD),
        str(request.script),
        request.instance,
        str(source),
        CABLE,
        "1",
    )
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert kwargs["stderr"] == asyncio.subprocess.STDOUT
    assert kwargs["stdout"] == asyncio.subprocess.PIPE
    assert kwargs["env"]["LD_LIBRARY_PATH"] == str(request.installation.directory)
    assert "shell" not in kwargs
    assert "".join(notices) == "\x1b[31mnotice\nutf8: ☃\n"
    assert child.returncode == 0
    assert runner.started and not runner.busy


@pytest.mark.parametrize("cancel", [False, True])
async def test_owner_finishes_only_after_child_and_reader_release(configured, monkeypatch, cancel):
    runner, source = configured
    owner = FakeMemoryOwner()
    monkeypatch.setattr(memory, "MemoryOwner", lambda: owner)
    child = Child(blocked=cancel)
    spawned = asyncio.Event()
    spawn_child(monkeypatch, child, lambda args, kwargs: spawned.set())
    original = memory._reap

    async def reap(process):
        assert owner.events[-1] == "terminate"
        await original(process)
        owner.events.append("reaped")

    monkeypatch.setattr(memory, "_reap", reap)
    task = asyncio.create_task(
        runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    )
    await spawned.wait()
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    expected = ["acquire", "launch", "spawned"]
    if cancel:
        expected += ["terminate", "reaped"]
    assert owner.events == expected + ["finish"]
    assert runner.started and not runner.busy


async def test_finish_failure_retains_owner_until_close(configured, monkeypatch):
    runner, source = configured
    owner = FakeMemoryOwner()
    owner.finish_error = TransportError("job processes still owned", code="release")
    monkeypatch.setattr(memory, "MemoryOwner", lambda: owner)
    spawn_child(monkeypatch, Child())
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    assert runner.busy and runner._owner is owner and runner.started
    assert owner.events.count("finish") == 1
    owner.finish_error = None
    await runner.close()
    assert not runner.busy and runner.started


async def test_acquire_precedes_temporary_creation_and_spawn(configured, monkeypatch, tmp_path):
    runner, _ = configured
    events = []

    def acquire(owner):
        events.append("acquire")
        raise TransportError("dirty prior owner", code="release")

    def forbidden(*args, **kwargs):
        pytest.fail("No file or subprocess side effects before ownership")

    monkeypatch.setattr(FakeMemoryOwner, "acquire", acquire)
    monkeypatch.setattr(memory.tempfile, "mkstemp", forbidden)
    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", forbidden)
    with pytest.raises(TransportError, match="dirty prior owner"):
        await runner.run(
            runner.prepare("memget", "ram", str(tmp_path / "out.hex")), Target(), lambda text: None
        )
    assert events == ["acquire"] and not runner.busy and not runner.started


@pytest.mark.parametrize("operation", ["discover", "list", "connect"])
async def test_dirty_lease_blocks_direct_hardware_entry(configured, monkeypatch, operation):
    runner, _ = configured
    calls = []

    class BlockedLease:
        def acquire(self):
            calls.append("acquire")
            raise TransportError("dirty prior owner", code="release")

    async def forbidden(*args, **kwargs):
        pytest.fail("Hardware subprocess started while memory ownership is dirty")

    monkeypatch.setattr(quartus, "HardwareLease", BlockedLease)
    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", forbidden)
    transport = quartus.QuartusTransport(runner.root)
    with pytest.raises(TransportError, match="dirty prior owner"):
        if operation == "connect":
            await transport.connect(Target(CABLE, 1, 0))
        elif operation == "list":
            await quartus.list_cables(runner.root)
        else:
            await quartus._discover(quartus._installation(runner.root), [], 1.0, owner=transport)
    assert calls == ["acquire"]
    assert quartus.availability(runner.root)["available"]


async def test_worker_launch_borrows_lease_reserved_before_discovery(configured, monkeypatch):
    runner, _ = configured
    checks = []

    class Lease:
        def acquire(self):
            assert not checks, "Hardware lease must not be acquired reentrantly"
            checks.append("acquire")

        def launch_worker(self, env):
            checks.append("launch")
            raise TransportError("worker launch rejected", code="worker")

        def close(self):
            checks.append("close")

    async def discover(*args, owner, **kwargs):
        assert isinstance(owner._lease, Lease)
        checks.append("discovery")
        return f"1) {CABLE}\n"

    async def forbidden(*args, **kwargs):
        pytest.fail("UART worker started after launch was rejected")

    monkeypatch.setattr(quartus, "HardwareLease", Lease)
    monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", forbidden)
    transport = quartus.QuartusTransport(runner.root)
    with pytest.raises(TransportError, match="worker launch rejected"):
        await transport.connect(Target(CABLE, 1, 0))
    assert checks == ["acquire", "discovery", "launch", "close"]
    assert transport._lease is None


async def test_success_waits_for_child_exit(configured, monkeypatch):
    runner, source = configured
    child = Child(blocked=True)
    child.stdout.feed_eof()
    spawn_child(monkeypatch, child)
    task = asyncio.create_task(
        runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    )
    await child.reading.wait()
    assert runner.busy and not task.done()
    child.exited.set()
    await task
    assert child.returncode == 0
    assert not runner.busy


@pytest.mark.parametrize("device", [0, 2, -1, True, "1"])
async def test_invalid_device_never_spawns(configured, monkeypatch, device):
    runner, source = configured
    calls = spawn_child(monkeypatch, Child())
    with pytest.raises(TransportError, match="sole device"):
        await runner.run(
            runner.prepare("memeset", "ram", str(source)), Target(device=device), lambda text: None
        )
    assert not calls and not runner.busy and not runner.started


async def test_failed_exit_and_callback_failure_reap(configured, monkeypatch):
    runner, source = configured
    request = runner.prepare("memeset", "ram", str(source))
    child = Child(code=3)
    spawn_child(monkeypatch, child)
    with pytest.raises(TransportError, match="exit 3"):
        await runner.run(request, Target(), lambda text: None)
    assert child.returncode == 3 and not runner.busy
    child = Child([b"notice"], blocked=True)
    spawn_child(monkeypatch, child)

    def broken_notice(text):
        raise RuntimeError("notice failed")

    with pytest.raises(TransportError, match="notice failed"):
        await runner.run(request, Target(), broken_notice)
    assert child.returncode == -9 and not runner.busy


async def test_spawn_failure_releases_ownership(configured, monkeypatch):
    runner, source = configured

    async def spawn(*args, **kwargs):
        raise OSError("cannot execute")

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(TransportError, match="cannot execute"):
        await runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    assert not runner.busy and not runner.started


@pytest.mark.parametrize("size", [1024 * 1024, 1024 * 1024 + 1])
async def test_output_limit_is_combined_and_bounded(configured, monkeypatch, size):
    runner, source = configured
    child = Child([b"x" * size])
    spawn_child(monkeypatch, child)
    observed = 0

    def notice(text):
        nonlocal observed
        observed += len(text)

    if size == 1024 * 1024:
        await runner.run(runner.prepare("memeset", "ram", str(source)), Target(), notice)
    else:
        with pytest.raises(TransportError, match="output limit"):
            await runner.run(runner.prepare("memeset", "ram", str(source)), Target(), notice)
    assert observed <= 1024 * 1024
    assert child.returncode is not None and not runner.busy


async def test_timeout_reaps(configured, monkeypatch):
    runner, source = configured
    runner.timeout = 0.01
    child = Child(blocked=True)
    spawn_child(monkeypatch, child)
    with pytest.raises(TransportError) as error:
        await runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    assert error.value.code == "timeout"
    assert child.returncode == -9 and not runner.busy


async def test_cancellation_during_spawn_retains_and_reaps_child(configured, monkeypatch):
    runner, source = configured
    started, release = asyncio.Event(), asyncio.Event()
    child = Child(blocked=True)

    async def spawn(*args, **kwargs):
        started.set()
        await release.wait()
        return child

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    request = runner.prepare("memeset", "ram", str(source))
    task = asyncio.create_task(runner.run(request, Target(), lambda text: None))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert runner.busy and not task.done()
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.returncode == -9 and not runner.busy


@pytest.mark.parametrize("via_close", [False, True])
async def test_running_cancellation_and_close_reap(configured, monkeypatch, via_close):
    runner, source = configured
    started = asyncio.Event()
    child = Child(blocked=True)
    spawn_child(monkeypatch, child, lambda args, kwargs: started.set())
    task = asyncio.create_task(
        runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    )
    await started.wait()
    if via_close:
        await runner.close()
    else:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.returncode == -9 and not runner.busy
    await runner.close()


async def test_repeated_cancel_waits_for_cleanup(configured, monkeypatch):
    runner, source = configured
    started, reaping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    child = Child(blocked=True)
    spawn_child(monkeypatch, child, lambda args, kwargs: started.set())
    original = memory._reap

    async def reap(process):
        reaping.set()
        await release.wait()
        await original(process)

    monkeypatch.setattr(memory, "_reap", reap)
    task = asyncio.create_task(
        runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    )
    await started.wait()
    task.cancel()
    await reaping.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert runner.busy and not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert child.returncode == -9 and not runner.busy


async def test_reap_failure_retains_child_until_close_retry(configured, monkeypatch):
    runner, source = configured
    runner.timeout = 0.01
    child = Child(blocked=True)
    spawn_child(monkeypatch, child)
    original = memory._reap

    async def failed_reap(process):
        raise TransportError("cannot reap PID 2468", code="release")

    monkeypatch.setattr(memory, "_reap", failed_reap)
    request = runner.prepare("memeset", "ram", str(source))
    with pytest.raises(TransportError, match="cannot reap"):
        await runner.run(request, Target(), lambda text: None)
    assert runner.busy and runner._process is child and child.returncode is None
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    with pytest.raises(TransportError, match="cannot reap"):
        await runner.close()
    assert runner.busy
    monkeypatch.setattr(memory, "_reap", original)
    await runner.close()
    assert child.returncode == -9 and not runner.busy


@pytest.mark.parametrize("outcome", ["success", "exit", "collision", "cancel", "spawn"])
async def test_get_temp_publication_and_cleanup(configured, monkeypatch, tmp_path, outcome):
    runner, source = configured
    destination = tmp_path / "output.hex"
    request = runner.prepare("memget", "ram", str(destination))
    child = Child(code=3 if outcome == "exit" else 0, blocked=outcome == "cancel")
    started = asyncio.Event()
    temporary = None

    async def spawn(*args, **kwargs):
        nonlocal temporary
        temporary = Path(args[5])
        assert temporary.parent == destination.parent and temporary.suffix == ".hex"
        assert temporary != destination and temporary.exists()
        temporary.write_bytes(b"saved memory")
        if outcome == "collision":
            destination.write_bytes(b"user content")
        started.set()
        if outcome == "spawn":
            raise OSError("spawn failed")
        return child

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(runner.run(request, Target(), lambda text: None))
    await started.wait()
    if outcome == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif outcome == "success":
        await task
        assert destination.read_bytes() == b"saved memory"
    else:
        with pytest.raises(TransportError):
            await task
    if outcome == "collision":
        assert destination.read_bytes() == b"user content"
    elif outcome != "success":
        assert not destination.exists()
    assert temporary is not None and not temporary.exists()
    assert not runner.busy


async def test_get_reap_failure_keeps_temporary_until_close(configured, monkeypatch, tmp_path):
    runner, source = configured
    runner.timeout = 0.01
    destination = tmp_path / "output.mif"
    child = Child(blocked=True)
    spawn_child(monkeypatch, child)
    original = memory._reap

    async def failed_reap(process):
        raise TransportError("still owned", code="release")

    monkeypatch.setattr(memory, "_reap", failed_reap)
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(
            runner.prepare("memget", "ram", str(destination)), Target(), lambda text: None
        )
    temporary = runner._temporary
    assert temporary is not None and temporary.exists() and not destination.exists()
    monkeypatch.setattr(memory, "_reap", original)
    await runner.close()
    assert not temporary.exists() and not destination.exists() and not runner.busy


async def test_pending_spawn_timeout_retains_ownership_for_close(configured, monkeypatch):
    runner, source = configured
    runner.timeout = 0.01
    monkeypatch.setattr(memory, "_SPAWN_RELEASE_TIMEOUT", 0.01)
    release = asyncio.Event()
    child = Child(blocked=True)

    async def spawn(*args, **kwargs):
        await release.wait()
        return child

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    request = runner.prepare("memeset", "ram", str(source))
    with pytest.raises(TransportError, match="creation/release"):
        await runner.run(request, Target(), lambda text: None)
    assert runner.busy and runner._spawn is not None and not runner._spawn.cancelled()
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    release.set()
    await runner.close()
    assert child.returncode == -9 and not runner.busy


async def test_cancellation_reports_reap_failure_and_close_retries(configured, monkeypatch):
    runner, source = configured
    started = asyncio.Event()
    child = Child(blocked=True)
    spawn_child(monkeypatch, child, lambda args, kwargs: started.set())
    original = memory._reap

    async def failed_reap(process):
        raise TransportError("cannot release cancelled child", code="release")

    monkeypatch.setattr(memory, "_reap", failed_reap)
    task = asyncio.create_task(
        runner.run(runner.prepare("memeset", "ram", str(source)), Target(), lambda text: None)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(TransportError, match="cancelled child"):
        await task
    assert runner.busy and runner._process is child
    monkeypatch.setattr(memory, "_reap", original)
    await runner.close()
    assert child.returncode == -9 and not runner.busy


async def test_get_never_removes_replacement_temp(configured, monkeypatch, tmp_path):
    runner, source = configured
    destination = tmp_path / "output.hex"
    replacement = tmp_path / "replacement.hex"
    replacement.write_bytes(b"unrelated user file")
    temporary = None

    def replace_temp(args, kwargs):
        nonlocal temporary
        temporary = Path(args[5])
        # os.replace is used only by this adversarial test, not output publication.
        replacement.replace(temporary)

    spawn_child(monkeypatch, Child(), replace_temp)
    with pytest.raises(TransportError, match="replaced"):
        await runner.run(
            runner.prepare("memget", "ram", str(destination)), Target(), lambda text: None
        )
    assert temporary is not None and temporary.read_bytes() == b"unrelated user file"
    assert not destination.exists() and not runner.busy


async def test_close_cancellation_still_finishes_reaping(configured, monkeypatch):
    runner, source = configured
    child = Child(blocked=True)
    runner._process = child
    runner._owner = FakeMemoryOwner()
    runner._owner.spawned(child)
    reaping, release = asyncio.Event(), asyncio.Event()
    original = memory._reap

    async def reap(process):
        reaping.set()
        await release.wait()
        await original(process)

    monkeypatch.setattr(memory, "_reap", reap)
    closing = asyncio.create_task(runner.close())
    await reaping.wait()
    closing.cancel()
    await asyncio.sleep(0)
    assert runner.busy and not closing.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert child.returncode == -9 and not runner.busy


@pytest.mark.parametrize(
    "case,success",
    [
        ("safe", True),
        ("auto", True),
        ("no_cables", False),
        ("two_cables", False),
        ("wrong_cable", False),
        ("no_devices", False),
        ("two_devices", False),
        ("wrong_device", False),
        ("duplicate", False),
        ("missing", False),
        ("wrong_index", False),
        ("prefix", False),
        ("wildcard", False),
        ("script_error", False),
        ("second_duplicate", False),
        ("second_changed_index", False),
        ("second_changed_depth", False),
        ("second_changed_width", False),
        ("second_changed_metadata", False),
        ("second_missing", False),
        ("second_wrong_cable", False),
        ("second_wrong_device", False),
        ("second_extra_arg", False),
        ("second_unrelated", True),
        ("second_equivalent_record", True),
    ],
)
def test_tcl_guard_rejects_ambiguity_and_pins_validated_target(tmp_path, case, success):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh unavailable")
    teacher = tmp_path / "external teacher.tcl"
    teacher.write_text(
        'if {$argc != 2} {error "incorrect teacher argc"}\n'
        "set hw [lindex [get_hardware_names] 0]\n"
        "set dev [lindex [get_device_names -hardware_name $hw] 0]\n"
        'if {$hw ne "Cable A" || $dev ne "Device A"} {error "target drift"}\n'
        'if {$case eq "second_wrong_cable"} {set hw "Cable B"}\n'
        'if {$case eq "second_wrong_device"} {set dev "Device B"}\n'
        "set selection [list -hardware_name $hw -device_name $dev]\n"
        'if {$case eq "second_extra_arg"} {lappend selection -unexpected}\n'
        "set selected {}\n"
        "foreach candidate [get_editable_mem_instances {*}$selection] {\n"
        "  if {[string match [lindex $argv 0] [lindex $candidate 5]]} {\n"
        "    set selected $candidate\n"
        "    break\n"
        "  }\n"
        "}\n"
        'if {$selected ne [list 4 1024 8 rw metadata "ram exact" tail]} {\n'
        '  error "wrong editable instance record"\n'
        "}\n"
        'if {$instance_calls != 2} {error "instance was not re-enumerated"}\n'
        + ('error "teacher failed"\n' if case == "script_error" else "")
        + 'puts "TEACHER_OK [lindex $argv 0] [lindex $argv 1]"\n'
    )
    harness = tmp_path / "harness.tcl"
    harness.write_text(
        "set case [lindex $argv 0]\n"
        "set teacher [lindex $argv 1]\n"
        "set guard [lindex $argv 2]\n"
        "set hardware_calls 0\n"
        "set device_calls 0\n"
        "set instance_calls 0\n"
        "proc get_hardware_names {} {\n"
        "  global case hardware_calls\n"
        "  incr hardware_calls\n"
        '  if {$hardware_calls > 1} {return [list "UNSAFE Cable"]}\n'
        '  if {$case eq "no_cables"} {return {}}\n'
        '  if {$case eq "two_cables"} {return [list "Cable A" "Cable B"]}\n'
        '  return [list "Cable A"]\n'
        "}\n"
        "proc get_device_names {args} {\n"
        "  global case device_calls\n"
        "  incr device_calls\n"
        '  if {$device_calls > 1} {return [list "UNSAFE Device"]}\n'
        '  if {$case eq "no_devices"} {return {}}\n'
        '  if {$case eq "two_devices"} {return [list "Device A" "Device B"]}\n'
        '  return [list "Device A"]\n'
        "}\n"
        "proc get_editable_mem_instances {args} {\n"
        "  global case instance_calls\n"
        "  incr instance_calls\n"
        '  if {$case eq "missing"} {return [list [list 0 x x x x other]]}\n'
        '  if {$case eq "wrong_index"} {return [list [list 0 x x x "ram exact" other]]}\n'
        '  if {$case eq "prefix"} {return [list [list 0 x x x x "ram exact extra"]]}\n'
        '  set entry [list 4 1024 8 rw metadata "ram exact" tail]\n'
        '  if {$case eq "duplicate"} {return [list $entry $entry]}\n'
        "  if {$instance_calls > 1} {\n"
        '    if {$case eq "second_duplicate"} {\n'
        "      return [list [lreplace $entry 0 0 9] $entry]\n"
        "    }\n"
        '    if {$case eq "second_changed_index"} {lset entry 0 9}\n'
        '    if {$case eq "second_changed_depth"} {lset entry 1 2048}\n'
        '    if {$case eq "second_changed_width"} {lset entry 2 16}\n'
        '    if {$case eq "second_changed_metadata"} {lset entry 6 changed}\n'
        '    if {$case eq "second_missing"} {return {}}\n'
        '    if {$case eq "second_unrelated"} {\n'
        '      return [list [lreplace $entry 5 5 "other ram"] $entry]\n'
        "    }\n"
        '    if {$case eq "second_equivalent_record"} {\n'
        '      set entry "4  1024 8 rw metadata {ram exact} tail"\n'
        "    }\n"
        "  }\n"
        "  return [list $entry]\n"
        "}\n"
        'proc qexit {arg} {puts stderr "QEXIT $arg"; exit 7}\n'
        'set cable "Cable A"\n'
        "set device 1\n"
        'set instance "ram exact"\n'
        'if {$case eq "auto"} {set cable ""; set device ""}\n'
        'if {$case eq "wrong_cable"} {set cable "Cable B"}\n'
        'if {$case eq "wrong_device"} {set device 2}\n'
        'if {$case eq "wildcard"} {set instance "ram*"}\n'
        "set argc 5\n"
        'set argv [list $teacher $instance "output with spaces.hex" $cable $device]\n'
        "source $guard\n"
    )
    result = subprocess.run(
        [tclsh, str(harness), case, str(teacher), str(memory._GUARD)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if success:
        assert result.returncode == 0, result.stderr
        assert "TEACHER_OK ram exact output with spaces.hex" in result.stdout
    else:
        assert result.returncode == 7
        assert "QEXIT -error" in result.stderr
        assert "TEACHER_OK" not in result.stdout
        if case.startswith("second_"):
            expected = (
                "Unexpected memory hardware/device selection"
                if case in {"second_wrong_cable", "second_wrong_device", "second_extra_arg"}
                else "Editable memory instance changed after validation"
            )
            assert expected in result.stderr
