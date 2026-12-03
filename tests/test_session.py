"""Observable session behavior with bounded, explicitly injected transport fakes."""

import asyncio
from collections import deque

import pytest

from juart.backends.base import Target, TransportError
from juart.session import Session


class FakeTransport:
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


@pytest.mark.parametrize("uncertain", [False, True])
async def test_partial_delivery_clears_buffer_and_exposes_copyable_snapshot(env, uncertain):
    session, transport = await connected_buffer(env)
    messages = env[2]
    transport.outcomes.extend([2, TransportError("Failed", uncertain=uncertain)])
    await session.key("enter")
    await session.wait_idle()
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
