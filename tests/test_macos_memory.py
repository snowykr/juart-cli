"""MacOSMemory lifecycle: preflight, real isolated tool child, lease release."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from juart import _memory_owner as ownership
from juart import memory
from juart.backends.base import Target, TransportError

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="native Darwin leased tool child")
CABLE = "usbblaster:6001:1:3:-"


@pytest.fixture
def state(monkeypatch, tmp_path):
    directory = tmp_path / "state"
    monkeypatch.setattr(ownership, "state_directory", lambda: directory)
    return directory


@pytest.fixture
def scripts(tmp_path):
    directory = tmp_path / "custom scripts"
    directory.mkdir()
    for name in ("memset.tcl", "memget.tcl"):
        (directory / name).write_text("# replaced by the test guard\n")
    return directory


def test_command_runs_the_guard_and_script_through_the_leased_module(scripts, monkeypatch):
    monkeypatch.setattr(memory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(memory, "_embedded_tcl_available", lambda: True)
    runner = memory.MacOSMemory(str(scripts), timeout=12.5)
    request = runner.prepare("memget", "DMEM", str(scripts / "dump.mif"))
    try:
        output = Path("/private/out.mif")
        argv, env = runner._command(request, output, Target(CABLE, 1, None))
        assert argv == [
            "juart.backends._macos_memory",
            "12.5",
            str(memory._GUARD),
            str(scripts.resolve() / "memget.tcl"),
            "DMEM",
            str(output),
            CABLE,
            "1",
        ]
        assert env["JUART_RUN_HARDWARE"] == "0"
        assert request.installation is None
    finally:
        runner.discard(request)


def test_missing_embedded_tcl_rejects_during_preflight(scripts, monkeypatch, tmp_path):
    monkeypatch.setattr(memory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(memory, "_embedded_tcl_available", lambda: False)
    source = tmp_path / "input.mif"
    source.write_text("WIDTH=8;")
    runner = memory.MacOSMemory(str(scripts))
    with pytest.raises(TransportError, match="tkinter"):
        runner.prepare("memeset", "DMEM", str(source))
    assert runner._prepared is None and runner._snapshot is None and not runner.busy


def test_timeout_contract_matches_the_tool_child(scripts):
    from juart.backends import _macos_memory as tool

    assert memory.MacOSMemory.MAX_TIMEOUT == tool.MAX_TIMEOUT
    assert memory.MacOSMemory(str(scripts), timeout=tool.MAX_TIMEOUT).timeout == 3600.0
    with pytest.raises(ValueError, match="at most 3600 seconds on macOS"):
        memory.MacOSMemory(str(scripts), timeout=3600.5)
    with pytest.raises(ValueError, match="finite and positive"):
        memory.MacOSMemory(str(scripts), timeout=float("inf"))


def test_runner_names_keep_the_quartus_wording():
    assert memory.QuartusMemory.TOOL_NAME == "Quartus memory tool"
    assert memory.MacOSMemory.TOOL_NAME == "memory tool"


def test_oversized_memeset_input_is_refused_before_any_copy(scripts, monkeypatch, tmp_path):
    monkeypatch.setattr(memory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(memory, "_embedded_tcl_available", lambda: True)
    source = tmp_path / "huge.mif"
    with source.open("wb") as handle:
        handle.truncate(64 * 1024 * 1024 + 1)  # sparse: no real data is written
    created = []
    real = memory.private_temporary_directory
    monkeypatch.setattr(
        memory,
        "private_temporary_directory",
        lambda **kwargs: created.append(kwargs) or real(**kwargs),
    )
    runner = memory.MacOSMemory(str(scripts))
    with pytest.raises(TransportError, match="67108865 bytes; the limit is 67108864 bytes"):
        runner.prepare("memeset", "DMEM", str(source))
    assert not created and runner._snapshot is None and runner._prepared is None
    exact = tmp_path / "exact.mif"
    with exact.open("wb") as handle:
        handle.truncate(64 * 1024 * 1024)
    request = runner.prepare("memeset", "DMEM", str(exact))
    try:
        assert request.input_filename.stat().st_size == 64 * 1024 * 1024
    finally:
        runner.discard(request)
    assert memory.QuartusMemory._INPUT_LIMIT is None


def test_native_runner_requires_macos(scripts, monkeypatch):
    monkeypatch.setattr(memory.platform, "system", lambda: "Linux")
    with pytest.raises(TransportError, match="requires macOS"):
        memory.MacOSMemory(str(scripts)).prepare("memget", "DMEM", str(scripts / "x.mif"))


class GuardedRunner(memory.MacOSMemory):
    """Real bootstrap, lease and embedded Tcl; the guard is a hardware-free script."""

    def __init__(self, hdl_dir, guard, **kwargs):
        super().__init__(hdl_dir, **kwargs)
        self.guard = guard

    def _command(self, request, filename, target):
        argv, env = super()._command(request, filename, target)
        argv[2] = str(self.guard)
        return argv, env


def guard(tmp_path, body):
    path = tmp_path / "guard.tcl"
    path.write_text("lassign $argv script instance filename cable device\n" + body)
    return path


def lease_is_free(state):
    lease = ownership.HardwareLease(state / "memory.json")
    lease.acquire()
    lease.close()
    return True


@darwin
async def test_real_tool_publishes_memget_output_and_streams_text(state, scripts, tmp_path):
    body = (
        'puts "tool says $instance"\nset f [open $filename w]\nputs -nonewline $f DATA\nclose $f\n'
    )
    runner = GuardedRunner(str(scripts), guard(tmp_path, body))
    destination = tmp_path / "dump.mif"
    request = runner.prepare("memget", "DMEM", str(destination))
    notices = []
    await runner.run(request, Target(CABLE, 1, None), notices.append)
    assert destination.read_bytes() == b"DATA"
    assert "tool says DMEM" in "".join(notices)
    assert not runner.busy and runner.started
    assert lease_is_free(state)


@darwin
async def test_real_tool_dump_over_the_publication_limit_is_not_published(
    state, scripts, tmp_path, monkeypatch
):
    # A custom script can write any file through Tcl; publication still bounds it.
    monkeypatch.setattr(memory.MacOSMemory, "_PUBLISH_LIMIT", 4)
    body = "set f [open $filename w]\nputs -nonewline $f DATA+\nclose $f\n"
    runner = GuardedRunner(str(scripts), guard(tmp_path, body))
    destination = tmp_path / "dump.mif"
    request = runner.prepare("memget", "DMEM", str(destination))
    with pytest.raises(TransportError, match="exceeds the 4-byte limit; nothing was published"):
        await runner.run(request, Target(CABLE, 1, None), lambda text: None)
    assert not destination.exists()
    assert not list(tmp_path.glob(".juart-memory-*"))
    assert not runner.busy
    assert lease_is_free(state)


def test_publication_limit_applies_only_to_the_macos_tool():
    assert memory.MacOSMemory._PUBLISH_LIMIT == 64 * 1024 * 1024
    assert memory.QuartusMemory._PUBLISH_LIMIT is None


@darwin
async def test_real_tool_exit_status_is_a_memory_failure(state, scripts, tmp_path):
    runner = GuardedRunner(str(scripts), guard(tmp_path, 'puts stderr "refused"\nexit 3\n'))
    request = runner.prepare("memget", "DMEM", str(tmp_path / "dump.mif"))
    notices = []
    with pytest.raises(TransportError, match=r"exit 3"):
        await runner.run(request, Target(CABLE, 1, None), notices.append)
    assert "refused" in "".join(notices)
    assert not (tmp_path / "dump.mif").exists()
    assert not runner.busy
    assert lease_is_free(state)


@darwin
async def test_real_tool_timeout_kills_reaps_and_releases_the_lease(state, scripts, tmp_path):
    runner = GuardedRunner(str(scripts), guard(tmp_path, "after 60000\n"), timeout=1.0)
    request = runner.prepare("memget", "DMEM", str(tmp_path / "dump.mif"))
    started = time.monotonic()
    with pytest.raises(TransportError) as error:
        await runner.run(request, Target(CABLE, 1, None), lambda text: None)
    assert error.value.code == "timeout"
    assert str(error.value) == "Memory tool operation timed out."
    assert time.monotonic() - started < 10
    assert not runner.busy
    assert lease_is_free(state)


@darwin
async def test_real_tool_cancellation_reaps_before_returning(state, scripts, tmp_path):
    runner = GuardedRunner(str(scripts), guard(tmp_path, "puts ready\nflush stdout\nafter 60000\n"))
    request = runner.prepare("memget", "DMEM", str(tmp_path / "dump.mif"))
    ready = asyncio.Event()
    task = asyncio.create_task(
        runner.run(request, Target(CABLE, 1, None), lambda text: ready.set())
    )
    await asyncio.wait_for(ready.wait(), 20)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not runner.busy
    assert lease_is_free(state)


@darwin
async def test_held_lease_blocks_the_tool_before_spawn(state, scripts, tmp_path):
    holder = ownership.HardwareLease(state / "memory.json")
    holder.acquire()
    try:
        runner = GuardedRunner(str(scripts), guard(tmp_path, "puts never\n"))
        request = runner.prepare("memget", "DMEM", str(tmp_path / "dump.mif"))
        with pytest.raises(TransportError, match="in use"):
            await runner.run(request, Target(CABLE, 1, None), lambda text: None)
        assert not runner.started
    finally:
        holder.close()


@darwin
def test_tool_exits_when_its_owner_closes_stdin(tmp_path):
    script = guard(tmp_path, "after 60000\n")
    lease = os.open(os.devnull, os.O_RDONLY)
    try:
        bootstrap = Path(memory.__file__).with_name("_bootstrap.py")
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                str(bootstrap),
                "juart.backends._macos_memory",
                str(lease),
                "--",
                "30",
                str(script),
                str(script),
                "DMEM",
                str(tmp_path / "x.mif"),
                CABLE,
                "1",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(lease,),
        )
        time.sleep(1.0)
        process.stdin.close()
        assert process.wait(timeout=10) == 125
    finally:
        os.close(lease)


@darwin
async def test_real_tool_exit_inside_catch_ends_the_process(state, scripts, tmp_path):
    marker = tmp_path / "marker"
    body = f"catch {{exit 5}}\nclose [open {{{marker}}} w]\nexit 9\n"
    runner = GuardedRunner(str(scripts), guard(tmp_path, body))
    request = runner.prepare("memget", "DMEM", str(tmp_path / "dump.mif"))
    with pytest.raises(TransportError, match=r"exit 5"):
        await runner.run(request, Target(CABLE, 1, None), lambda text: None)
    assert not marker.exists()
    assert lease_is_free(state)


def _child(tmp_path, timeout, body):
    script = guard(tmp_path, body)
    lease = os.open(os.devnull, os.O_RDONLY)
    bootstrap = Path(memory.__file__).with_name("_bootstrap.py")
    command = [sys.executable, "-I", "-S", str(bootstrap), "juart.backends._macos_memory"]
    command += [str(lease), "--", timeout, str(script), str(script), "DMEM"]
    command += [str(tmp_path / "x.mif"), CABLE, "1"]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=(lease,),
    )
    return process, lease


@darwin
def test_tool_watchdog_stops_a_busy_tcl_loop(tmp_path):
    process, lease = _child(tmp_path, "1", "while 1 {}\n")
    try:
        started = time.monotonic()
        assert process.wait(timeout=15) == 124
        assert time.monotonic() - started < 10
    finally:
        process.kill()
        process.stdin.close()
        os.close(lease)


_KILLED_OWNER = r"""
import asyncio, sys
from juart import memory
from juart.backends.base import Target

scripts, guard, destination, cable = sys.argv[1:]


class Runner(memory.MacOSMemory):
    def _command(self, request, filename, target):
        argv, env = super()._command(request, filename, target)
        argv[2] = guard
        return argv, env


async def main():
    runner = Runner(scripts)
    request = runner.prepare("memget", "DMEM", destination)
    await runner.run(request, Target(cable, 1, None), lambda text: print(text, flush=True))


asyncio.run(main())
"""


@darwin
def test_killed_owner_leaves_a_record_that_blocks_until_recovery(monkeypatch, scripts, tmp_path):
    # A real CLI-side owner is killed while its tool runs, so nothing in-process can
    # report the outcome; the next juart must learn that memory state is unknown.
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    monkeypatch.setattr(ownership, "state_directory", lambda: xdg / "juart")
    script = guard(tmp_path, 'puts "tool running"\nflush stdout\nafter 60000\n')
    owner = subprocess.Popen(
        [sys.executable, "-c", _KILLED_OWNER, str(scripts), str(script)]
        + [str(tmp_path / "dump.mif"), CABLE],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "XDG_STATE_HOME": str(xdg)},
    )
    try:
        assert b"tool running" in owner.stdout.readline()
        assert (xdg / "juart" / "memory.json").exists()
        owner.kill()
        owner.wait(timeout=5)
        deadline = time.monotonic() + 10
        while True:
            # The orphaned tool sees EOF on stdin, exits and releases the lease.
            try:
                ownership.HardwareLease().acquire()
            except TransportError as exc:
                if "unreconciled memory journal" in str(exc):
                    break
                assert "in use" in str(exc) and time.monotonic() < deadline
                time.sleep(0.05)
            else:
                pytest.fail("hardware access proceeded past an interrupted memory operation")
        assert ownership.reconcile() == (
            "Recovered an interrupted memory operation; its hardware result is unknown."
        )
        assert lease_is_free(xdg / "juart")
        assert not (tmp_path / "dump.mif").exists()
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(timeout=5)
        owner.stdout.close()


@darwin
async def test_disconnect_leaves_another_process_operation_in_place(state):
    # Another juart process is mid-operation: it holds the lease and its record.
    other = ownership.LeasedToolOwner(state / "memory.json")
    other.acquire()
    try:
        notice = await memory.MacOSMemory().close()
        assert notice == (
            "Another juart process holds the hardware; its memory operation record remains."
        )
        assert (state / "memory.json").exists()
    finally:
        other.finish()
    assert not (state / "memory.json").exists()
    assert await memory.MacOSMemory().close() is None
