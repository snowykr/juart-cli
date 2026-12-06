import asyncio
import errno
import os
import shutil
import stat
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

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
    hdl = tmp_path / "script scripts"
    hdl.mkdir()
    for name in ("memset.tcl", "memget.tcl"):
        (hdl / name).write_text("# External script stand-in; no hardware operations.\n")
    source = tmp_path / "input with spaces.mif"
    source.write_text("memory input")
    runner = memory.QuartusMemory(str(directory.parent), str(hdl))
    yield runner, source
    if runner._prepared is not None:
        runner.discard(runner._prepared)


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
    assert request.script == Path(runner.hdl_dir).resolve() / "memset.tcl"
    with pytest.raises(FrozenInstanceError):
        request.operation = "memget"
    with pytest.raises(FrozenInstanceError):
        request.input_filename = source
    assert not runner.busy
    assert request.input_filename != source
    assert request.input_filename.read_bytes() == source.read_bytes()
    runner.discard(request)
    assert not request.input_filename.exists()


@pytest.mark.parametrize(
    "operation, script_name", [("memeset", "memset.tcl"), ("memget", "memget.tcl")]
)
def test_prepare_uses_bundled_scripts_by_default(
    configured, monkeypatch, tmp_path, operation, script_name
):
    configured_runner, source = configured
    monkeypatch.chdir(tmp_path)
    runner = memory.QuartusMemory(configured_runner.root)
    filename = source if operation == "memeset" else tmp_path / "output.hex"
    request = runner.prepare(operation, "ram", str(filename))
    try:
        expected = Path(memory.__file__).resolve().parent / "examples" / "scripts" / script_name
        assert request.script == expected
        assert request.script.is_absolute()
        assert request.script.is_file()
    finally:
        runner.discard(request)


@pytest.mark.parametrize("suffix", [".mif", ".hex"])
@pytest.mark.parametrize("mutation", ["inplace", "replace"])
async def test_set_uses_private_prepared_bytes(configured, monkeypatch, suffix, mutation):
    runner, source = configured
    source = source.with_suffix(suffix)
    prepared = bytes(range(256)) * 1024 + b"\x00\r\n\xff\x1a"
    source.write_bytes(prepared)
    request = runner.prepare("memeset", "ram", str(source))
    snapshot = request.input_filename
    assert request.filename == source and snapshot != source
    assert snapshot.suffix == suffix and snapshot.read_bytes() == prepared
    if os.name != "nt":
        assert stat.S_IMODE(snapshot.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600
    changed = b"changed original after prepare"
    if mutation == "replace":
        replacement = source.with_name("replacement" + suffix)
        replacement.write_bytes(changed)
        replacement.replace(source)
    else:
        source.write_bytes(changed)

    def check_input(args, kwargs):
        assert Path(args[5]) == snapshot
        assert Path(args[5]).read_bytes() == prepared
        assert source.read_bytes() == changed

    spawn_child(monkeypatch, Child(), check_input)
    await runner.run(request, Target(), lambda text: None)
    assert not snapshot.exists() and not snapshot.parent.exists()
    assert source.read_bytes() == changed


@pytest.mark.parametrize("mutation", ["none", "append", "truncate"])
def test_prepare_streams_single_open_regular_source(configured, monkeypatch, mutation):
    runner, source = configured
    prepared = b"\x00\r\n\xff\x1a" * memory._COPY_CHUNK_SIZE
    source.write_bytes(prepared)
    original_open, original_fdopen = os.open, os.fdopen
    opened = []
    reads = []

    def open_source(path, *args, **kwargs):
        descriptor = original_open(path, *args, **kwargs)
        if Path(path) == source:
            opened.append(descriptor)
        return descriptor

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def read(self, size):
            assert 0 < size <= memory._COPY_CHUNK_SIZE
            assert sum(reads) + size <= len(prepared)
            reads.append(size)
            chunk = self.stream.read(size)
            if mutation == "append":
                # Keep appending: copying must still stop at the initial fstat size.
                with source.open("ab") as writer:
                    writer.write(b"extra source bytes")
            elif mutation == "truncate" and len(reads) == 1:
                source.write_bytes(b"short")
            return chunk

    def fdopen(descriptor, mode, *args, **kwargs):
        stream = original_fdopen(descriptor, mode, *args, **kwargs)
        return Reader(stream) if descriptor in opened and mode == "rb" else stream

    monkeypatch.setattr(os, "open", open_source)
    monkeypatch.setattr(os, "fdopen", fdopen)
    if mutation == "none":
        request = runner.prepare("memeset", "ram", str(source))
        assert request.input_filename.read_bytes() == prepared
        assert source.read_bytes() == prepared
    else:
        with pytest.raises(TransportError, match="changed while preparing"):
            runner.prepare("memeset", "ram", str(source))
        assert runner._snapshot is None and runner._prepared is None
    assert len(opened) == 1 and len(reads) > 1


@pytest.mark.parametrize("mutation", ["size", "timestamp"])
def test_prepare_rejects_source_change_and_cleans_snapshot(configured, monkeypatch, mutation):
    runner, source = configured
    original_fstat = os.fstat
    checks = 0
    snapshots = []

    def fstat(descriptor):
        nonlocal checks
        checks += 1
        if checks == 2:
            snapshots.append(Path(runner._snapshot.name))
            if mutation == "timestamp":
                before = source.stat()
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            else:
                source.write_bytes(b"changed source length")
        return original_fstat(descriptor)

    monkeypatch.setattr(os, "fstat", fstat)
    with pytest.raises(TransportError, match="changed while preparing"):
        runner.prepare("memeset", "ram", str(source))
    assert snapshots and not snapshots[0].exists()
    assert runner._snapshot is None and runner._prepared is None and not runner.busy


@pytest.mark.parametrize(
    "system, changed_field, success",
    [
        ("nt", None, True),
        ("nt", "descriptor_ctime", False),
        ("nt", "st_dev", False),
        ("nt", "st_ino", False),
        ("nt", "st_mode", False),
        ("nt", "st_size", False),
        ("nt", "st_mtime_ns", False),
        ("posix", None, False),
    ],
)
def test_prepare_platform_timestamp_comparisons(
    configured, monkeypatch, system, changed_field, success
):
    runner, source = configured
    original_stat = Path.stat
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    before = source.stat()
    metadata = {field: getattr(before, field) for field in fields}
    checks = 0

    def fstat(descriptor):
        nonlocal checks
        checks += 1
        result = dict(metadata)
        if checks == 2 and changed_field == "descriptor_ctime":
            result["st_ctime_ns"] += 1_000_000_000
        return SimpleNamespace(**result)

    def path_stat(path, *args, **kwargs):
        if path != source:
            return original_stat(path, *args, **kwargs)
        result = dict(metadata)
        # Model Windows 3.12: stable fstat change time differs from stat creation time.
        result["st_ctime_ns"] -= 1_000_000_000
        if changed_field in fields:
            result[changed_field] += 1
        return SimpleNamespace(**result)

    # Replace only memory's module reference; changing global os.name breaks pathlib.
    native_os = SimpleNamespace(**vars(os))
    native_os.name = system
    native_os.fstat = fstat
    monkeypatch.setattr(memory, "os", native_os)
    monkeypatch.setattr(Path, "stat", path_stat)
    if success:
        request = runner.prepare("memeset", "ram", str(source))
        assert request.input_filename.read_bytes() == b"memory input"
        runner.discard(request)
    else:
        with pytest.raises(TransportError, match="changed while preparing"):
            runner.prepare("memeset", "ram", str(source))
    assert checks == 2 and runner._snapshot is None and runner._prepared is None
    assert source.read_bytes() == b"memory input"


def test_prepare_copy_failure_cleans_snapshot(configured, monkeypatch):
    runner, source = configured
    directories = []

    def fail_copy(*args, **kwargs):
        directories.append(Path(runner._snapshot.name))
        raise OSError("cannot create snapshot file")

    monkeypatch.setattr(memory.tempfile, "mkstemp", fail_copy)
    with pytest.raises(TransportError, match="cannot create snapshot"):
        runner.prepare("memeset", "ram", str(source))
    assert directories and not directories[0].exists()
    assert runner._snapshot is None and runner._prepared is None
    assert source.read_text() == "memory input"


async def test_discard_and_close_clean_unconsumed_snapshot(configured):
    runner, source = configured
    request = runner.prepare("memeset", "ram", str(source))
    snapshot = request.input_filename
    assert not runner.busy
    with pytest.raises(TransportError, match="already prepared"):
        runner.prepare("memeset", "ram", str(source))
    assert snapshot.read_bytes() == source.read_bytes()
    runner.discard(request)
    runner.discard(request)
    assert not snapshot.parent.exists()
    next_request = runner.prepare("memeset", "ram", str(source))
    runner.discard(request)
    assert next_request.input_filename.exists()
    await runner.close()
    assert not next_request.input_filename.parent.exists()
    assert source.read_text() == "memory input"


async def test_snapshot_cleanup_failure_is_retryable_on_close(configured, monkeypatch):
    runner, source = configured
    request = runner.prepare("memeset", "ram", str(source))
    snapshot = runner._snapshot
    cleanup = snapshot.cleanup

    def failed_cleanup():
        raise OSError("snapshot still open")

    monkeypatch.setattr(snapshot, "cleanup", failed_cleanup)
    with pytest.raises(TransportError, match="snapshot still open"):
        runner.discard(request)
    assert runner._prepared is request and request.input_filename.exists()
    with pytest.raises(TransportError, match="already prepared"):
        runner.prepare("memeset", "ram", str(source))
    monkeypatch.setattr(snapshot, "cleanup", cleanup)
    await runner.close()
    assert not request.input_filename.parent.exists()
    assert runner._prepared is None and source.read_text() == "memory input"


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


def test_prepare_probes_destination_hard_links_and_leaves_no_trace(
    configured, monkeypatch, tmp_path
):
    runner, source = configured
    directory = tmp_path / "dumps"
    directory.mkdir()
    (directory / "kept.hex").write_bytes(b"kept")
    destination = directory / "new.hex"
    links = []
    original_link = os.link

    def link(first, second, **kwargs):
        # The same relationship as publication: both names in the destination directory.
        assert kwargs == {"follow_symlinks": False}
        assert Path(first).parent == Path(second).parent == directory
        assert destination not in {Path(first), Path(second)}
        original_link(first, second, **kwargs)
        assert Path(first).samefile(second)
        links.append((first, second))

    monkeypatch.setattr(os, "link", link)
    request = runner.prepare("memget", "ram", str(destination))
    assert len(links) == 1 and not os.path.lexists(destination)
    assert os.listdir(directory) == ["kept.hex"]
    runner.discard(request)
    # Only a dump is published by hard link.
    links.clear()
    runner.discard(runner.prepare("memeset", "ram", str(source)))
    assert links == []


def test_prepare_rejects_destination_without_hard_links(configured, monkeypatch, tmp_path):
    runner, _ = configured
    directory = tmp_path / "exfat volume"
    directory.mkdir()

    def link(first, second, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted", str(first))

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(
        memory.asyncio,
        "create_subprocess_exec",
        lambda *args, **kwargs: pytest.fail("the tool must not run"),
    )
    with pytest.raises(TransportError) as error:
        runner.prepare("memget", "ram", str(directory / "new.hex"))
    message = str(error.value)
    assert message.startswith("Cannot prepare memory operation: cannot create a hard link in ")
    assert str(directory) in message and "Operation not permitted" in message
    assert message.endswith("its filesystem must support hard links")
    assert os.listdir(directory) == [] and not runner.busy and runner._prepared is None


def test_prepare_rejects_destination_directory_it_cannot_write(configured, monkeypatch, tmp_path):
    runner, _ = configured
    original_open = os.open

    def open_file(path, flags, *args, **kwargs):
        if Path(path).parent == tmp_path and flags & os.O_CREAT:
            assert flags & os.O_EXCL  # Never open an existing shared pathname for writing.
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_file)
    with pytest.raises(
        TransportError, match="cannot create files in memory destination directory .*denied"
    ):
        runner.prepare("memget", "ram", str(tmp_path / "new.hex"))
    assert runner._prepared is None


@pytest.fixture(params=[0o022, 0o027, 0o077])
def umask(request):
    """Run under an explicit umask, whatever the ambient one is."""
    if os.name == "nt":
        pytest.skip("POSIX permission bits")
    previous = os.umask(request.param)
    try:
        yield request.param
    finally:
        os.umask(previous)


async def test_published_dump_has_the_umask_default_mode(configured, monkeypatch, tmp_path, umask):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    spawn_child(monkeypatch, Child(), lambda args, kwargs: Path(args[5]).write_bytes(b"dump"))
    await runner.run(runner.prepare("memget", "ram", str(destination)), Target(), lambda text: None)
    assert destination.read_bytes() == b"dump"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o666 & ~umask
    assert os.umask(umask) == umask  # The process umask is read, never changed.


async def test_published_dump_keeps_private_mode_when_mode_change_is_refused(
    configured, monkeypatch, tmp_path, umask
):
    runner, _ = configured
    destination = tmp_path / "output.hex"

    def fchmod(descriptor, mode):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "fchmod", fchmod)
    spawn_child(monkeypatch, Child(), lambda args, kwargs: Path(args[5]).write_bytes(b"dump"))
    notices = []
    await runner.run(runner.prepare("memget", "ram", str(destination)), Target(), notices.append)
    assert destination.read_bytes() == b"dump"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert notices == [
        f"Memory dump {destination} is readable by its owner only; "
        "its permissions could not be changed: [Errno 1] Operation not permitted"
    ]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_dump_stays_private_until_it_is_published(configured, monkeypatch, tmp_path):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    previous = os.umask(0o022)
    try:
        request = runner.prepare("memget", "ram", str(destination))
        real_link, linked = os.link, []

        def link(source, target, **kwargs):
            linked.append(stat.S_IMODE(os.stat(source).st_mode))
            real_link(source, target, **kwargs)

        monkeypatch.setattr(os, "link", link)
        spawn_child(monkeypatch, Child(), lambda args, kwargs: Path(args[5]).write_bytes(b"dump"))
        await runner.run(request, Target(), lambda text: None)
    finally:
        os.umask(previous)
    assert linked == [0o600]
    assert stat.S_IMODE(destination.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_failed_publication_never_widens_the_staging_file(configured, monkeypatch, tmp_path):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    previous = os.umask(0o022)
    try:
        request = runner.prepare("memget", "ram", str(destination))
        changed = []
        real_fchmod = os.fchmod
        monkeypatch.setattr(
            os, "fchmod", lambda fd, mode: (changed.append(mode), real_fchmod(fd, mode))[1]
        )

        def collide(args, kwargs):
            Path(args[5]).write_bytes(b"dump")
            destination.write_bytes(b"other")  # Appears after the preflight check.

        spawn_child(monkeypatch, Child(), collide)
        with pytest.raises(TransportError, match="Cannot publish memory dump"):
            await runner.run(request, Target(), lambda text: None)
    finally:
        os.umask(previous)
    assert changed == []
    assert destination.read_bytes() == b"other"
    assert not list(tmp_path.glob(".juart-memory-*"))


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
    original_os_open = os.open

    def open_source(path, *args, **kwargs):
        if Path(path) == selected:
            raise PermissionError("unreadable")
        return original_os_open(path, *args, **kwargs)

    def open_path(path, *args, **kwargs):
        if path == selected:
            raise PermissionError("unreadable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    monkeypatch.setattr(os, "open", open_source)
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
        str(request.input_filename),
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
    assert not request.input_filename.exists()
    assert source.read_text() == "memory input"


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


@pytest.mark.parametrize("operation", ["memeset", "memget"])
async def test_finish_failure_retains_owner_until_close(configured, monkeypatch, operation):
    runner, source = configured
    owner = FakeMemoryOwner()
    owner.finish_error = TransportError("job processes still owned", code="release")
    monkeypatch.setattr(memory, "MemoryOwner", lambda: owner)
    spawn_child(monkeypatch, Child())
    filename = source if operation == "memeset" else source.with_name("output.hex")
    request = runner.prepare(operation, "ram", str(filename))
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    assert runner.busy and runner._owner is owner and runner.started
    assert owner.events.count("finish") == 1
    retained = request.input_filename if operation == "memeset" else runner._temporary
    runner.discard(request)
    assert retained.exists()
    owner.finish_error = None
    await runner.close()
    assert not runner.busy and runner.started
    assert not retained.parent.exists()


async def test_acquire_precedes_temporary_creation_and_spawn(configured, monkeypatch, tmp_path):
    runner, _ = configured
    events = []

    def acquire(owner):
        events.append("acquire")
        raise TransportError("dirty prior owner", code="release")

    def forbidden(*args, **kwargs):
        pytest.fail("No file or subprocess side effects before ownership")

    monkeypatch.setattr(FakeMemoryOwner, "acquire", acquire)
    monkeypatch.setattr(memory, "private_temporary_directory", forbidden)
    monkeypatch.setattr(memory.tempfile, "mkstemp", forbidden)
    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", forbidden)
    with pytest.raises(TransportError, match="dirty prior owner"):
        await runner.run(
            runner.prepare("memget", "ram", str(tmp_path / "out.hex")), Target(), lambda text: None
        )
    assert events == ["acquire"] and not runner.busy and not runner.started


@pytest.mark.parametrize("operation", ["memeset", "memget"])
async def test_untrusted_private_temp_root_blocks_native_operation(
    configured, monkeypatch, operation
):
    runner, source = configured

    def reject_root(**kwargs):
        raise OSError("Temporary directory can be replaced by another account")

    def forbidden(*args, **kwargs):
        pytest.fail("No file or native child may be created under an untrusted root")

    monkeypatch.setattr(memory, "private_temporary_directory", reject_root)
    monkeypatch.setattr(memory.tempfile, "mkstemp", forbidden)
    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", forbidden)
    filename = source if operation == "memeset" else source.with_name("output.hex")
    with pytest.raises(TransportError, match="replaced by another account"):
        request = runner.prepare(operation, "ram", str(filename))
        await runner.run(request, Target(), lambda text: None)
    assert not runner.busy and runner._prepared is None and not runner.started
    assert source.read_bytes() == b"memory input"
    if operation == "memget":
        assert not filename.exists()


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
    request = runner.prepare("memeset", "ram", str(source))
    with pytest.raises(TransportError, match="sole device"):
        await runner.run(request, Target(device=device), lambda text: None)
    assert not calls and not runner.busy and not runner.started
    assert not request.input_filename.parent.exists()
    assert source.read_text() == "memory input"


async def test_failed_exit_and_callback_failure_reap(configured, monkeypatch):
    runner, source = configured
    request = runner.prepare("memeset", "ram", str(source))
    child = Child(code=3)
    spawn_child(monkeypatch, child)
    with pytest.raises(TransportError, match="exit 3"):
        await runner.run(request, Target(), lambda text: None)
    assert child.returncode == 3 and not runner.busy
    assert not request.input_filename.parent.exists()
    assert source.read_text() == "memory input"
    child = Child([b"notice"], blocked=True)
    spawn_child(monkeypatch, child)

    def broken_notice(text):
        raise RuntimeError("notice failed")

    request = runner.prepare("memeset", "ram", str(source))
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
    runner.discard(request)
    assert request.input_filename.exists()
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    with pytest.raises(TransportError, match="cannot reap"):
        await runner.close()
    assert runner.busy
    # Interpreter shutdown must not remove input beneath the retained native child.
    runner._snapshot._finalizer()
    assert request.input_filename.read_bytes() == source.read_bytes()
    monkeypatch.setattr(memory, "_reap", original)
    await runner.close()
    assert child.returncode == -9 and not runner.busy
    assert not request.input_filename.exists()
    assert source.read_text() == "memory input"


@pytest.mark.parametrize("suffix", [".mif", ".hex"])
@pytest.mark.parametrize("outcome", ["success", "exit", "collision", "cancel", "spawn"])
async def test_get_temp_publication_and_cleanup(configured, monkeypatch, tmp_path, outcome, suffix):
    runner, source = configured
    destination = tmp_path / ("output" + suffix)
    request = runner.prepare("memget", "ram", str(destination))
    child = Child(code=3 if outcome == "exit" else 0, blocked=outcome == "cancel")
    started = asyncio.Event()
    temporary = None

    async def spawn(*args, **kwargs):
        nonlocal temporary
        temporary = Path(args[5])
        assert temporary.parent != destination.parent and temporary.suffix == suffix
        assert not temporary.is_relative_to(destination.parent)
        assert temporary != destination and temporary.exists()
        if os.name != "nt":
            assert stat.S_IMODE(temporary.parent.stat().st_mode) == 0o700
            assert stat.S_IMODE(temporary.stat().st_mode) == 0o600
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
    assert temporary is not None and not temporary.exists() and not temporary.parent.exists()
    assert not runner.busy


async def test_get_copies_binary_chunks_to_same_directory_open_fd(
    configured, monkeypatch, tmp_path
):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    payload = bytes(range(256)) * 1024 + b"\x00\r\n\xff\x1a"
    private = None
    reads, publication_fds = [], []
    original_fdopen, original_open, original_link = os.fdopen, os.open, os.link

    def write_dump(args, kwargs):
        nonlocal private
        private = Path(args[5])
        private.write_bytes(payload)

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def read(self, size):
            assert 0 < size <= memory._COPY_CHUNK_SIZE
            reads.append(size)
            return self.stream.read(size)

    def fdopen(descriptor, mode, *args, **kwargs):
        stream = original_fdopen(descriptor, mode, *args, **kwargs)
        if mode == "rb":
            return Reader(stream)
        if mode == "wb":
            publication_fds.append(descriptor)
        return stream

    def open_file(path, flags, *args, **kwargs):
        if Path(path).parent == destination.parent and flags & (os.O_WRONLY | os.O_RDWR):
            assert flags & os.O_EXCL  # Only mkstemp may open a shared pathname for writing.
        return original_open(path, flags, *args, **kwargs)

    def link(source, target, **kwargs):
        assert Path(source).parent == destination.parent
        assert Path(source).parent != private.parent
        assert kwargs == {"follow_symlinks": False}
        pinned = os.fstat(publication_fds[0])  # FD stays open through publication.
        current = Path(source).stat()
        assert (pinned.st_dev, pinned.st_ino) == (current.st_dev, current.st_ino)
        original_link(source, target, **kwargs)

    request = runner.prepare("memget", "ram", str(destination))
    spawn_child(monkeypatch, Child(), write_dump)
    monkeypatch.setattr(os, "fdopen", fdopen)
    monkeypatch.setattr(os, "open", open_file)
    monkeypatch.setattr(os, "link", link)
    await runner.run(request, Target(), lambda text: None)
    assert destination.read_bytes() == payload and len(reads) > 1
    assert len(publication_fds) == 1 and not private.parent.exists() and not runner.busy


@pytest.fixture
def replaceable_open_temp(tmp_path):
    descriptor, name = memory.tempfile.mkstemp(dir=tmp_path)
    try:
        try:
            Path(name).unlink()
        except PermissionError:
            pytest.skip("OS prevents replacing an open publication temporary file")
    finally:
        os.close(descriptor)
        Path(name).unlink(missing_ok=True)


@pytest.mark.parametrize("timing", ["before-copy", "during-copy"])
async def test_get_shared_temp_symlink_cannot_redirect_copy(
    configured, monkeypatch, tmp_path, timing, replaceable_open_temp
):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    victim = tmp_path / "victim.hex"
    victim.write_bytes(b"unrelated victim bytes")
    probe = tmp_path / "probe"
    try:
        probe.symlink_to(victim)
    except OSError:
        pytest.skip("symlinks unavailable")
    probe.unlink()
    publication = None
    original_mkstemp, original_fdopen = memory.tempfile.mkstemp, os.fdopen

    def replace_publication():
        publication.unlink()
        publication.symlink_to(victim)

    def mkstemp(*args, **kwargs):
        nonlocal publication
        descriptor, name = original_mkstemp(*args, **kwargs)
        if Path(kwargs["dir"]) == destination.parent:
            publication = Path(name)
            if timing == "before-copy":
                replace_publication()
        return descriptor, name

    class Writer:
        def __init__(self, stream):
            self.stream = stream
            self.replaced = False

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def flush(self):
            self.stream.flush()

        def write(self, chunk):
            if not self.replaced:
                replace_publication()
                self.replaced = True
            return self.stream.write(chunk)

    def fdopen(descriptor, mode, *args, **kwargs):
        stream = original_fdopen(descriptor, mode, *args, **kwargs)
        return Writer(stream) if mode == "wb" and timing == "during-copy" else stream

    request = runner.prepare("memget", "ram", str(destination))
    spawn_child(
        monkeypatch, Child(), lambda args, kwargs: Path(args[5]).write_bytes(b"dump" * 50000)
    )
    monkeypatch.setattr(memory.tempfile, "mkstemp", mkstemp)
    monkeypatch.setattr(os, "fdopen", fdopen)
    with pytest.raises(TransportError, match="publication temporary file was replaced"):
        await runner.run(request, Target(), lambda text: None)
    assert victim.read_bytes() == b"unrelated victim bytes"
    assert not os.path.lexists(destination) and publication.is_symlink()
    assert publication.resolve() == victim and not runner.busy


@pytest.mark.parametrize(
    "fault",
    ["link-error", "collision", "source-replaced", "source-symlink", "destination-replaced"],
)
async def test_get_publication_failure_preserves_unowned_entries(
    configured, monkeypatch, tmp_path, fault
):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    publication = None
    private = None
    original_link = os.link

    def write_dump(args, kwargs):
        nonlocal private
        private = Path(args[5])
        private.write_bytes(b"memory dump")

    def link(source, target, **kwargs):
        nonlocal publication
        publication = Path(source)
        if fault == "link-error":
            raise OSError("publication unavailable")
        if fault == "collision":
            destination.write_bytes(b"unrelated destination")
        elif fault in {"source-replaced", "source-symlink"}:
            replacement = tmp_path / "replacement"
            if fault == "source-symlink":
                victim = tmp_path / "victim"
                victim.write_bytes(b"unrelated source")
                try:
                    replacement.symlink_to(victim)
                except OSError:
                    pytest.skip("symlinks unavailable")
            else:
                replacement.write_bytes(b"unrelated source")
            try:
                replacement.replace(publication)
            except PermissionError:
                pytest.skip("OS prevents replacing an open publication temporary file")
        original_link(source, target, **kwargs)
        if fault == "destination-replaced":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"unrelated destination")
            replacement.replace(destination)

    request = runner.prepare("memget", "ram", str(destination))
    spawn_child(monkeypatch, Child(), write_dump)
    monkeypatch.setattr(os, "link", link)
    with pytest.raises(TransportError) as error:
        await runner.run(request, Target(), lambda text: None)
    if fault in {"link-error", "collision"}:
        # A failed publication step is named as such, not as a failure of the tool.
        assert str(error.value).startswith(f"Cannot publish memory dump to {destination}: ")
        assert "operation failed" not in str(error.value)
    if fault == "link-error":
        assert "publication unavailable" in str(error.value)
        assert not destination.exists()
    elif fault == "source-replaced":
        assert destination.read_bytes() == publication.read_bytes() == b"unrelated source"
    elif fault == "source-symlink":
        assert publication.is_symlink() and publication.read_bytes() == b"unrelated source"
        assert not os.path.lexists(destination) or destination.is_symlink()
        assert (tmp_path / "victim").read_bytes() == b"unrelated source"
    else:
        assert destination.read_bytes() == b"unrelated destination"
    if fault not in {"source-replaced", "source-symlink"}:
        assert not publication.exists()
    assert not private.parent.exists() and not runner.busy


@pytest.mark.parametrize("stage", ["private-file", "publication-file", "private-directory"])
async def test_get_cleanup_failure_can_retry_close(configured, monkeypatch, tmp_path, stage):
    runner, _ = configured
    destination = tmp_path / "output.hex"
    private = None
    original_unlink, original_rmdir = Path.unlink, Path.rmdir

    def write_dump(args, kwargs):
        nonlocal private
        private = Path(args[5])
        private.write_bytes(b"memory dump")

    def unlink(path, *args, **kwargs):
        if (stage == "private-file" and path == private) or (
            stage == "publication-file" and path == runner._publication
        ):
            raise OSError("owned dump still open")
        return original_unlink(path, *args, **kwargs)

    def rmdir(path, *args, **kwargs):
        if stage == "private-directory" and private is not None and path == private.parent:
            raise OSError("owned dump still open")
        return original_rmdir(path, *args, **kwargs)

    spawn_child(monkeypatch, Child(), write_dump)
    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(Path, "rmdir", rmdir)
    with pytest.raises(TransportError, match="owned dump still open"):
        await runner.run(
            runner.prepare("memget", "ram", str(destination)), Target(), lambda text: None
        )
    assert runner.busy and private.parent.exists()
    assert private.exists() == (stage != "private-directory")
    assert destination.read_bytes() == b"memory dump"
    with pytest.raises(TransportError, match="owned dump still open"):
        await runner.close()
    monkeypatch.setattr(Path, "unlink", original_unlink)
    monkeypatch.setattr(Path, "rmdir", original_rmdir)
    await runner.close()
    assert not runner.busy and not private.parent.exists()
    assert destination.read_bytes() == b"memory dump"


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
    assert temporary.parent != destination.parent
    runner._output_directory._finalizer()
    assert temporary.exists() and temporary.parent.exists()
    monkeypatch.setattr(memory, "_reap", original)
    await runner.close()
    assert not temporary.exists() and not temporary.parent.exists()
    assert not destination.exists() and not runner.busy


@pytest.mark.parametrize("operation", ["memeset", "memget"])
async def test_pending_spawn_timeout_retains_ownership_for_close(
    configured, monkeypatch, operation
):
    runner, source = configured
    runner.timeout = 0.01
    monkeypatch.setattr(memory, "_SPAWN_RELEASE_TIMEOUT", 0.01)
    release = asyncio.Event()
    child = Child(blocked=True)

    async def spawn(*args, **kwargs):
        await release.wait()
        return child

    monkeypatch.setattr(memory.asyncio, "create_subprocess_exec", spawn)
    filename = source if operation == "memeset" else source.with_name("output.hex")
    request = runner.prepare(operation, "ram", str(filename))
    with pytest.raises(TransportError, match="creation/release"):
        await runner.run(request, Target(), lambda text: None)
    assert runner.busy and runner._spawn is not None and not runner._spawn.cancelled()
    retained = request.input_filename if operation == "memeset" else runner._temporary
    runner.discard(request)
    assert retained.exists()
    if operation == "memget":
        runner._output_directory._finalizer()
        assert retained.exists()
    with pytest.raises(TransportError, match="still owned"):
        await runner.run(request, Target(), lambda text: None)
    release.set()
    await runner.close()
    assert child.returncode == -9 and not runner.busy
    assert not retained.exists() and not retained.parent.exists()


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


@pytest.mark.parametrize("timing", ["spawn", "open"])
async def test_get_never_removes_replacement_temp(configured, monkeypatch, tmp_path, timing):
    runner, source = configured
    destination = tmp_path / "output.hex"
    replacement = tmp_path / "replacement.hex"
    replacement.write_bytes(b"unrelated user file")
    temporary = None
    original_open = os.open

    def replace_temp(args, kwargs):
        nonlocal temporary
        temporary = Path(args[5])
        if timing == "spawn":
            # os.replace is used only by this adversarial test, not output publication.
            replacement.replace(temporary)

    def open_file(path, *args, **kwargs):
        if temporary is not None and Path(path) == temporary and timing == "open":
            replacement.replace(temporary)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_file)
    spawn_child(monkeypatch, Child(), replace_temp)
    with pytest.raises(TransportError, match="replaced"):
        await runner.run(
            runner.prepare("memget", "ram", str(destination)), Target(), lambda text: None
        )
    assert temporary is not None and temporary.read_bytes() == b"unrelated user file"
    assert not destination.exists() and not runner.busy
    temporary.unlink()
    temporary.parent.rmdir()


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
        ("no_cables_auto", False),
        ("two_cables", True),
        ("two_cables_second", True),
        ("two_cables_absent", False),
        ("two_cables_auto", False),
        ("duplicate_cables", False),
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
        ("second_duplicate_option", False),
        ("second_missing_value", False),
        ("second_unknown_option", False),
        ("second_reordered", True),
        ("no_instances", False),
        ("unnamed", False),
        ("second_unrelated", True),
        ("second_equivalent_record", True),
    ],
)
def test_tcl_guard_rejects_ambiguity_and_pins_validated_target(tmp_path, case, success):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh unavailable")
    script = tmp_path / "external script.tcl"
    script.write_text(
        'if {$argc != 2} {error "incorrect script argc"}\n'
        "set hw [lindex [get_hardware_names] 0]\n"
        "set dev [lindex [get_device_names -hardware_name $hw] 0]\n"
        'if {$hw ne "Cable A" || $dev ne "Device A"} {error "target drift"}\n'
        'if {$case eq "second_wrong_cable"} {set hw "Cable B"}\n'
        'if {$case eq "second_wrong_device"} {set dev "Device B"}\n'
        "set selection [list -hardware_name $hw -device_name $dev]\n"
        'if {$case eq "second_extra_arg"} {lappend selection -unexpected}\n'
        'if {$case eq "second_duplicate_option"} {\n'
        "  set selection [list -hardware_name $hw -hardware_name $hw]\n"
        "}\n"
        'if {$case eq "second_missing_value"} {\n'
        "  set selection [list -hardware_name $hw -device_name]\n"
        "}\n"
        'if {$case eq "second_unknown_option"} {\n'
        "  set selection [list -hardware_name $hw -device $dev]\n"
        "}\n"
        'if {$case eq "second_reordered"} {\n'
        "  set selection [list -device_name $dev -hardware_name $hw]\n"
        "}\n"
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
        + ('error "script failed"\n' if case == "script_error" else "")
        + 'puts "SCRIPT_OK [lindex $argv 0] [lindex $argv 1]"\n'
    )
    harness = tmp_path / "harness.tcl"
    harness.write_text(
        "set case [lindex $argv 0]\n"
        "set script [lindex $argv 1]\n"
        "set guard [lindex $argv 2]\n"
        "set hardware_calls 0\n"
        "set device_calls 0\n"
        "set instance_calls 0\n"
        "proc get_hardware_names {} {\n"
        "  global case hardware_calls\n"
        "  incr hardware_calls\n"
        '  if {$hardware_calls > 1} {return [list "UNSAFE Cable"]}\n'
        "  if {$case in {no_cables no_cables_auto}} {return {}}\n"
        '  if {$case in {two_cables two_cables_auto}} {return [list "Cable A" "Cable B"]}\n'
        '  if {$case eq "two_cables_second"} {return [list "Cable B" "Cable A"]}\n'
        '  if {$case eq "two_cables_absent"} {return [list "Cable B" "Cable C"]}\n'
        '  if {$case eq "duplicate_cables"} {return [list "Cable A" "Cable A"]}\n'
        '  return [list "Cable A"]\n'
        "}\n"
        "proc get_device_names {args} {\n"
        "  global case device_calls\n"
        "  incr device_calls\n"
        '  if {$device_calls > 1} {return [list "UNSAFE Device"]}\n'
        # The guard asks for the devices of the selected cable only.
        '  if {$args ne [list -hardware_name "Cable A"]} {error "wrong cable queried"}\n'
        '  if {$case eq "no_devices"} {return {}}\n'
        '  if {$case eq "two_devices"} {return [list "Device A" "Device B"]}\n'
        '  return [list "Device A"]\n'
        "}\n"
        "proc get_editable_mem_instances {args} {\n"
        "  global case instance_calls\n"
        "  incr instance_calls\n"
        # The guard forwards one canonical argument list, whatever order the script used.
        '  if {$args ne [list -hardware_name "Cable A" -device_name "Device A"]} {\n'
        '    error "noncanonical selection"\n'
        "  }\n"
        '  if {$case eq "no_instances"} {return {}}\n'
        '  if {$case eq "unnamed"} {return [list [list 0 16 8 RW RAM] [list 1 32 8 RW RAM ""]]}\n'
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
        'if {$case in {no_cables_auto two_cables_auto}} {set cable ""}\n'
        'if {$case eq "wrong_cable"} {set cable "Cable B"}\n'
        'if {$case eq "wrong_device"} {set device 2}\n'
        'if {$case eq "wildcard"} {set instance "ram*"}\n'
        "set argc 5\n"
        'set argv [list $script $instance "output with spaces.hex" $cable $device]\n'
        "source $guard\n"
    )
    result = subprocess.run(
        [tclsh, str(harness), case, str(script), str(memory._GUARD)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if success:
        assert result.returncode == 0, result.stderr
        assert "SCRIPT_OK ram exact output with spaces.hex" in result.stdout
    else:
        assert result.returncode == 7
        assert "QEXIT -error" in result.stderr
        assert "SCRIPT_OK" not in result.stdout
        if case == "script_error":
            # The script's own failure keeps its file and line, without guard frames.
            line = script.read_text().splitlines().index('error "script failed"') + 1
            assert "juart memory script error: script failed\n" in result.stderr
            assert f'external script.tcl" line {line})' in result.stderr
            assert "juart_memory_guard" not in result.stderr
            assert "juart memory guard:" not in result.stderr
            return
        # Guard refusals stay one short message without a Tcl stack.
        assert "juart memory guard: " in result.stderr
        assert "while executing" not in result.stderr
        assert "juart memory script error" not in result.stderr
        if case.startswith("second_"):
            expected = (
                "Editable memory instance changed after validation"
                if case
                in {
                    "second_duplicate",
                    "second_changed_index",
                    "second_changed_depth",
                    "second_changed_width",
                    "second_changed_metadata",
                    "second_missing",
                }
                else "Unexpected memory hardware/device selection"
            )
            assert expected in result.stderr
        unselected = (
            "Memory operations without a selected cable require exactly one hardware cable; "
            "a session connected with --cable selects one. "
        )
        expected = {
            "no_cables": "Memory cable 'Cable A' (the session's selected cable) was not found. "
            "No cables found.\n",
            "wrong_cable": "Memory cable 'Cable B' (the session's selected cable) was not "
            "found. Cables found:\n  Cable A\n",
            "two_cables_absent": "Memory cable 'Cable A' (the session's selected cable) was "
            "not found. Cables found:\n  Cable B\n  Cable C\n",
            "duplicate_cables": "2 cables are named 'Cable A'; the name must be unique. "
            "Cables found:\n  Cable A\n  Cable A\n",
            "no_cables_auto": unselected + "No cables found.\n",
            "two_cables_auto": unselected + "Cables found:\n  Cable A\n  Cable B\n",
        }.get(case)
        if expected is not None:
            assert "juart memory guard: " + expected in result.stderr
        listing = "Instances found, as index: name (depth x width):\n"
        expected = {
            "missing": "No editable memory instance is named 'ram exact' (names are "
            f"case-sensitive). {listing}  0: other (x x x)\n",
            "prefix": f"(names are case-sensitive). {listing}  0: ram exact extra (x x x)\n",
            "wrong_index": f"(names are case-sensitive). {listing}  0: other (x x x)\n",
            "unnamed": f"{listing}  0: (unnamed) (16 x 8)\n  1: (unnamed) (32 x 8)\n",
            "duplicate": "2 editable memory instances are named 'ram exact'; the name must "
            f"be unique. {listing}  4: ram exact (1024 x 8)\n  4: ram exact (1024 x 8)\n",
            "no_instances": "The design has no editable memory instances; cannot select "
            "'ram exact'\n",
        }.get(case)
        if expected is not None:
            assert expected in result.stderr


def test_tcl_guard_cable_listing_is_bounded_printable_ascii(tmp_path):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh unavailable")
    harness = tmp_path / "harness.tcl"
    harness.write_text(
        "proc get_hardware_names {} {\n"
        '  set names [list "a\\x1b\\[31m\\u00e9\\nb" [string repeat N 300]]\n'
        '  for {set index 2} {$index < 40} {incr index} {lappend names "Cable $index"}\n'
        "  return $names\n"
        "}\n"
        "proc qexit {arg} {exit 7}\n"
        "set guard [lindex $argv 0]\n"
        "set argc 5\n"
        'set argv [list unused.tcl ram out.hex "caf\\u00e9" ""]\n'
        "source $guard\n"
    )
    result = subprocess.run(
        [tclsh, str(harness), str(memory._GUARD)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 7
    lines = result.stderr.splitlines()
    assert lines[0] == (
        "juart memory guard: Memory cable 'caf?' (the session's selected cable) was not "
        "found. Cables found:"
    )
    # Cable names are long identifiers: 256 characters each, the first 32 cables.
    assert lines[1] == "  a?[31m??b"
    assert lines[2] == "  " + "N" * 256 + "..."
    assert lines[3:33] == [f"  Cable {index}" for index in range(2, 32)]
    assert lines[33:] == ["  ... and 8 more"]
    assert result.stderr.isascii()


def test_tcl_guard_instance_listing_is_bounded_printable_ascii(tmp_path):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh unavailable")
    harness = tmp_path / "harness.tcl"
    harness.write_text(
        "proc get_hardware_names {} {return [list cable]}\n"
        "proc get_device_names {args} {return [list device]}\n"
        "proc get_editable_mem_instances {args} {\n"
        '  set records [list [list 0 8 8 RW RAM "a\\x1b\\[31m\\u00e9\\nb"]]\n'
        "  lappend records [list 1 8 8 RW RAM [string repeat N 100]]\n"
        "  for {set index 2} {$index < 40} {incr index} {\n"
        '    lappend records [list $index 8 8 RW RAM "M$index"]\n'
        "  }\n"
        "  return $records\n"
        "}\n"
        "proc qexit {arg} {exit 7}\n"
        "set guard [lindex $argv 0]\n"
        "set argc 5\n"
        'set argv [list unused.tcl "caf\\u00e9" out.hex "" ""]\n'
        "source $guard\n"
    )
    result = subprocess.run(
        [tclsh, str(harness), str(memory._GUARD)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 7
    lines = result.stderr.splitlines()
    assert lines[0].startswith("juart memory guard: No editable memory instance is named 'caf?'")
    # The first 32 records, one per line, then the count of the rest.
    assert lines[1] == "  0: a?[31m??b (8 x 8)"
    assert lines[2] == "  1: " + "N" * 64 + "... (8 x 8)"
    assert lines[3:33] == [f"  {index}: M{index} (8 x 8)" for index in range(2, 32)]
    assert lines[33:] == ["  ... and 8 more"]
    assert result.stderr.isascii()
