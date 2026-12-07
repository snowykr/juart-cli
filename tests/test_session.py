"""Observable session behavior with bounded, explicitly injected transport fakes."""

import asyncio
import errno
import os
from collections import deque

import pytest

from juart import cli
from juart import logging as logging_module
from juart import memory as memory_module
from juart import session as session_module
from juart.backends import quartus
from juart.backends.base import Target, TransportError
from juart.macros import MAX_ARGUMENT_BYTES, parse_macros
from juart.session import Session


class FakeTransport:
    # The deadlines a real backend enforces itself; the session waits a margin longer.
    connect_timeout = operation_timeout = 3.0

    def __init__(self):
        self.outcomes = deque()
        self.received = deque()
        self.written = bytearray()
        self.writes = []
        self.targets = []
        self.close_calls = 0
        self.connect_error = None
        self.close_error = None
        self.write_entered = asyncio.Event()
        self.write_gate = None
        self.in_operation = 0
        self.max_operations = 0
        self.released = False

    def _enter(self):
        self.in_operation += 1
        self.max_operations = max(self.max_operations, self.in_operation)

    def _leave(self):
        self.in_operation -= 1

    async def connect(self, target):
        self._enter()
        try:
            self.targets.append(target)
            if self.connect_error:
                raise self.connect_error
            self.released = False
        finally:
            self._leave()

    async def read(self, max_bytes, timeout):
        self._enter()
        try:
            await asyncio.sleep(0)
            if self.received:
                item = self.received.popleft()
                if isinstance(item, Exception):
                    raise item
                return item[:max_bytes]
            return b""
        finally:
            self._leave()

    async def write(self, data, timeout):
        self._enter()
        try:
            self.writes.append(data)
            self.write_entered.set()
            if self.write_gate is not None:
                await self.write_gate.wait()
            result = self.outcomes.popleft() if self.outcomes else len(data)
            if isinstance(result, Exception):
                accepted = getattr(result, "accepted", 0)
                if isinstance(accepted, int) and 0 <= accepted <= len(data):
                    self.written.extend(data[:accepted])
                raise result
            if isinstance(result, int) and 0 <= result <= len(data):
                self.written.extend(data[:result])
            return result
        finally:
            self._leave()

    async def close(self):
        self._enter()
        try:
            self.close_calls += 1
            if self.close_error:
                raise self.close_error
            self.released = True
        finally:
            self._leave()

    def info(self):
        return {"driver": "test", "target": {"cable": "selected", "device": 2, "instance": 3}}


class MemoryTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.events = []
        self.released = True
        self.close_gate = None
        self.close_entered = asyncio.Event()
        self.close_reentered = asyncio.Event()
        self.rx_cleanup_gate = None
        self.rx_entered = asyncio.Event()
        self.rx_cleanup_entered = asyncio.Event()

    async def read(self, max_bytes, timeout):
        if self.rx_cleanup_gate is None:
            return await super().read(max_bytes, timeout)
        self._enter()
        self.rx_entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.rx_cleanup_entered.set()
            await self.rx_cleanup_gate.wait()
            raise
        finally:
            self._leave()

    async def connect(self, target):
        self.events.append("uart.connect")
        await super().connect(target)

    async def close(self):
        self.events.append("uart.close")
        self.close_entered.set()
        if self.events.count("uart.close") > 1:
            self.close_reentered.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        await super().close()


class FakeMemory:
    def __init__(self, transport):
        self.transport = transport
        self.busy = False
        self.started = False
        self.start_on_run = True
        self.close_notice = None
        self.requests = []
        self.discarded = []
        self.targets = []
        self.prepare_error = None
        self.run_error = None
        self.close_error = None
        self.retain_child = False
        self.run_gate = None
        self.close_gate = None
        self.run_entered = asyncio.Event()
        self.close_entered = asyncio.Event()

    def prepare(self, operation, instance, filename):
        self.transport.events.append("memory.prepare")
        if self.prepare_error:
            raise self.prepare_error
        request = (operation, instance, filename)
        self.requests.append(request)
        return request

    def discard(self, request):
        self.discarded.append(request)

    async def run(self, request, target, notify):
        self.started = self.start_on_run
        assert self.transport.released
        assert not self.transport.in_operation
        self.transport.events.append("memory.run")
        self.targets.append(target)
        self.busy = True
        self.run_entered.set()
        notify("fake memory output")
        try:
            if self.run_gate is not None:
                await self.run_gate.wait()
            if self.run_error:
                raise self.run_error
        except asyncio.CancelledError:
            self.transport.events.append("memory.cancelled")
            raise

    async def close(self):
        self.transport.events.append("memory.close")
        self.close_entered.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.close_error:
            raise self.close_error
        if not self.retain_child:
            self.busy = False
        return self.close_notice


@pytest.fixture
async def memory_env():
    transport = MemoryTransport()
    memory = FakeMemory(transport)
    messages = []
    session = Session(transport, memory=memory, notify=messages.append)
    yield session, transport, memory, messages
    memory.close_error = None
    memory.retain_child = False
    transport.close_error = None
    if memory.run_gate is not None:
        memory.run_gate.set()
    if memory.close_gate is not None:
        memory.close_gate.set()
    if transport.close_gate is not None:
        transport.close_gate.set()
    if transport.rx_cleanup_gate is not None:
        transport.rx_cleanup_gate.set()
    await session.shutdown()


def _macro_registry(*steps, parameters=()):
    return parse_macros(
        "version = 1\n[macros.example]\n"
        f"parameters = {list(parameters)!r}\nsteps = [{', '.join(steps)}]\n"
    )


async def test_macro_hex_waits_for_receipt_before_next_step(env):
    session, transport, messages, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61 62"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    transport.write_gate = asyncio.Event()
    task = asyncio.create_task(session.execute(":macro run example"))
    try:
        await asyncio.wait_for(transport.write_entered.wait(), 1)
        assert session.macro_active and session.view == "text" and not task.done()
        assert (await session.execute(":status")).ok
        assert (await session.execute(":info")).ok
        assert "macro active" in session.status()
        assert not (await session.execute(":view hex")).ok
        assert not (await session.key("a")).ok
        assert not (await session.paste("buffer")).ok
        assert not session._submit(b"external", "direct").ok
        assert not (await session.execute(":reconnect")).ok
        await session.connect()
        assert len(transport.targets) == 1
        assert not (await session.execute(":macro run example")).ok
        assert session.view == "text"
        transport.write_gate.set()
        assert (await asyncio.wait_for(task, 1)).ok
        assert transport.written == b"ab" and session.view == "hex"
        assert not session.macro_active
        assert not any("macro" in line for line in session.history)
        assert any("step 1/2 (hex)" in message for message in messages)
    finally:
        transport.write_gate.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "failure",
    [
        TransportError("zero", accepted=0),
        TransportError("partial", accepted=1),
        TransportError("uncertain", uncertain=True),
        TransportError("accepted but failed", accepted=2),
    ],
)
async def test_macro_hex_failure_receipt_stops_sequence_and_joins_release(env, failure):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61 62"]}', '{command="view", args=["hex"]}'
    )
    transport.outcomes.append(failure)
    await session.connect()
    result = await asyncio.wait_for(session.execute(":macro run example"), 1)
    assert not result.ok and session.view == "text"
    assert session.state == "DISCONNECTED" and transport.released
    assert transport.writes == [b"ab"]
    assert not session.macro_active
    assert "step 1 (hex)" in session.last_error


async def test_macro_queued_hex_cancellation_resolves_receipt(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    original_submit = session._submit

    def submit(data, kind, completion=None):
        result = original_submit(data, kind, completion)
        session._cancel_queue()
        return result

    session._submit = submit
    assert not (await asyncio.wait_for(session.execute(":macro run example"), 1)).ok
    assert transport.writes == [] and session.view == "text"
    assert not session.macro_active


async def test_macro_failed_hex_waits_unconfirmed_release_before_returning(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    transport.outcomes.append(TransportError("write failed"))
    transport.close_error = RuntimeError("close failed")
    assert not (await asyncio.wait_for(session.execute(":macro run example"), 1)).ok
    assert transport.close_calls == 1 and session.state == "ERROR"
    assert session._owns_transport and session.view == "text"
    assert not (await session.execute(":macro run example")).ok


async def test_macro_later_static_failure_prevents_first_step(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="connect", args=[]}',
        '{command="view", args=[{param="view"}]}',
        parameters=("view",),
    )
    assert not (await session.execute(":macro run example invalid")).ok
    assert not transport.targets and session.state == "DISCONNECTED"
    assert "step 2" in session.last_error


async def test_macro_lists_and_shows_only_on_explicit_request(env):
    session, _, messages, *_ = env
    assert (await session.execute(":macro list")).ok
    assert "--macro-file" in messages[-1]
    assert not (await session.execute(":macro show missing")).ok
    assert not (await session.execute(":macro run missing")).ok
    session.macros = _macro_registry('{command="log", args=["start", "secret-log"]}')
    assert (await session.execute(":macro list")).ok
    assert "example" in messages[-1] and "secret-log" not in messages[-1]
    assert (await session.execute(":macro show example")).ok
    assert "secret-log" in messages[-1]
    assert session.history == []


async def test_macro_hex_cooperative_cancellation_waits_active_delivery(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61 62"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    transport.write_gate = asyncio.Event()
    task = asyncio.create_task(session.execute(":macro run example"))
    try:
        await asyncio.wait_for(transport.write_entered.wait(), 1)
        assert (await session.key("ctrl-c")).ok
        session.cancel_macro()
        assert not task.done() and not session.closed
        transport.write_gate.set()
        assert not (await asyncio.wait_for(task, 1)).ok
        assert session.view == "text" and transport.written == b"ab"
        assert session.state == "CONNECTED" and not session.macro_active
        assert (await session.key("x")).ok
        await session.wait_idle()
        assert transport.written == b"abx"
    finally:
        transport.write_gate.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("action", ["disconnect", "shutdown"])
async def test_external_lifecycle_joins_macro_hex_without_self_join(env, action):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61 62"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    transport.write_gate = asyncio.Event()
    task = asyncio.create_task(session.execute(":macro run example"))
    lifecycle = None
    try:
        await asyncio.wait_for(transport.write_entered.wait(), 1)
        lifecycle = asyncio.create_task(getattr(session, action)())
        await asyncio.sleep(0)
        assert not lifecycle.done() and session.macro_active
        transport.write_gate.set()
        await asyncio.wait_for(lifecycle, 1)
        assert not (await task).ok
        assert session.state == "DISCONNECTED" and not session.macro_active
        assert session.view == "text" and session.closed == (action == "shutdown")
    finally:
        transport.write_gate.set()
        await asyncio.gather(task, *([lifecycle] if lifecycle else []), return_exceptions=True)


async def test_queued_external_connect_rechecks_macro_after_lifecycle_lock(env):
    session, transport, _, _, logger, _ = env
    session.macros = _macro_registry(
        '{command="log", args=["start", "macro.jsonl"]}',
        '{command="view", args=["hex"]}',
    )
    log_entered = asyncio.Event()
    log_gate = asyncio.Event()
    original_start = logger.start

    async def start(path):
        log_entered.set()
        await log_gate.wait()
        await original_start(path)

    logger.start = start
    await session._lifecycle_lock.acquire()
    connect = asyncio.create_task(session.connect())
    macro = None
    lock_held = True
    try:
        await asyncio.sleep(0)
        assert not connect.done() and session.state == "DISCONNECTED"
        macro = asyncio.create_task(session.execute(":macro run example"))
        await asyncio.wait_for(log_entered.wait(), 1)
        assert session.macro_active and not macro.done()
        session._lifecycle_lock.release()
        lock_held = False
        await asyncio.wait_for(connect, 1)
        assert not transport.targets and not session._owns_transport
        assert session.state == "DISCONNECTED" and session.macro_active
        assert session.last_error == "Macro is active; UART connect is locked."
        log_gate.set()
        assert (await asyncio.wait_for(macro, 1)).ok
        assert session.view == "hex" and not transport.targets
    finally:
        if lock_held:
            session._lifecycle_lock.release()
        log_gate.set()
        await asyncio.gather(connect, *([macro] if macro else []), return_exceptions=True)


async def test_pending_external_disconnect_blocks_macro_before_state_transition(env):
    session = env[0]
    session.macros = _macro_registry('{command="view", args=["hex"]}')
    await session.connect()
    await session._lifecycle_lock.acquire()
    task = asyncio.create_task(session.disconnect())
    try:
        await asyncio.sleep(0)
        assert session.state == "CONNECTED" and session._disconnect_requests == 1
        assert not (await session.execute(":macro run example")).ok
        assert not session.macro_active and session.view == "text"
    finally:
        session._lifecycle_lock.release()
        await asyncio.wait_for(task, 1)
    assert session._disconnect_requests == 0


async def test_cancelled_external_disconnect_still_joins_macro_and_releases(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="hex", args=["61"]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    transport.write_gate = asyncio.Event()
    task = asyncio.create_task(session.execute(":macro run example"))
    disconnect = None
    try:
        await asyncio.wait_for(transport.write_entered.wait(), 1)
        disconnect = asyncio.create_task(session.disconnect())
        await asyncio.sleep(0)
        disconnect.cancel()
        transport.write_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(disconnect, 1)
        assert not (await task).ok
        assert transport.released and session.state == "DISCONNECTED"
        assert session.view == "text" and not session.macro_active
    finally:
        transport.write_gate.set()
        await asyncio.gather(task, *([disconnect] if disconnect else []), return_exceptions=True)


async def test_macro_internal_lifecycle_commands_do_not_cancel_or_join_runner(env):
    session, transport, *_ = env
    session.macros = _macro_registry(
        '{command="connect", args=[]}',
        '{command="disconnect", args=[]}',
        '{command="connect", args=[]}',
        '{command="reconnect", args=[]}',
        '{command="view", args=["hex"]}',
    )
    assert (await asyncio.wait_for(session.execute(":macro run example"), 1)).ok
    assert len(transport.targets) == 3 and session.view == "hex"
    assert session.state == "CONNECTED" and not session.macro_active


async def test_macro_observes_rx_failure_even_after_automatic_disconnect(env):
    session, transport, messages, *_ = env
    session.macros = _macro_registry(
        '{command="status", args=[]}', '{command="view", args=["hex"]}'
    )
    await session.connect()
    original_dispatch = session._dispatch

    async def dispatch(invocation):
        result = await original_dispatch(invocation)
        if invocation.name == "status":
            session._transport_failure(TransportError("RX failed"), session._generation)
            await session.wait_idle()
            assert session.state == "DISCONNECTED"
        return result

    session._dispatch = dispatch
    assert not (await session.execute(":macro run example")).ok
    assert session.view == "text" and transport.released
    assert any("RX failed" in message for message in messages)


@pytest.mark.parametrize("connected", [False, True])
async def test_macro_memory_steps_have_separate_complete_transactions(memory_env, connected):
    session, transport, memory, messages = memory_env
    session.macros = _macro_registry(
        '{command="mset", args=[{param="memory"}, {param="input"}]}',
        '{command="mget", args=[{param="memory"}, "output.hex"]}',
        '{command="view", args=["hex"]}',
        parameters=("memory", "input"),
    )
    session.buffer = "pending"
    session.cursor = 3
    session.mode = "buffer"
    if connected:
        await session.connect()
    target = session.target
    transport.events.clear()
    original_prepare = memory.prepare
    original_discard = memory.discard

    def prepare(operation, instance, filename):
        assert len(memory.discarded) == len(memory.requests)
        return original_prepare(operation, instance, filename)

    def discard(request):
        transport.events.append("memory.discard")
        original_discard(request)

    memory.prepare = prepare
    memory.discard = discard
    result = await session.execute(r""":macro run example "RAM 0" 'C:\images\$(touch nope).hex' """)
    assert result.ok and session.view == "hex"
    assert memory.requests == [
        ("memeset", "RAM 0", r"C:\images\$(touch nope).hex"),
        ("memget", "RAM 0", "output.hex"),
    ]
    assert memory.discarded == memory.requests
    cycle = (
        ["memory.prepare"]
        + (["uart.close"] if connected else [])
        + ["memory.run", "memory.close"]
        + (["uart.connect"] if connected else [])
        + ["memory.discard"]
    )
    assert transport.events == cycle * 2
    assert memory.targets == [target, target] and session.target == target
    assert session.buffer == "pending" and session.cursor == 3 and session.mode == "buffer"
    assert session.state == ("CONNECTED" if connected else "DISCONNECTED")
    progress = [message for message in messages if message.startswith("Macro example:")]
    assert not any("touch nope" in message or "RAM 0" in message for message in progress)


@pytest.mark.parametrize("entry", ["typing", "paste", "paste-from-transmit"])
@pytest.mark.parametrize("mode", ["direct", "buffer"])
@pytest.mark.parametrize("filename", [r"C:\画像\入力 é.hex", r"C:\이미지\입력 é.hex"])
async def test_unicode_macro_arguments_reach_typed_memory_handler(
    memory_env, entry, mode, filename
):
    session, transport, memory, _ = memory_env
    session.macros = _macro_registry(
        '{command="mset", args=[{param="memory"}, {param="file"}]}',
        parameters=("memory", "file"),
    )
    await session.execute(mode)
    if mode == "buffer":
        await session.paste("pending")
        await session.key("left")
    history = list(session.history)
    line = f"macro run example 'RAM 0' '{filename}'"
    if entry == "paste-from-transmit":
        assert (await session.paste(":" + line)).ok
    else:
        await session.key(":")
        if entry == "typing":
            for character in line:
                assert (await session.key(character)).ok
        else:
            assert (await session.paste(line)).ok
    assert (session.command, session.command_cursor) == (line, len(line))
    assert (await session.key("enter")).ok
    assert memory.requests == [("memeset", "RAM 0", filename)]
    assert memory.discarded == memory.requests
    assert session.history == history
    assert (session.command, session.command_cursor, session.context) == ("", 0, "TRANSMIT")
    assert (session.buffer, session.cursor) == (("pending", 6) if mode == "buffer" else ("", 0))
    assert not transport.writes


@pytest.mark.parametrize("extra", ["", "a"])
async def test_unicode_command_entry_keeps_macro_utf8_argument_bound(memory_env, extra):
    session, transport, memory, _ = memory_env
    session.macros = _macro_registry(
        '{command="mget", args=["ram", {param="file"}]}', parameters=("file",)
    )
    filename = "é" * (MAX_ARGUMENT_BYTES // 2) + extra
    line = "macro run example " + filename
    assert (await session.paste(":" + line)).ok
    assert session.command == line and session.command_cursor == len(line)
    result = await session.key("enter")
    if extra:
        assert not result.ok
        assert session.last_error == "Macro argument exceeds 16 KiB."
        assert not memory.requests and not transport.events
    else:
        assert result.ok
        assert memory.requests == [("memget", "ram", filename)]
    assert not session.history and not transport.writes


async def test_macro_memory_preparation_is_just_in_time(memory_env, tmp_path):
    session, _, memory, _ = memory_env
    generated = tmp_path / "generated.hex"
    session.macros = _macro_registry(
        '{command="memget", args=["ram", {param="file"}]}',
        '{command="mset", args=["ram", {param="file"}]}',
        parameters=("file",),
    )
    original_prepare = memory.prepare
    original_run = memory.run

    def prepare(operation, instance, filename):
        if operation == "memeset":
            assert generated.read_text() == "produced by the first step"
            assert len(memory.discarded) == 1
        return original_prepare(operation, instance, filename)

    async def run(request, target, notify):
        await original_run(request, target, notify)
        if request[0] == "memget":
            generated.write_text("produced by the first step")

    memory.prepare = prepare
    memory.run = run
    assert not generated.exists()
    assert (await session.execute(f':macro run example "{generated}"')).ok
    assert len(memory.discarded) == 2


@pytest.mark.parametrize("stage", ["prepare", "run", "close", "discard", "restore"])
async def test_macro_memory_failure_prevents_following_step(memory_env, stage):
    session, transport, memory, _ = memory_env
    session.macros = _macro_registry(
        '{command="mset", args=["ram", "input.hex"]}',
        '{command="view", args=["hex"]}',
    )
    await session.connect()
    if stage == "restore":
        transport.connect_error = RuntimeError("restore failed")
    elif stage == "discard":

        def discard(request):
            raise OSError("discard failed")

        memory.discard = discard
    else:
        setattr(memory, f"{stage}_error", RuntimeError(f"{stage} failed"))
    assert not (await asyncio.wait_for(session.execute(":macro run example"), 1)).ok
    assert session.view == "text" and not session.macro_active
    if stage == "prepare":
        assert transport.close_calls == 0 and session.state == "CONNECTED"
    transport.connect_error = None


@pytest.mark.parametrize("action", ["cancel", "disconnect", "shutdown", "caller-cancel"])
async def test_macro_memory_cancellation_joins_protected_cleanup(memory_env, action):
    session, transport, memory, _ = memory_env
    session.macros = _macro_registry(
        '{command="mset", args=["ram", "input.hex"]}',
        '{command="view", args=["hex"]}',
    )
    await session.connect()
    memory.run_gate = asyncio.Event()
    memory.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute(":macro run example"))
    lifecycle = None
    try:
        await asyncio.wait_for(memory.run_entered.wait(), 1)
        if action == "cancel":
            session.cancel_macro()
            session.cancel_macro()
        elif action == "caller-cancel":
            task.cancel()
        else:
            lifecycle = asyncio.create_task(getattr(session, action)())
        await asyncio.wait_for(memory.close_entered.wait(), 1)
        assert session.macro_active and session.memory_active and not task.done()
        assert not (await session.key("x")).ok
        session.cancel_macro()
        memory.close_gate.set()
        if lifecycle is not None:
            await asyncio.wait_for(lifecycle, 1)
        if action == "caller-cancel":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        else:
            assert not (await asyncio.wait_for(task, 1)).ok
        assert memory.discarded == memory.requests
        assert not memory.busy and session.view == "text" and not session.macro_active
        restored = action in {"cancel", "caller-cancel"}
        assert session.state == ("CONNECTED" if restored else "DISCONNECTED")
        assert len(transport.targets) == (2 if restored else 1)
    finally:
        memory.run_gate.set()
        memory.close_gate.set()
        await asyncio.gather(task, *([lifecycle] if lifecycle else []), return_exceptions=True)


async def test_macro_refuses_busy_or_unconfirmed_start_and_preserves_pending(memory_env):
    session, transport, memory, _ = memory_env
    session.macros = _macro_registry('{command="view", args=["hex"]}')
    session.buffer = "pending"
    session.cursor = 2
    for state, owns, memory_busy, context in [
        ("CONNECTING", True, False, "TRANSMIT"),
        ("DISCONNECTED", True, False, "TRANSMIT"),
        ("DISCONNECTED", False, True, "TRANSMIT"),
        ("DISCONNECTED", False, False, "SHELL"),
    ]:
        session.state, session._owns_transport = state, owns
        memory.busy, session.context = memory_busy, context
        assert not (await session.execute(":macro run example")).ok
    session.state = "DISCONNECTED"
    session._owns_transport = memory.busy = False
    session.context = "TRANSMIT"
    assert (await session.execute(":macro run example")).ok
    assert session.buffer == "pending" and session.cursor == 2
    assert not transport.targets


class MemoryLogger:
    def __init__(self):
        self.records = []
        self.active = False
        self.paths = []

    def emit(self, event, **fields):
        if self.active:
            self.records.append({"event": event, **fields})

    async def start(self, path):
        if self.active:
            raise ValueError("Already active")
        self.active = True
        self.paths.append(path)

    async def stop(self):
        self.active = False
        return {"last_written": len(self.records), "unwritten": 0, "error": None}


@pytest.fixture
async def env():
    transport = FakeTransport()
    messages = []
    received = []
    logger = MemoryLogger()
    changes = []
    session = Session(
        transport,
        notify=messages.append,
        on_rx=received.append,
        on_change=lambda: changes.append(True),
        logger=logger,
        write_timeout=0.08,
    )
    yield session, transport, messages, received, logger, changes
    transport.close_error = None
    if transport.write_gate is not None:
        transport.write_gate.set()
    if session.closed:
        await session.disconnect()
    else:
        await session.shutdown()


@pytest.mark.parametrize("concurrent", [False, True])
async def test_receive_can_progress_during_write_only_when_enabled(concurrent):
    transport = FakeTransport()
    transport.write_gate = asyncio.Event()
    received = asyncio.Event()
    session = Session(transport, concurrent_io=concurrent, on_rx=lambda data: received.set())
    try:
        await session.connect()
        assert session._submit(b"pending", "direct").ok
        await asyncio.wait_for(transport.write_entered.wait(), 1)
        transport.received.append(b"response")
        if concurrent:
            await asyncio.wait_for(received.wait(), 1)
            assert not session._send_task.done()
        else:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(received.wait(), 0.05)
        transport.write_gate.set()
        await asyncio.wait_for(session._send_task, 1)
        await asyncio.wait_for(received.wait(), 1)
        assert transport.written == b"pending"
    finally:
        transport.write_gate.set()
        await session.shutdown()


@pytest.mark.parametrize("concurrent", [False, True])
async def test_receive_discards_data_after_generation_changes(concurrent):
    entered = asyncio.Event()
    release = asyncio.Event()
    transport = FakeTransport()

    async def delayed_read(max_bytes, timeout):
        entered.set()
        await release.wait()
        return b"stale"

    transport.read = delayed_read
    received = []
    session = Session(transport, concurrent_io=concurrent, on_rx=received.append)
    try:
        await session.connect()
        await asyncio.wait_for(entered.wait(), 1)
        rx = session._rx_task
        session._generation += 1
        release.set()
        await asyncio.wait_for(rx, 1)
        assert received == []
    finally:
        release.set()
        await session.shutdown()


@pytest.mark.parametrize("command", ["memeset ram missing.hex", "mget ram output.hex"])
async def test_native_macos_memory_preflight_failure_keeps_uart(monkeypatch, command):
    monkeypatch.setattr(memory_module.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(memory_module, "_embedded_tcl_available", lambda: False)
    transport = MemoryTransport()
    runner = memory_module.MacOSMemory()
    session = Session(transport, memory=runner, concurrent_io=True)

    def forbidden(*args, **kwargs):
        pytest.fail("failed macOS memory preflight touched files or ownership")

    monkeypatch.setattr(memory_module, "reconcile", forbidden)
    monkeypatch.setattr(runner, "_snapshot_input", forbidden)
    try:
        await session.connect()
        generation = session._generation
        assert not (await session.execute(command)).ok
        assert "tkinter" in session.last_error
        assert session.state == "CONNECTED" and session._generation == generation
        assert transport.close_calls == 0 and transport.events == ["uart.connect"]
        assert not runner.busy and runner._prepared is None
    finally:
        monkeypatch.undo()
        await session.shutdown()


@pytest.mark.parametrize(
    "command",
    [
        "memeset ram missing.hex",
        "mset ram missing.hex",
        "memget ram output.hex",
        "mget ram output.hex",
    ],
)
async def test_darwin_memory_preflight_preserves_connected_uart(monkeypatch, command):
    monkeypatch.setattr(memory_module.platform, "system", lambda: "Darwin")
    transport = MemoryTransport()
    runner = memory_module.QuartusMemory()
    session = Session(transport, memory=runner, concurrent_io=True)

    def forbidden(*args, **kwargs):
        pytest.fail("Darwin memory preflight touched files or ownership")

    monkeypatch.setattr(memory_module, "_installation", forbidden)
    monkeypatch.setattr(memory_module, "reconcile", forbidden)
    monkeypatch.setattr(runner, "_snapshot_input", forbidden)
    try:
        await session.connect()
        generation = session._generation
        target = session.target
        assert not (await session.execute(command)).ok
        assert "unsupported on macOS" in session.last_error
        assert session.state == "CONNECTED"
        assert session._generation == generation and session.target == target
        assert transport.close_calls == 0 and transport.events == ["uart.connect"]
        assert not runner.busy and runner._prepared is None
        assert session._submit(b"same connection", "direct").ok
        await asyncio.wait_for(session._send_task, 1)
        assert transport.written == b"same connection"
    finally:
        monkeypatch.undo()
        await session.shutdown()


async def connected_buffer(env, text="abc"):
    session, transport, *_ = env
    await session.connect()
    await session.execute(":buffer")
    await session.paste(text)
    return session, transport


@pytest.mark.parametrize("command", ["help", "h"])
async def test_help_separates_commands_usage_and_shell_guidance(env, command):
    session, transport, messages, *_ = env
    session.shell = "powershell.exe"
    assert (await session.execute(command)).ok
    sections = messages[-1].split("\n\n")
    assert len(sections) == 3
    assert sections[0].splitlines()[0] == "Commands"
    lines = sections[0].splitlines()[1:]
    for name in (":direct", ":buffer", ":c /", ":d /", ":hex", ":log start", ":log stop"):
        assert sum(line.strip().startswith(name) for line in lines) == 1
    assert sections[1].startswith("Input and editing\n")
    assert "empty Enter sends nothing" in sections[1]
    assert "Direct: Enter sends CR (0D)" in sections[1]
    assert sections[2].startswith("Status and shell\n")
    assert "Shell requires :d first" in sections[2]
    assert "Selected shell: powershell.exe." in sections[2]
    assert not transport.writes


async def test_direct_controls_no_echo_disconnected_discard_and_serialization(env):
    session, transport, messages, received, _, changes = env
    assert not (await session.key("a")).ok
    assert not transport.written
    assert any("Not connected" in message for message in messages)
    await session.connect()
    for key in ["a", "enter", "tab", "backspace", "ctrl-d", "left", "escape", "f1"]:
        await session.key(key)
    assert not (await session.key("é")).ok
    await session.wait_idle()
    assert transport.written == b"a\r\t\b\x04"
    assert session.buffer == ""
    assert received == []
    assert transport.max_operations == 1
    assert changes


async def test_disconnected_editor_colon_escape_command_cancel_and_cursor(env):
    session = env[0]
    await session.execute(":buffer")
    await session.paste("abcd")
    await session.key("left")
    await session.key("left")
    await session.key(":")
    await session.paste("status")
    await session.key("escape")
    assert (session.buffer, session.cursor, session.context) == ("abcd", 2, "TRANSMIT")
    await session.paste("::")
    assert (session.buffer, session.cursor) == ("ab:cd", 3)
    await session.key("backspace")
    await session.key("delete")
    await session.key("home")
    await session.key("tab")
    assert session.buffer == "\tabd"
    await session.key("ctrl-d")
    assert session.buffer == "\tabd"
    assert not (await session.key("enter")).ok
    assert session.buffer == "\tabd"
    assert not (await session.execute(":direct")).ok
    await session.execute(":buffer")
    assert session.buffer == "\tabd"
    await session.key("escape")
    assert (session.buffer, session.cursor) == ("", 0)


@pytest.mark.parametrize("size", [1, 63, 64, 65, 4095, 4096])
async def test_buffer_boundaries_preserve_exact_bytes(env, size):
    session, transport = await connected_buffer(env, "x" * size)
    if size >= 63:
        transport.outcomes.extend([1, 0, 2, 3])
    assert (await session.key("enter")).ok
    assert session.sending
    await session.wait_idle()
    assert transport.written == b"x" * size
    assert (session.buffer, session.cursor) == ("", 0)
    assert transport.max_operations == 1


@pytest.mark.parametrize("connected", [False, True])
async def test_empty_buffer_enter_is_noop_without_transport_or_log_records(env, connected):
    session, transport, _, _, logger, _ = env
    if connected:
        await session.connect()
    await session.execute("buffer")
    await session.execute("log start ignored.jsonl")
    records = list(logger.records)
    for _ in range(2):
        assert (await session.key("enter")).ok
    assert not session.sending and session.send_requested == 0
    assert transport.writes == []
    assert logger.records == records
    assert session.last_error == ""


async def test_buffer_preserves_tab_and_literal_colon_and_explicit_cr(env):
    session, transport = await connected_buffer(env, "a\t::z")
    await session.key("enter")
    await session.wait_idle()
    assert transport.written == b"a\t:z"
    assert (await session.execute("hex 0d")).ok
    await session.wait_idle()
    assert transport.written == b"a\t:z\r"


@pytest.mark.parametrize("paste", ["x" * 4097, "abc\n", "abc\r", "abcé", "abc\x00", "abc\x1b"])
async def test_paste_rejected_atomically(env, paste):
    session = env[0]
    await session.execute(":buffer")
    await session.paste("old")
    await session.key("left")
    assert not (await session.paste(paste)).ok
    assert (session.buffer, session.cursor, session.context) == ("old", 2, "TRANSMIT")


@pytest.mark.parametrize(
    "character",
    [
        *(chr(value) for value in range(32) if value != 9),
        *(chr(value) for value in range(0x7F, 0xA0)),
        "\u061c",
        "\u200b",
        "\u200e",
        "\u202a",
        "\u202e",
        "\u2066",
        "\u2069",
        "\ud800",
        "\udfff",
        "\u2028",
        "\u2029",
        "\u00a0",
        "\u3000",
    ],
)
async def test_command_rejects_nonprintable_typing_and_paste_without_editing(env, character):
    session, transport, *_ = env
    await session.execute("buffer")
    await session.paste("pending")
    await session.key("left")
    await session.key(":")
    await session.paste("macro run example 日本한국")
    await session.key("left")
    before = (session.command, session.command_cursor, list(session.history))
    assert not (await session.key(character)).ok
    assert session.last_error == "Only printable characters are accepted in commands."
    assert (session.command, session.command_cursor, session.history) == before
    assert not (await session.paste("許可\t" + character)).ok
    assert session.last_error == (
        "Paste rejected: use single-line printable characters/Tab in commands without CR/LF."
    )
    assert (session.command, session.command_cursor, session.history) == before
    assert (session.buffer, session.cursor, session.context) == ("pending", 6, "COMMAND")
    assert not transport.writes and not session._queue and session._queued_bytes == 0


@pytest.mark.parametrize("mode", ["direct", "buffer"])
@pytest.mark.parametrize(
    "paste",
    [
        "safe:macro run example 日本\n",
        "safe:macro run example 한국\x1b",
        "safe:macro run example 日本\u202e",
        "safe::日本",
        "safe::한국",
        "safe::é",
    ],
)
async def test_unicode_paste_invalid_tail_is_atomic_across_colon_transitions(env, mode, paste):
    session, transport, *_ = env
    await session.connect()
    await session.execute(mode)
    if mode == "buffer":
        await session.paste("pending")
        await session.key("left")
    before = (session.buffer, session.cursor, session.command, session.command_cursor)
    history = list(session.history)
    assert not (await session.paste(paste)).ok
    assert (session.buffer, session.cursor, session.command, session.command_cursor) == before
    assert session.context == "TRANSMIT" and session.history == history
    assert not session._queue and session._queued_bytes == 0
    await session.wait_idle()
    assert not transport.writes


@pytest.mark.parametrize("mode", ["direct", "buffer"])
@pytest.mark.parametrize("entry", ["typing", "paste"])
@pytest.mark.parametrize("text", ["日本", "한국", "é", "é"])
async def test_uart_unicode_rejection_remains_ascii_only_after_command_escape(
    env, mode, entry, text
):
    session, transport, *_ = env
    await session.connect()
    await session.execute(mode)
    await session.key(":")
    if entry == "typing":
        assert (await session.key(":")).ok
        for character in text:
            if character.isascii():
                assert (await session.key(character)).ok
            else:
                assert not (await session.key(character)).ok
                assert "ASCII" in session.last_error
        expected = (":" + "".join(character for character in text if character.isascii())).encode()
        assert session.context == "TRANSMIT"
    else:
        assert not (await session.paste(":" + text)).ok
        assert session.last_error == (
            "Paste rejected: use single-line printable ASCII/Tab without CR/LF."
        )
        assert (session.command, session.command_cursor, session.context) == ("", 0, "COMMAND")
        expected = b""
    await session.wait_idle()
    assert transport.written == (expected if mode == "direct" else b"")
    assert session.buffer == (expected.decode() if mode == "buffer" else "")


async def test_command_unicode_editing_history_cancel_and_pasted_tabs_preserve_codepoints(env):
    session, transport, *_ = env
    await session.execute("buffer")
    await session.paste("pending")
    await session.key("left")
    await session.execute("status")
    await session.key(":")
    text = "日本\t한국 é"
    assert not (await session.key("\t")).ok
    assert (await session.paste(text)).ok
    assert (session.command, session.command_cursor) == (text, len(text))
    await session.key("left")
    await session.key("up")
    assert session.command == "status"
    await session.key("down")
    assert (session.command, session.command_cursor) == (text, len(text) - 1)
    await session.key("backspace")
    assert session.command == "日本\t한국 ́"
    assert (await session.key("e")).ok
    assert session.command == text
    await session.key("home")
    await session.key("right")
    await session.key("delete")
    assert session.command == "日\t한국 é" and session.command_cursor == 1
    await session.key("end")
    assert session.command_cursor == len(session.command)
    await session.key("escape")
    assert (session.command, session.command_cursor, session.context) == ("", 0, "TRANSMIT")
    assert (session.buffer, session.cursor) == ("pending", 6)
    assert session.history == ["buffer", "status"] and not transport.writes


@pytest.mark.parametrize(
    "text,cursor,expected,expected_cursor",
    [
        ("status", 3, "status ", 7),
        ("status extra", 3, "status extra", 7),
        ("view hex", 7, "view hex", 8),
        ("view text", 2, "view text", 5),
        ("log stop", 6, "log stop", 6),
        ("view hex", 5, "view hex", 5),
        ("unknown abc", 3, "unknown abc", 3),
    ],
)
async def test_command_completion_replaces_current_token_preserving_suffix(
    env, text, cursor, expected, expected_cursor
):
    session, transport, *_ = env
    await session.execute("buffer")
    await session.paste("retained")
    await session.key(":")
    await session.paste(text)
    for _ in range(len(text) - cursor):
        await session.key("left")
    await session.key("tab")
    assert (session.command, session.command_cursor) == (expected, expected_cursor)
    assert session.buffer == "retained" and session.cursor == 8
    assert not transport.writes


async def test_capacity_accounts_for_colon_rules_before_any_change(env):
    session = env[0]
    await session.execute(":buffer")
    await session.paste("x" * 4095)
    assert not (await session.paste("::xx")).ok
    assert len(session.buffer) == 4095
    assert session.context == "TRANSMIT"
    assert (await session.paste("::")).ok
    assert len(session.buffer) == 4096
    assert not (await session.key("z")).ok
    assert session.cursor == 4096


async def test_direct_paste_rejects_entire_event_and_colon_opens_command(env):
    session, transport, *_ = env
    await session.connect()
    assert not (await session.paste("safe\nunsafe")).ok
    await session.wait_idle()
    assert not transport.written
    await session.paste("ab::cd:status")
    await session.wait_idle()
    assert transport.written == b"ab:cd"
    assert session.command == "status"
    await session.key("enter")
    assert session.context == "TRANSMIT"


async def test_busy_locks_payload_but_status_and_command_cancel_work(env):
    session, transport = await connected_buffer(env)
    transport.write_gate = asyncio.Event()
    await session.key("enter")
    await asyncio.wait_for(transport.write_entered.wait(), 0.5)
    for key in ["x", "left", "escape", "enter", "delete"]:
        assert not (await session.key(key)).ok
    assert not (await session.execute(":direct")).ok
    assert not (await session.execute(":buffer")).ok
    assert not (await session.execute(":hex 61")).ok
    assert not (await session.execute(":!")).ok
    await session.key(":")
    await session.paste("status")
    await session.key("enter")
    assert session.buffer == "abc"
    assert (await session.execute(":status")).ok
    transport.write_gate.set()
    await session.wait_idle()
    assert transport.written == b"abc"


async def test_hex_in_direct_locks_further_transmission_until_settled(env):
    session, transport, *_ = env
    await session.connect()
    transport.write_gate = asyncio.Event()
    assert (await session.execute(":hex 00 FF 0d")).ok
    await asyncio.wait_for(transport.write_entered.wait(), 0.5)
    assert not (await session.key("a")).ok
    assert not (await session.paste("abc")).ok
    transport.write_gate.set()
    await session.wait_idle()
    assert transport.written == b"\x00\xff\r"
    assert session.mode == "direct"


async def test_confirmed_zero_failure_retains_editor_and_requires_explicit_retry(env):
    session, transport = await connected_buffer(env)
    transport.outcomes.append(TransportError("No bytes accepted"))
    await session.key("enter")
    await session.wait_idle()
    assert session.state == "DISCONNECTED"
    assert session.buffer == "abc"
    await session.connect()
    await session.wait_idle()
    assert not transport.written
    await session.key("enter")
    await session.wait_idle()
    assert transport.written == b"abc"
    assert session.buffer == ""


async def test_partial_write_counts_resubmit_only_the_unaccepted_suffix(env):
    session, transport = await connected_buffer(env, "abcd")
    logger = env[4]
    await session.execute(":log start ignored.jsonl")
    transport.outcomes.extend([1, 0, 2, 1])

    await session.key("enter")
    await session.wait_idle()

    assert transport.writes == [b"abcd", b"bcd", b"bcd", b"d"]
    assert transport.written == b"abcd"
    assert session.send_accepted == 4 and session.state == "CONNECTED"
    assert session.buffer == ""
    assert [record["data"] for record in logger.records if record["event"] == "tx"] == [
        b"a".hex(),
        b"bc".hex(),
        b"d".hex(),
    ]


async def test_slow_steady_partial_progress_renews_session_write_deadline(env, monkeypatch):
    session, transport = await connected_buffer(env, "abcd")
    session.write_timeout = 0.3
    transport.outcomes.extend([1] * 4)
    write = transport.write
    budgets = []

    async def slow_write(data, timeout):
        budgets.append(timeout)
        await asyncio.sleep(0.12)
        return await write(data, timeout)

    monkeypatch.setattr(transport, "write", slow_write)
    started = asyncio.get_running_loop().time()
    await session.key("enter")
    await asyncio.wait_for(session.wait_idle(), 2)

    assert asyncio.get_running_loop().time() - started > session.write_timeout
    assert len(budgets) == 4
    assert transport.writes == [b"abcd", b"bcd", b"cd", b"d"]
    assert transport.written == b"abcd"
    assert session.send_accepted == 4 and session.state == "CONNECTED"
    assert session.buffer == ""


@pytest.mark.parametrize("uncertain", [False, True])
async def test_partial_delivery_clears_buffer_and_exposes_copyable_snapshot(env, uncertain):
    session, transport = await connected_buffer(env)
    messages = env[2]
    transport.outcomes.extend([2, TransportError("Failed", uncertain=uncertain)])
    await session.key("enter")
    await session.wait_idle()
    assert transport.writes == [b"abc", b"c"]
    assert transport.written == b"ab"
    assert session.buffer == ""
    assert any("accepted 2/3" in message and "'abc'" in message for message in messages)
    assert any(f"uncertain={uncertain}" in message for message in messages)
    await session.connect()
    await session.wait_idle()
    assert transport.written == b"ab"


async def test_uncertain_zero_clears_buffer_without_automatic_replay(env):
    session, transport = await connected_buffer(env)
    transport.outcomes.append(TransportError("Unknown delivery", uncertain=True))
    await session.key("enter")
    await session.wait_idle()
    assert session.buffer == ""
    assert any("accepted 0/3, uncertain=True" in message for message in env[2])


async def test_post_accept_flush_failure_logs_prefix_before_uncertain_result(env):
    session, transport = await connected_buffer(env)
    logger = env[4]
    await session.execute(":log start ignored.jsonl")
    transport.outcomes.append(TransportError("Flush failed", accepted=2, uncertain=True))
    await session.key("enter")
    await session.wait_idle()
    assert session.buffer == ""
    assert transport.written == b"ab"
    assert session.send_accepted == 2
    records = [record for record in logger.records if record["event"] in {"tx", "send_result"}]
    assert [record["event"] for record in records] == ["tx", "send_result"]
    assert records[0]["data"] == "6162"
    assert records[1]["accepted"] == 2
    assert records[1]["requested"] == 3
    assert records[1]["uncertain"] is True


@pytest.mark.parametrize("count", [-1, 999, True, "2"])
async def test_invalid_failure_count_is_uncertain_and_never_retried(env, count):
    session, transport = await connected_buffer(env)
    transport.outcomes.append(TransportError("Bad count", accepted=count))
    await session.key("enter")
    await session.wait_idle()
    assert session.buffer == ""
    assert any("uncertain=True" in message for message in env[2])


async def test_stalled_zero_writes_have_deadline_and_retain_buffer(env):
    session, transport = await connected_buffer(env)
    transport.outcomes.extend([0] * 100)
    await session.key("enter")
    await asyncio.wait_for(session.wait_idle(), 0.8)
    assert session.buffer == "abc"
    assert not transport.written
    assert session.state == "DISCONNECTED"


async def test_write_timeout_is_uncertain_bounded_and_releases_transport(env):
    session, transport = await connected_buffer(env)
    transport.write_gate = asyncio.Event()
    await session.key("enter")
    await asyncio.wait_for(session.wait_idle(), 0.8)
    assert session.buffer == ""
    assert session.state == "DISCONNECTED"
    assert transport.released
    assert any("uncertain=True" in message for message in env[2])


@pytest.mark.parametrize("command", [":disconnect", ":quit"])
async def test_lifecycle_during_inflight_send_settles_before_close(env, command):
    session, transport = await connected_buffer(env, "x" * 300)
    transport.write_gate = asyncio.Event()
    await session.key("enter")
    await asyncio.wait_for(transport.write_entered.wait(), 0.5)
    action = asyncio.create_task(session.execute(command))
    await asyncio.sleep(0)
    assert not transport.released
    transport.write_gate.set()
    result = await asyncio.wait_for(action, 0.8)
    assert result.ok
    assert len(transport.written) == 256
    assert session.buffer == ""
    assert session.state == "DISCONNECTED"
    assert transport.max_operations == 1
    assert transport.released
    assert session.closed == (command == ":quit")


async def test_direct_failure_discards_queued_bytes_and_does_not_replay(env):
    session, transport, *_ = env
    await session.connect()
    transport.outcomes.append(TransportError("Disconnected"))
    await session.paste("abcdef")
    await session.wait_idle()
    assert not transport.written
    await session.connect()
    await session.key("z")
    await session.wait_idle()
    assert transport.written == b"z"


async def test_rx_survives_empty_reads_and_preserves_command_editor(env):
    session, transport, _, received, logger, _ = env
    await session.connect()
    await session.execute(":log start ignored.jsonl")
    await session.execute(":buffer")
    await session.paste("draft")
    await session.key("left")
    await session.key(":")
    await session.paste("view ")
    transport.received.extend([b"", b"\x00\x1b\xff\r\n"])
    for _ in range(100):
        if received:
            break
        await asyncio.sleep(0.005)
    assert received == [b"\x00\x1b\xff\r\n"]
    assert (session.buffer, session.cursor, session.command) == ("draft", 4, "view ")
    rx = [record for record in logger.records if record["event"] == "rx"]
    assert rx[0]["data"] == "001bff0d0a"


async def test_unplug_read_error_cleans_up_without_reconnecting(env):
    session, transport, *_ = env
    await session.connect()
    transport.received.append(TransportError("Unplugged", code="unplugged"))
    for _ in range(100):
        if session.state != "CONNECTED":
            break
        await asyncio.sleep(0.005)
    await session.wait_idle()
    assert session.state == "DISCONNECTED"
    assert transport.released
    assert len(transport.targets) == 1


async def test_connect_failure_repeated_lifecycle_and_pinned_target(env):
    session, transport, *_ = env
    transport.connect_error = TransportError("Cable unavailable")
    await session.connect()
    assert session.state == "DISCONNECTED"
    assert transport.released
    transport.connect_error = None
    await session.connect()
    await session.connect()
    assert len(transport.targets) == 2
    await session.disconnect()
    count = transport.close_calls
    await session.disconnect()
    assert transport.close_calls == count
    await session.connect()
    assert transport.targets[-1] == Target("selected", 2, 3)


async def test_release_failure_blocks_shell_and_reacquire_until_confirmed(env):
    session, transport, *_ = env
    await session.connect()
    transport.close_error = TransportError("Close failed")
    assert not (await session.execute(":reconnect")).ok
    assert session.state == "ERROR"
    assert len(transport.targets) == 1
    assert not (await session.execute(":!")).ok
    await session.connect()
    assert len(transport.targets) == 1
    transport.close_error = None
    assert (await session.execute(":reconnect")).ok
    assert session.state == "CONNECTED"


async def test_shell_preserves_mode_cursor_and_view_and_never_enters_history(env):
    session = env[0]
    await session.execute(":buffer")
    await session.paste("draft")
    await session.key("left")
    await session.execute(":view hex")
    result = await session.execute(r':! "C:\Program Files\tool.exe" "x y"')
    assert result.shell_requested
    assert result.shell_command == r'"C:\Program Files\tool.exe" "x y"'
    assert (session.buffer, session.cursor, session.mode, session.view) == (
        "draft",
        4,
        "buffer",
        "hex",
    )
    session.context = "SHELL"
    await session.key("ctrl-c")
    await session.key("a")
    assert not session.closed
    session.context = "TRANSMIT"
    assert all("!" not in line for line in session.history)
    assert (await session.execute(":!")).shell_command is None


async def test_history_restores_draft_and_cursor_excludes_private_commands(env):
    session, transport, *_ = env
    await session.execute(":view hex")
    await session.execute(":status")
    await session.execute(":! echo private")
    await session.execute(":log start secret.jsonl")
    await session.connect()
    await session.execute(":hex 73 65 63 72 65 74")
    await session.wait_idle()
    assert session.history == ["view hex", "status"]
    await session.key(":")
    await session.paste("draft")
    await session.key("left")
    await session.key("up")
    assert session.command == "status"
    await session.key("up")
    assert session.command == "view hex"
    await session.key("down")
    await session.key("down")
    assert (session.command, session.command_cursor) == ("draft", 4)
    for _ in range(105):
        await session.execute(":view text")
    assert len(session.history) == 100
    assert "secret" not in repr(session.history)
    assert transport.written == b"secret"


async def test_command_completion_ctrl_d_unknown_and_empty_return(env):
    session = env[0]
    await session.key(":")
    await session.paste("view h")
    await session.key("tab")
    assert session.command == "view hex"
    await session.key("ctrl-d")
    assert session.command == "view hex"
    await session.key("enter")
    assert session.view == "hex"
    await session.key(":")
    await session.paste("invalid")
    assert not (await session.key("enter")).ok
    assert session.last_error == "Unknown command: invalid. Use :help for available commands."
    assert session.context == "TRANSMIT"
    await session.key(":")
    assert (await session.key("enter")).ok
    assert session.context == "TRANSMIT"


async def test_hex_guards_zero_retry_snapshot_and_exact_bytes(env):
    session, transport, messages, *_ = env
    assert not (await session.execute(":hex 61")).ok
    await session.connect()
    await session.execute(":buffer")
    await session.paste("pending")
    assert not (await session.execute(":hex 61")).ok
    await session.key("escape")
    assert not (await session.execute(":hex 61 xx")).ok
    assert not transport.written
    transport.outcomes.append(TransportError("No bytes"))
    await session.execute(":hex 00 ff 0D")
    await session.wait_idle()
    assert session.buffer == ""
    assert any(":hex 00 ff 0d" in message for message in messages)
    await session.connect()
    await session.execute(":hex 00 ff 0D")
    await session.wait_idle()
    assert transport.written == b"\x00\xff\r"
    assert session.mode == "buffer"


async def test_log_records_accepted_bytes_only_and_excludes_editor_command_shell(env):
    session, transport, _, _, logger, _ = env
    await session.connect()
    await session.execute(':log start "C:\\private logs\\capture.jsonl"')
    assert logger.paths == ["C:\\private logs\\capture.jsonl"]
    await session.execute(":buffer")
    await session.paste("never-transmitted")
    await session.key(":")
    await session.paste("private-command-draft")
    await session.key("escape")
    assert "never-transmitted" not in repr(logger.records)
    assert "private-command-draft" not in repr(logger.records)
    await session.key("escape")
    await session.paste("abcd")
    transport.outcomes.extend([1, 2])
    await session.key("enter")
    await session.wait_idle()
    tx = [record["data"] for record in logger.records if record["event"] == "tx"]
    assert bytes.fromhex("".join(tx)) == b"abcd"
    results = [record for record in logger.records if record["event"] == "send_result"]
    assert results[-1]["requested"] == results[-1]["accepted"] == 4
    assert results[-1]["uncertain"] is False
    assert all(record["driver"] == "test" for record in logger.records)
    assert all(
        record["target"] == {"cable": "selected", "device": 2, "instance": 3}
        for record in logger.records
    )


async def test_ctrl_c_and_quit_discard_pending_buffer_and_stop_logger(env):
    session, _, messages, _, logger, _ = env
    await session.execute(":buffer")
    await session.paste("pending")
    await session.execute(":log start ignored.jsonl")
    result = await session.key("ctrl-c")
    assert result.exit_requested
    assert session.closed
    assert session.buffer == ""
    assert any("Discarded 7" in message for message in messages)
    assert not logger.active
    assert not (await session.key("x")).ok


async def test_full_size_hex_can_be_entered_through_command_editor(env):
    session, transport, *_ = env
    await session.connect()
    await session.key(":")
    assert (await session.paste("hex " + "61 " * 4096)).ok
    assert (await session.key("enter")).ok
    await session.wait_idle()
    assert transport.written == b"a" * 4096
    assert session.buffer == ""


async def test_immediate_disconnect_settles_not_yet_started_submission(env):
    session, transport = await connected_buffer(env)
    logger = env[4]
    await session.execute(":log start ignored.jsonl")
    await session.key("enter")
    await session.disconnect()
    await session.wait_idle()
    results = [record for record in logger.records if record["event"] == "send_result"]
    assert len(results) == 1
    assert results[0]["requested"] == 3
    assert results[0]["accepted"] == len(transport.written)
    assert session.buffer == ("" if transport.written else "abc")
    assert session.state == "DISCONNECTED"


async def test_cancelling_disconnect_still_settles_and_releases(env):
    session, transport = await connected_buffer(env, "x" * 300)
    transport.write_gate = asyncio.Event()
    await session.key("enter")
    await asyncio.wait_for(transport.write_entered.wait(), 0.5)
    action = asyncio.create_task(session.disconnect())
    for _ in range(20):
        if session.state == "DISCONNECTING":
            break
        await asyncio.sleep(0)
    assert session.state == "DISCONNECTING"
    action.cancel()
    transport.write_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(action, 0.8)
    assert transport.released
    assert session.state == "DISCONNECTED"
    assert session.buffer == ""
    assert transport.max_operations == 1


@pytest.mark.parametrize("count", [-1, 999, True, None])
async def test_invalid_normal_write_count_is_uncertain(env, count):
    session, transport = await connected_buffer(env)
    transport.outcomes.append(count)
    await session.key("enter")
    await session.wait_idle()
    assert session.buffer == ""
    assert any("uncertain=True" in message for message in env[2])


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_send_timeout_must_be_finite_positive(timeout):
    with pytest.raises(ValueError):
        Session(FakeTransport(), write_timeout=timeout)


@pytest.mark.parametrize(
    "command,operation",
    [
        ("memeset", "memeset"),
        ("memset", "memeset"),
        ("mset", "memeset"),
        ("memget", "memget"),
        ("mget", "memget"),
    ],
)
async def test_memory_connected_order_pinned_target_and_exact_editor_retention(
    memory_env, command, operation
):
    session, transport, memory, messages = memory_env
    await session.connect()
    target = session.target
    await session.execute("buffer")
    await session.paste("ab\t::cd")
    await session.key("left")
    await session.key("left")
    session.command = "unfinished command"
    session.command_cursor = 4
    snapshot = (session.buffer, session.cursor, session.command, session.command_cursor)
    transport.events.clear()
    history = list(session.history)
    result = await session.execute(f':{command} ram "image file.hex"')
    assert result.ok
    assert transport.events == [
        "memory.prepare",
        "uart.close",
        "memory.run",
        "memory.close",
        "uart.connect",
    ]
    assert memory.requests == [(operation, "ram", "image file.hex")]
    assert memory.targets == [target]
    assert transport.targets[-1] == session.target == target
    assert (session.buffer, session.cursor, session.command, session.command_cursor) == snapshot
    assert session.buffer.encode("ascii") == b"ab\t:cd"
    assert session.state == "CONNECTED" and not session.memory_active
    assert not memory.busy and not transport.writes
    assert session.history == history
    assert "fake memory output" in messages
    assert any("restoring the original UART target" in message for message in messages)
    assert f"Memory {operation}: running memory tool." in messages


async def test_memory_initially_disconnected_never_connects(memory_env):
    session, transport, memory, messages = memory_env
    target = Target("pinned", 4, 8)
    session.target = target
    assert (await session.execute("memget ram image.hex")).ok
    assert transport.events == ["memory.prepare", "memory.run", "memory.close"]
    assert memory.targets == [target]
    assert session.target == target and session.state == "DISCONNECTED"
    assert not transport.targets and not transport.writes
    assert any("UART remains disconnected" in message for message in messages)


@pytest.mark.parametrize("argument", ["", "ram", "ram a.hex extra", 'ram "unterminated'])
async def test_memory_malformed_arguments_do_not_release_uart(memory_env, argument):
    session, transport, memory, _ = memory_env
    await session.connect()
    transport.events.clear()
    assert not (await session.execute("memeset " + argument)).ok
    assert transport.events == []
    assert session.state == "CONNECTED" and not memory.requests
    assert "preflight" in session.last_error


async def test_memory_unavailable_and_prepare_failure_do_not_disconnect(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    session.memory = None
    assert not (await session.execute("memget ram image.hex")).ok
    assert session.last_error == (
        "Memory preflight failed: Memory commands are unavailable in this session."
    )
    assert transport.close_calls == 0
    session.memory = memory
    memory.prepare_error = ValueError("input file does not exist")
    assert not (await session.execute("memeset ram missing.hex")).ok
    assert "input file does not exist" in session.last_error
    assert session.state == "CONNECTED" and transport.close_calls == 0
    assert not memory.targets


@pytest.mark.parametrize(
    "state,owns",
    [
        ("CONNECTING", True),
        ("ERROR", True),
        ("DISCONNECTED", True),
        ("CONNECTED", False),
        ("DISCONNECTING", True),
    ],
)
async def test_memory_unconfirmed_transport_never_prepares_or_runs(memory_env, state, owns):
    session, transport, memory, _ = memory_env
    session.state = state
    session._owns_transport = owns
    assert not (await session.execute("memget ram image.hex")).ok
    assert not transport.events and not memory.requests


async def test_memory_busy_and_active_send_fail_before_prepare(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    transport.events.clear()
    memory.busy = True
    assert not (await session.execute("memget ram image.hex")).ok
    assert not transport.events
    memory.busy = False
    transport.write_gate = asyncio.Event()
    await session.key("x")
    await transport.write_entered.wait()
    assert not (await session.execute("memget ram image.hex")).ok
    assert not transport.events and not memory.requests
    transport.write_gate.set()
    await session.wait_idle()
    assert transport.written == b"x"


@pytest.mark.parametrize("error", [TimeoutError("memory timeout"), RuntimeError("exit status 9")])
async def test_memory_failure_still_reaps_and_restores_without_replay(memory_env, error):
    session, transport, memory, messages = memory_env
    await session.connect()
    await session.execute("buffer")
    await session.paste("retained")
    await session.key("left")
    memory.run_error = error
    transport.events.clear()
    result = await session.execute("memeset ram image.hex")
    assert not result.ok
    assert transport.events == [
        "memory.prepare",
        "uart.close",
        "memory.run",
        "memory.close",
        "uart.connect",
    ]
    assert session.state == "CONNECTED"
    assert session.last_error.startswith(f"Memory command failed: {error}")
    assert "Memory may be partially modified" in session.last_error
    assert "No automatic retry" in session.last_error
    assert (session.buffer, session.cursor) == ("retained", 7)
    assert not transport.writes and not memory.busy
    assert any("Memory command failed" in message for message in messages)


@pytest.mark.parametrize("action", ["disconnect", "shutdown"])
async def test_fresh_session_explicit_close_reconciles_dirty_memory(monkeypatch, action):
    from juart import memory as memory_module

    transport = MemoryTransport()
    runner = memory_module.QuartusMemory()
    messages = []
    session = Session(transport, memory=runner, notify=messages.append)
    cleared = False
    recoverable = False
    attempts = []

    def reconcile():
        nonlocal cleared
        attempts.append("reconcile")
        if not recoverable:
            raise TransportError("prior native child is alive", code="release")
        cleared = True
        return "Recovered prior memory operation; memory may have been modified."

    original_connect = transport.connect

    async def guarded_connect(target):
        if not cleared:
            raise TransportError("dirty memory owner", code="release")
        await original_connect(target)

    monkeypatch.setattr(memory_module, "reconcile", reconcile)
    monkeypatch.setattr(transport, "connect", guarded_connect)
    if action == "disconnect":
        await session.connect()
        assert not transport.targets
    await getattr(session, action)()
    assert attempts == ["reconcile"]
    assert session.state == "ERROR" and not transport.targets
    assert "prior native child is alive" in session.last_error
    recoverable = True
    await getattr(session, action)()
    assert attempts == ["reconcile", "reconcile"]
    assert session.state == "DISCONNECTED" and cleared
    assert any("Recovered prior memory operation" in message for message in messages)
    if action == "disconnect":
        await session.connect()
        assert session.state == "CONNECTED" and len(transport.targets) == 1
        await session.shutdown()
    else:
        assert session.closed and not transport.targets


async def test_memory_runner_preflight_rejection_does_not_warn_partial_write(memory_env):
    session, transport, memory, messages = memory_env
    await session.connect()
    memory.start_on_run = False
    memory.run_error = TransportError("sole device required", code="target")
    assert not (await session.execute("memeset ram image.hex")).ok
    assert "sole device required" in session.last_error
    assert not memory.started
    assert not any("partially modified" in message for message in messages)
    assert session.state == "CONNECTED" and not transport.writes


@pytest.mark.parametrize("command_fails", [False, True])
async def test_memory_command_and_reconnect_errors_are_distinct(memory_env, command_fails):
    session, transport, memory, _ = memory_env
    await session.connect()
    if command_fails:
        memory.run_error = RuntimeError("tool exit 8")
    transport.connect_error = TransportError("cable disappeared")
    result = await session.execute("memget ram image.hex")
    assert not result.ok
    assert "UART reconnect failed" in session.last_error
    assert "cable disappeared" in session.last_error
    assert ("Memory command failed: tool exit 8" in session.last_error) == command_fails
    assert session.state == "DISCONNECTED" and not memory.busy
    assert not transport.writes


async def test_memory_uart_release_failure_prevents_tool_start(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    transport.close_error = TransportError("UART handle retained")
    assert not (await session.execute("memget ram image.hex")).ok
    assert transport.events[-2:] == ["memory.prepare", "uart.close"]
    assert not memory.targets and session.state == "ERROR"
    assert "UART release is unconfirmed" in session.last_error


async def test_memory_active_blocks_concurrent_edit_send_program_and_shell(memory_env):
    session, transport, memory, messages = memory_env
    await session.connect()
    memory.run_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await memory.run_entered.wait()
    assert session.memory_active and not session.sending
    assert session.state == "DISCONNECTED"
    assert "memory access active" in session.status()
    for command in ("buffer", "hex 61", "memeset ram other.hex", "!", "connect", "reconnect"):
        assert not (await session.execute(command)).ok
    assert not (await session.key("x")).ok
    assert not (await session.key(":")).ok
    assert not (await session.paste("secret")).ok
    assert not session._submit(b"direct", "direct").ok
    await session.connect()
    assert len(transport.targets) == 1
    assert session.context == "TRANSMIT" and session.mode == "direct"
    assert not session.buffer and not session.command and not transport.writes
    assert (await session.execute("status")).ok
    assert "memory access active" in messages[-1]
    memory.run_gate.set()
    assert (await task).ok
    assert len(transport.targets) == 2 and len(memory.requests) == 1


async def test_memory_cancel_is_child_only_waits_cleanup_then_restores(memory_env):
    session, transport, memory, messages = memory_env
    await session.connect()
    memory.run_gate = asyncio.Event()
    memory.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await memory.run_entered.wait()
    session.cancel_memory()
    await memory.close_entered.wait()
    assert session.memory_active and not task.done()
    assert len(transport.targets) == 1
    assert session.state == "DISCONNECTED" and memory.busy
    session.cancel_memory()  # Repeated Ctrl+C must not interrupt ownership cleanup.
    memory.close_gate.set()
    result = await task
    assert not result.ok and not task.cancelled()
    assert session.state == "CONNECTED" and not session.memory_active
    assert transport.events.index("memory.cancelled") < transport.events.index("memory.close")
    assert transport.events.index("memory.close") < len(transport.events) - 1
    assert transport.events[-1] == "uart.connect"
    assert "cancelled" in session.last_error
    assert any("cancelled" in message for message in messages)
    assert not transport.writes and not session.closed


async def test_memory_disposal_failure_returns_command_error(memory_env, monkeypatch):
    session, transport, memory, _ = memory_env

    def fail_discard(request):
        raise OSError("snapshot cleanup denied")

    monkeypatch.setattr(memory, "discard", fail_discard)
    result = await session.execute("memget ram image.hex")
    assert not result.ok
    assert "Memory input cleanup failed: snapshot cleanup denied" in session.last_error
    assert not session.memory_active and not memory.busy
    assert not transport.writes


async def test_memory_cancellation_before_child_starts_preserves_uart(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    transport.events.clear()
    session.on_change = lambda: session.cancel_memory() if session.memory_active else None
    assert not (await session.execute("memget ram image.hex")).ok
    assert not session.memory_active and not session.closed
    assert session.state == "CONNECTED" and transport.events == ["memory.prepare"]
    assert not memory.targets and not transport.writes
    assert "cancelled" in session.last_error
    assert memory.discarded == memory.requests
    session.on_change = None


@pytest.mark.parametrize("abort", ["cancel", "closed", "invalid_state"])
async def test_memory_unstarted_transaction_discards_real_snapshot(
    memory_env, monkeypatch, tmp_path, abort
):
    session, transport, _, messages = memory_env
    monkeypatch.setattr(quartus.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(memory_module, "reconcile", lambda: None)
    directory = tmp_path / "quartus" / "linux64"
    directory.mkdir(parents=True)
    for name in ("libjtag_client.so", "libjtag_atlantic.so", "jtagconfig", "quartus_stp"):
        (directory / name).write_bytes(b"")
    scripts = tmp_path / "custom_scripts"
    scripts.mkdir()
    (scripts / "memset.tcl").write_text("# Custom memory script stand-in\n")
    source = tmp_path / "input.mif"
    source.write_bytes(b"prepared source bytes")
    runner = memory_module.QuartusMemory(str(directory.parent), str(scripts))
    session.memory = runner
    snapshots = []
    prepare = runner.prepare
    prepared = asyncio.Event()

    def capture(*args):
        request = prepare(*args)
        snapshots.append(request.input_filename)
        prepared.set()
        return request

    async def forbidden(*args, **kwargs):
        pytest.fail("Aborted transaction must not start a memory child")

    monkeypatch.setattr(runner, "prepare", capture)
    monkeypatch.setattr(memory_module.asyncio, "create_subprocess_exec", forbidden)
    await session.connect()
    transport.events.clear()
    command = f'memeset ram "{source}"'
    if abort == "cancel":
        session.on_change = lambda: session.cancel_memory() if session.memory_active else None
        result = await session.execute(command)
        session.on_change = None
    else:
        await session._lifecycle_lock.acquire()
        task = asyncio.create_task(session.execute(command))
        try:
            await prepared.wait()
            assert snapshots[0].exists() and not runner.busy
            if abort == "closed":
                session.closed = True
            else:
                session.state = "ERROR"
        finally:
            session._lifecycle_lock.release()
        result = await task
    assert not result.ok and snapshots
    assert not snapshots[0].exists() and not snapshots[0].parent.exists()
    assert runner._prepared is None and runner._snapshot is None and not runner.busy
    assert not transport.events and not transport.writes
    assert source.read_bytes() == b"prepared source bytes"
    assert not any("partially modified" in message for message in messages)


@pytest.mark.parametrize("closing", [False, True])
async def test_memory_cancel_during_rx_cleanup_never_starts_tool(memory_env, closing):
    session, transport, memory, _ = memory_env
    transport.rx_cleanup_gate = asyncio.Event()
    await session.connect()
    await transport.rx_entered.wait()
    target = session.target
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await transport.rx_cleanup_entered.wait()
    rx_task = session._rx_task
    if closing:
        shutdown = asyncio.create_task(session.shutdown())
    else:
        session.cancel_memory()
    # Cancellation must escape worker shutdown, not be mistaken for RX's own cancel.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not task.done() and not memory.targets
    assert not rx_task.done() and transport.in_operation == 1
    assert transport.close_calls == 0 and len(transport.targets) == 1
    transport.rx_cleanup_gate.set()
    result = await asyncio.wait_for(task, 0.5)
    if closing:
        await asyncio.wait_for(shutdown, 0.5)
    assert not result.ok and "cancelled" in session.last_error
    assert rx_task.cancelled() and not session.memory_active
    assert "memory.run" not in transport.events and not memory.targets
    assert transport.close_calls == 1
    assert session.target == target and not transport.writes
    assert transport.max_operations == 1
    if closing:
        assert session.closed and session.state == "DISCONNECTED"
        assert len(transport.targets) == 1
    else:
        assert not session.closed and session.state == "CONNECTED"
        assert len(transport.targets) == 2
        transport.rx_cleanup_gate = None
        assert (await session.execute("memget ram retry.hex")).ok
        assert memory.targets == [target]
        assert session.state == "CONNECTED" and not memory.busy


async def test_stop_workers_caller_cancellation_preserves_inflight_sender(memory_env):
    session, _, _, _ = memory_env
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def sender():
        entered.set()
        await gate.wait()

    sender_task = asyncio.create_task(sender())
    session._send_task = sender_task
    await entered.wait()
    stopping = asyncio.create_task(session._stop_workers())
    await asyncio.sleep(0)
    stopping.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert not sender_task.done()
        assert session._send_task is sender_task
    finally:
        gate.set()
        await session._stop_workers()
    assert sender_task.done() and not sender_task.cancelled()
    assert session._send_task is None


async def test_memory_cancel_during_uart_disconnect_retries_release_before_restore(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    target = session.target
    transport.events.clear()
    transport.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await transport.close_entered.wait()
    session.cancel_memory()
    await asyncio.wait_for(transport.close_reentered.wait(), 0.5)
    assert len(transport.targets) == 1 and not memory.targets
    transport.close_gate.set()
    assert not (await task).ok
    assert transport.events == [
        "memory.prepare",
        "uart.close",
        "memory.close",
        "uart.close",
        "uart.connect",
    ]
    assert session.state == "CONNECTED" and session.target == target
    assert not memory.busy and not transport.writes


async def test_memory_cancel_during_finalization_cannot_interrupt_reaping(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    memory.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await memory.close_entered.wait()
    session.cancel_memory()
    await asyncio.sleep(0)
    assert session.memory_active and not task.done() and memory.busy
    assert len(transport.targets) == 1
    memory.close_gate.set()
    assert not (await task).ok
    assert session.state == "CONNECTED" and not memory.busy
    assert "cancelled" in session.last_error


async def test_memory_dispatch_cancellation_waits_safe_release(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    memory.run_gate = asyncio.Event()
    memory.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await memory.run_entered.wait()
    task.cancel()
    await memory.close_entered.wait()
    assert not task.done() and len(transport.targets) == 1
    memory.close_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not memory.busy and not session.memory_active
    assert session.state == "CONNECTED" and not transport.writes


@pytest.mark.parametrize("action", ["disconnect", "shutdown"])
async def test_memory_lifecycle_cancels_before_lock_and_does_not_restore(memory_env, action):
    session, transport, memory, _ = memory_env
    await session.connect()
    target = session.target
    memory.run_gate = asyncio.Event()
    memory.close_gate = asyncio.Event()
    task = asyncio.create_task(session.execute("memget ram image.hex"))
    await memory.run_entered.wait()
    closing = asyncio.create_task(getattr(session, action)())
    await memory.close_entered.wait()
    assert not closing.done() and len(transport.targets) == 1
    assert session.closed == (action == "shutdown")
    memory.close_gate.set()
    await closing
    assert not (await task).ok
    assert session.state == "DISCONNECTED" and not memory.busy
    assert session.target == target and len(transport.targets) == 1
    assert not transport.writes


@pytest.mark.parametrize("busy_retained", [False, True])
async def test_memory_failed_release_blocks_connect_shell_and_retries_disconnect(
    memory_env, busy_retained
):
    session, transport, memory, _ = memory_env
    await session.connect()
    target = session.target
    if busy_retained:
        memory.retain_child = True
    else:
        memory.close_error = RuntimeError("reap failed")
    assert not (await session.execute("memget ram image.hex")).ok
    assert not session.memory_active and memory.busy
    assert session.state == "ERROR" and "Memory release failed" in session.last_error
    assert session.target == target and len(transport.targets) == 1
    # Even a provider incorrectly reporting busy=False cannot erase a close failure.
    if not busy_retained:
        memory.busy = False
    await session.connect()
    assert not (await session.execute("!")).shell_requested
    assert not (await session.execute("memget ram image.hex")).ok
    assert len(transport.targets) == 1
    memory.close_error = None
    memory.retain_child = False
    await session.disconnect()
    assert not memory.busy and session.state == "DISCONNECTED"
    await session.connect()
    assert session.state == "CONNECTED" and session.target == target
    assert transport.targets[-1] == target
    assert transport.events.count("memory.close") == 2


async def test_memory_shutdown_retries_retained_child_on_repeated_shutdown(memory_env):
    session, transport, memory, _ = memory_env
    await session.connect()
    memory.close_error = RuntimeError("cannot reap")
    assert not (await session.execute("memget ram image.hex")).ok
    await session.shutdown()
    assert session.closed and session.state == "ERROR" and memory.busy
    attempts = transport.events.count("memory.close")
    memory.close_error = None
    await session.shutdown()
    assert transport.events.count("memory.close") == attempts + 1
    assert session.state == "DISCONNECTED" and not memory.busy
    assert len(transport.targets) == 1


async def test_memory_help_lists_canonical_commands_and_aliases(memory_env):
    session, _, _, messages = memory_env
    assert (await session.execute("help")).ok
    for name in (":mset", ":memset", ":mget", ":memget"):
        assert name in messages[-1]
    # The same wording on every driver; the tool is named when the command runs.
    assert "Write a .mif/.hex file into a memory instance." in messages[-1]
    assert "Read a memory instance into a new .mif/.hex file." in messages[-1]
    assert "Quartus" not in messages[-1]


@pytest.mark.parametrize(
    ("tool", "expected"), [("Quartus memory tool", "Quartus memory tool"), (None, "memory tool")]
)
async def test_memory_notice_names_the_runner_tool(memory_env, tool, expected):
    session, _, memory, messages = memory_env
    if tool is not None:
        memory.TOOL_NAME = tool  # QuartusMemory keeps the Windows/Linux wording
    await session.connect()
    assert (await session.execute(':memget ram "dump.mif"')).ok
    assert f"Memory memget: running {expected}." in messages


@pytest.fixture
def short_deadlines(monkeypatch):
    monkeypatch.setattr(FakeTransport, "connect_timeout", 0.1)
    monkeypatch.setattr(FakeTransport, "operation_timeout", 0.1)
    monkeypatch.setattr(session_module, "_LIFECYCLE_MARGIN", 0.1)
    monkeypatch.setattr(session_module, "_RELEASE_BOUND", 0.1)
    monkeypatch.setattr(session_module, "_READ_TIMEOUT", 0.02)
    monkeypatch.setattr(session_module, "_READ_MARGIN", 0.03)


def state_codes(logger):
    return [(row["state"], row["code"]) for row in logger.records if row["event"] == "state"]


async def test_hanging_connect_reports_a_timeout_and_releases(env, short_deadlines):
    session, transport, messages, _, logger, _ = env
    logger.active = True

    async def hang(target):
        await asyncio.Event().wait()

    transport.connect = hang
    await asyncio.wait_for(session.connect(), 2)
    assert messages == [
        "Connection failed: timed out after 0.2 s waiting for the driver to connect. "
        "Check the cable and board power, then use :connect."
    ]
    assert state_codes(logger) == [
        ("CONNECTING", "connect_started"),
        ("ERROR", "timeout"),
        ("DISCONNECTED", "released"),
    ]
    assert transport.close_calls == 1


async def test_hanging_close_reports_a_timeout_and_keeps_ownership(env, short_deadlines):
    session, transport, messages, _, logger, _ = env
    logger.active = True
    release = asyncio.Event()
    original_close = transport.close

    async def hang():
        await release.wait()
        await original_close()

    transport.close = hang
    await session.connect()
    del messages[:]
    await asyncio.wait_for(session.disconnect(), 2)
    assert messages == [
        "Release failed; transport ownership is unconfirmed: timed out after 0.2 s "
        "waiting for the driver to close. Use :disconnect to retry."
    ]
    assert state_codes(logger)[-2:] == [
        ("DISCONNECTING", "disconnect_started"),
        ("ERROR", "timeout"),
    ]
    assert session.state == "ERROR"
    await session.connect()
    assert "Release is not confirmed" in messages[-1]
    release.set()
    await session.disconnect()
    assert session.state == "DISCONNECTED"
    assert state_codes(logger)[-1] == ("DISCONNECTED", "released")


@pytest.mark.parametrize("concurrent", [False, True])
async def test_hanging_read_reports_a_timeout_and_releases(env, short_deadlines, concurrent):
    session, transport, messages, _, logger, _ = env
    logger.active = True
    session.concurrent_io = concurrent

    async def hang(max_bytes, timeout):
        await asyncio.Event().wait()

    transport.read = hang
    await session.connect()
    await asyncio.wait_for(session._rx_task, 2)
    await asyncio.wait_for(session.wait_idle(), 2)
    assert messages[1:] == [
        "Transport failed: timed out after 0.05 s waiting for the driver to read. "
        "Check the cable and board power, then use :connect."
    ]
    assert state_codes(logger)[-2:] == [("ERROR", "timeout"), ("DISCONNECTED", "released")]
    assert transport.close_calls == 1


@pytest.mark.parametrize("operation", ["connect", "close"])
async def test_backend_timeout_message_arrives_before_the_session_deadline(
    env, short_deadlines, monkeypatch, operation
):
    session, transport, messages, _, logger, _ = env
    logger.active = True
    failed = False
    # Never reached here: wide enough that a stalled test host cannot expire it.
    monkeypatch.setattr(session_module, "_LIFECYCLE_MARGIN", 5.0)

    async def backend(*args):
        nonlocal failed
        if failed:
            return
        failed = True
        # A backend reports only after its own deadline and after reaping its worker.
        await asyncio.sleep(transport.connect_timeout + 0.02)
        raise TransportError("backend timed out; worker reaped.", code="timeout")

    setattr(transport, operation, backend)
    await session.connect()
    if operation == "close":
        del messages[:]
        await session.disconnect()
    expected = (
        "Connection failed: backend timed out; worker reaped."
        if operation == "connect"
        else "Release failed; transport ownership is unconfirmed: "
        "backend timed out; worker reaped. Use :disconnect to retry."
    )
    assert messages == [expected]
    # A timeout the backend reports is a timeout, whichever side noticed it.
    assert ("ERROR", "timeout") in state_codes(logger)
    assert ("ERROR", "release_failed") not in state_codes(logger)
    if operation == "close":
        # Ownership stays unconfirmed until a release succeeds.
        assert session._owns_transport and session.state == "ERROR"
    await session.disconnect()
    assert session.state == "DISCONNECTED"


async def test_close_failure_other_than_a_timeout_stays_a_release_failure(env):
    session, transport, messages, _, logger, _ = env
    logger.active = True
    failed = False

    async def close():
        nonlocal failed
        if not failed:
            failed = True
            raise TransportError("driver refused the close.", code="driver")

    transport.close = close
    await session.connect()
    del messages[:]
    await session.disconnect()
    assert messages == [
        "Release failed; transport ownership is unconfirmed: driver refused the close."
    ]
    assert ("ERROR", "release_failed") in state_codes(logger)
    assert session._owns_transport
    await session.disconnect()
    assert session.state == "DISCONNECTED"


@pytest.fixture
async def real_log(tmp_path):
    # The CLI's own wiring: logger diagnostics and command results share one sink.
    session = cli.create_session(FakeTransport(), Target(), None, concurrent_io=False)
    messages = []
    session.notify = messages.append
    yield session, messages, tmp_path
    await session.shutdown()


async def test_log_start_confirms_the_resolved_path_and_stop_reports_once(real_log, monkeypatch):
    session, messages, tmp_path = real_log
    monkeypatch.chdir(tmp_path)
    assert (await session.execute(":log start relative.jsonl")).ok
    shown = os.path.abspath("relative.jsonl")
    assert os.path.isabs(shown) and os.path.samefile(shown, tmp_path / "relative.jsonl")
    assert messages == [f"Logging to {shown}."]
    assert session.logger.active
    assert (await session.execute(":log stop")).ok
    assert messages[1:] == ["Log stopped: last sequence 1, unwritten 0."]
    assert (tmp_path / "relative.jsonl").read_text(encoding="utf-8").count("log_started") == 1


async def test_log_start_expands_the_home_directory(real_log, monkeypatch):
    session, messages, tmp_path = real_log
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert (await session.execute(":log start ~/home.jsonl")).ok
    assert messages == [f"Logging to {tmp_path / 'home.jsonl'}."]
    assert (await session.execute(":log stop")).ok
    assert (tmp_path / "home.jsonl").is_file()


async def test_log_start_failure_is_one_clean_notice_and_quit_adds_none(real_log):
    session, messages, tmp_path = real_log
    path = tmp_path / "existing.jsonl"
    path.write_text("kept\n", encoding="utf-8")
    assert not (await session.execute(f':log start "{path}"')).ok
    expected = FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
    assert messages == [f"Log command failed: {expected}"]
    assert path.read_text(encoding="utf-8") == "kept\n"
    await session.shutdown()
    assert messages[1:] == ["Already disconnected.", "Discarded 0 pending byte(s)."]


async def test_log_stop_while_idle_says_logging_is_not_active(real_log):
    session, messages, tmp_path = real_log
    assert (await session.execute(":log stop")).ok
    assert messages == ["Logging is not active."]


async def test_log_failure_while_running_is_reported_once_then_stop_is_idle(real_log):
    session, messages, tmp_path = real_log
    await session.execute(f':log start "{tmp_path / "broken.jsonl"}"')
    del messages[:]
    session.logger.emit("shell", command="never logged")
    assert messages == ["invalid log record: unsupported log event; last_written=0"]
    assert (await session.execute(":log stop")).ok
    await session.shutdown()
    assert messages[1:] == [
        "Logging is not active.",
        "Already disconnected.",
        "Discarded 0 pending byte(s).",
    ]


@pytest.mark.parametrize("action", ["stop", "quit"])
async def test_log_stop_failure_is_one_notice_with_the_reason(real_log, monkeypatch, action):
    session, messages, tmp_path = real_log
    worker = tmp_path / "stalled_worker.py"
    worker.write_text(
        "import json, sys, time\n"
        "open(sys.argv[1], 'x').close()\n"
        "print(json.dumps({'kind': 'ready'}), flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(logging_module, "_WORKER_PATH", worker)
    session.logger._timeout = 0.25
    await session.execute(f':log start "{tmp_path / "stalled.jsonl"}"')
    del messages[:]
    if action == "stop":
        assert not (await session.execute(":log stop")).ok
    else:
        await session.shutdown()
    report = "Log stopped: last sequence 0, unwritten 1. Error: log shutdown timed out."
    lifecycle = (
        [] if action == "stop" else ["Already disconnected.", "Discarded 0 pending byte(s)."]
    )
    assert messages == [*lifecycle, report]


async def test_requested_connect_names_the_resolved_target_once(env):
    session, transport, messages, *_ = env
    await session.connect()
    assert messages == ["Connected: cable selected, device 2, instance 3."]
    await session.connect()
    assert messages[1:] == ["Already connected."]
    assert (await session.execute(":reconnect")).ok
    assert messages[2:] == ["Connected: cable selected, device 2, instance 3."]
    transport.info = lambda: {"driver": "test"}
    session.target = Target()
    assert (await session.execute(":r")).ok
    assert messages[-1] == "Connected: cable unavailable, device unavailable, instance unavailable."


async def test_failed_connect_and_memory_restore_do_not_announce_a_connection(memory_env):
    session, transport, memory, messages = memory_env
    transport.connect_error = TransportError("no cable", code="target")
    await session.connect()
    assert not any(message.startswith("Connected:") for message in messages)
    transport.connect_error = None
    await session.connect()
    del messages[:]
    assert (await session.execute(":memset ram image.hex")).ok
    assert session.state == "CONNECTED"
    assert "Memory access released; restoring the original UART target." in messages
    assert not any(message.startswith("Connected:") for message in messages)


async def test_info_prints_the_same_leading_keys_for_every_driver(env):
    session, transport, messages, *_ = env
    assert (await session.execute(":info")).ok
    assert messages[-1].splitlines() == [
        "driver: test",
        "cable: unavailable",
        "device: unavailable",
        "instance: unavailable",
        "state: DISCONNECTED",
    ]
    await session.connect()
    transport.info = lambda: {
        "driver": "macos",
        "connected": True,
        "cable": "selected",
        "device": 2,
        "instance": 3,
        "worker_pid": None,
        "high_water": {"ring": 12, "tx": 0},
        "epoch": 4,
    }
    assert (await session.execute(":i")).ok
    assert messages[-1].splitlines() == [
        "driver: macos",
        "cable: selected",
        "device: 2",
        "instance: 3",
        "state: CONNECTED",
        "metadata.connected: True",
        "metadata.worker_pid: unavailable",
        "metadata.high_water.ring: 12",
        "metadata.high_water.tx: 0",
        "metadata.epoch: 4",
    ]
    transport.info = lambda: 1 / 0
    assert (await session.execute(":info")).ok
    assert messages[-1].splitlines()[0] == "driver: unavailable"


async def test_status_keeps_its_single_line_summary(env):
    session, *_ = env
    assert session.status() == (
        "[disconnected] [direct] [transmit] pending=0/4096 [idle] "
        "view=text log=off shell=not selected last_error=none"
    )


async def test_connect_and_close_deadlines_follow_the_transport_separately(env, monkeypatch):
    session, transport, messages, _, _, _ = env
    monkeypatch.setattr(session_module, "_LIFECYCLE_MARGIN", 0.05)
    monkeypatch.setattr(session_module, "_RELEASE_BOUND", 0.1)
    transport.connect_timeout, transport.operation_timeout = 0.15, 0.25
    release = asyncio.Event()
    original_connect, original_close = transport.connect, transport.close

    async def hang(*args):
        await release.wait()

    transport.connect = hang
    # A :connect retry waits as long as the first attempt.
    for _ in range(2):
        await asyncio.wait_for(session.connect(), 2)
    assert (
        messages
        == [
            "Connection failed: timed out after 0.2 s waiting for the driver to connect. "
            "Check the cable and board power, then use :connect."
        ]
        * 2
    )
    transport.connect, transport.close = original_connect, hang
    await session.connect()
    del messages[:]
    await asyncio.wait_for(session.disconnect(), 2)
    assert messages == [
        "Release failed; transport ownership is unconfirmed: timed out after 0.3 s "
        "waiting for the driver to close. Use :disconnect to retry."
    ]
    transport.close = original_close
    await session.disconnect()
    assert session.state == "DISCONNECTED"


async def test_short_operation_timeout_does_not_cut_a_release_short(env):
    """A backend's containment after a close takes its own time, whatever its timeouts."""
    session, transport, messages, _, logger, _ = env
    logger.active = True
    transport.operation_timeout = 0.1
    session.write_timeout = 0.1
    original_close = transport.close

    async def contained_close():
        # Longer than operation_timeout plus the margin: a grace period, a kill, a reap.
        await asyncio.sleep(1.3)
        await original_close()

    transport.close = contained_close
    await session.connect()
    del messages[:]
    await session.disconnect()
    assert session.state == "DISCONNECTED" and not session._owns_transport
    assert ("DISCONNECTED", "released") in state_codes(logger)
    assert not [text for text in messages if "Release failed" in text]


async def test_lifecycle_deadline_is_never_shorter_than_the_write_timeout(monkeypatch):
    monkeypatch.setattr(session_module, "_LIFECYCLE_MARGIN", 0.05)
    transport = FakeTransport()
    transport.connect_timeout = 0.05
    messages = []
    session = Session(transport, notify=messages.append, write_timeout=0.2)

    async def hang(target):
        await asyncio.Event().wait()

    transport.connect = hang
    await asyncio.wait_for(session.connect(), 2)
    assert "timed out after 0.25 s waiting for the driver to connect" in messages[0]
    await session.shutdown()


async def test_transport_without_deadlines_never_strands_the_session(env, monkeypatch):
    session, transport, messages, _, _, _ = env
    monkeypatch.delattr(FakeTransport, "connect_timeout")
    with pytest.raises(AttributeError):
        await session.connect()
    assert session.state == "DISCONNECTED" and not session._owns_transport
    assert not transport.targets
    transport.connect_timeout = 3.0
    monkeypatch.delattr(FakeTransport, "operation_timeout")
    await session.connect()
    await session.disconnect()
    assert session.state == "ERROR"
    assert messages[-1].startswith("Release failed; transport ownership is unconfirmed: ")
    transport.operation_timeout = 3.0
    await session.disconnect()
    assert session.state == "DISCONNECTED"
