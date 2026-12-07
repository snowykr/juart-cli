"""Exercise the real prompt_toolkit parser without a terminal or FPGA."""

import asyncio
import re
import signal
from contextlib import asynccontextmanager, contextmanager

import pytest
from prompt_toolkit.application import get_app
from prompt_toolkit.application.current import set_app
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from juart import terminal
from juart.commands import CommandResult
from juart.logging import JsonLogger
from juart.macros import MacroDefinition, MacroRegistry, MacroStep, ParameterReference
from juart.session import Session
from juart.terminal import RxLines, _Terminal, render_rx, run_terminal


class RecordingOutput(DummyOutput):
    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(data)

    def write_raw(self, data):
        self.parts.append(data)

    @property
    def text(self):
        return "".join(self.parts)


class MemoryTransport:
    connect_timeout = operation_timeout = 3.0

    def __init__(self):
        self.incoming = asyncio.Queue()
        self.written = bytearray()
        self.connect_error = None
        self.connected = False
        self.close_calls = 0
        self.close_error = None
        self.write_gate = None
        self.write_started = asyncio.Event()

    async def connect(self, target):
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    async def read(self, max_bytes, timeout):
        try:
            return await asyncio.wait_for(self.incoming.get(), min(timeout, 0.01))
        except TimeoutError:
            return b""

    async def write(self, data, timeout):
        self.write_started.set()
        if self.write_gate is not None:
            await self.write_gate.wait()
        self.written.extend(data)
        return len(data)

    async def close(self):
        self.close_calls += 1
        if self.close_error:
            raise self.close_error
        self.connected = False

    def info(self):
        return {"driver": "test"}


async def eventually(condition, timeout=3):
    async def wait():
        while not condition():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(wait(), timeout)


@asynccontextmanager
async def running(*, auto_connect=False, transport=None, session=None):
    transport = transport or (session.transport if session is not None else MemoryTransport())
    session = session or Session(transport, write_timeout=0.2)
    output = RecordingOutput()
    with create_pipe_input() as pipe:
        ui = _Terminal(session, shell=None, input=pipe, output=output, auto_connect=auto_connect)
        task = asyncio.create_task(ui.run())
        await eventually(lambda: bool(ui.tasks))
        try:
            if auto_connect:
                await eventually(
                    lambda: (
                        session.state in {"CONNECTED", "DISCONNECTED"}
                        and bool(transport.connected or session.last_error)
                    )
                )
            yield ui, pipe, transport, output
        finally:
            if not task.done():
                pipe.send_text("\x03")
            try:
                await asyncio.wait_for(task, 4)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


class GatedMacroSession(Session):
    """Keep command dispatch blocked through separately gated cancellation cleanup."""

    def __init__(self, transport):
        super().__init__(
            transport,
            macros=MacroRegistry((MacroDefinition("gated", (), (MacroStep("info", ()),)),)),
        )
        self.busy = False
        self.started = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self.cleanup_started = asyncio.Event()
        self.cleanup_release = asyncio.Event()
        self.cleanup_finished = asyncio.Event()
        self.cancel_calls = 0
        self.input_calls = []
        self.shutdown_started = asyncio.Event()

    @property
    def macro_active(self):
        return self.busy

    def cancel_macro(self):
        if self.busy:
            self.cancel_calls += 1
            self.cancel_requested.set()
            self._changed()

    async def key(self, name):
        self.input_calls.append(("key", name))
        return await super().key(name)

    async def paste(self, text):
        self.input_calls.append(("paste", text))
        return await super().paste(text)

    async def execute(self, line):
        if line.lstrip(":") != "macro run gated":
            return await super().execute(line)
        self.busy = True
        self.started.set()
        self._changed()
        try:
            await self.cancel_requested.wait()
        finally:
            self.cleanup_started.set()
            await self.cleanup_release.wait()
            self.busy = False
            self.cleanup_finished.set()
            self._changed()
        return CommandResult()

    async def shutdown(self):
        self.shutdown_started.set()
        if self.started.is_set():
            assert self.cleanup_finished.is_set()
        await super().shutdown()


@asynccontextmanager
async def running_macro(session, *, auto_connect=False):
    async with running(session=session, auto_connect=auto_connect) as state:
        try:
            yield state
        finally:
            session.cleanup_release.set()


@pytest.mark.parametrize("interrupt", ["key", "signal"])
async def test_macro_cancellation_bypasses_blocked_dispatch_and_discards_input(
    monkeypatch, interrupt
):
    session = GatedMacroSession(MemoryTransport())
    shell_calls = []

    async def unexpected_shell(*args):
        shell_calls.append(args)
        pytest.fail("macro input invoked a shell")

    monkeypatch.setattr(terminal, "run_shell", unexpected_shell)
    try:
        async with running_macro(session, auto_connect=True) as (ui, pipe, transport, _):
            pipe.send_text(":buffer\rabc\x1b[D")
            await eventually(lambda: session.buffer == "abc" and session.cursor == 2)
            # A single terminal read queues these bytes before :macro run begins.
            pipe.send_text(":macro run gated\rQUEUED\x1b[200~queued paste\x1b[201~")
            await asyncio.wait_for(session.started.wait(), 2)
            calls = list(session.input_calls)
            assert ui.input_queue.empty()
            assert "[macro busy; Ctrl+C cancels; input discarded]" in ui.status()
            pipe.send_text("NEW:! forbidden\r\x04\x1b[200~new paste\x1b[201~")
            # Probe queue draining independently of the terminal parser's batching.
            ui.input_queue.put_nowait(("key", "queued"))
            ui.input_queue.put_nowait(("paste", "queued paste"))
            ui.changed()
            assert ui.input_queue.empty()
            if interrupt == "key":
                pipe.send_text("\x03")
            else:
                ui.app.key_processor.send_sigint()
            await asyncio.wait_for(session.cleanup_started.wait(), 2)
            assert session.cancel_calls == 1
            assert not ui.tasks[0].done()
            assert not ui.app.is_done
            # Repeated cancellation and paste during cleanup must not quit or leak.
            pipe.send_text("\x03\x03\x1b[200~late paste\x1b[201~")
            await eventually(lambda: session.cancel_calls == 3)
            assert session.input_calls == calls
            assert (session.mode, session.buffer, session.cursor) == ("buffer", "abc", 2)
            assert transport.written == b"" and not session.closed
            session.cleanup_release.set()
            await eventually(lambda: not session.macro_active)
            assert "macro busy" not in ui.status()
            assert not ui.tasks[0].done() and not ui.app.is_done
            pipe.send_text("X")
            await eventually(lambda: session.buffer == "abXc")
            assert transport.written == b"" and shell_calls == []
    finally:
        session.cleanup_release.set()


@pytest.mark.parametrize("interrupts", [1, 1500])
async def test_macro_queued_ctrl_c_cancels_without_entering_session_key(interrupts):
    session = GatedMacroSession(MemoryTransport())
    try:
        async with running_macro(session) as (ui, pipe, _, _):
            for key in ":macro run gated":
                ui.enqueue("key", key)
            ui.enqueue("key", "enter")
            for _ in range(interrupts):
                ui.enqueue("key", "ctrl-c")
            ui.enqueue("paste", "discarded")
            await asyncio.wait_for(session.cleanup_started.wait(), 2)
            assert session.cancel_calls == 1
            assert ("key", "ctrl-c") not in session.input_calls
            assert ui.input_queue.empty()
            assert not ui.tasks[0].done() and not ui.app.is_done
            session.cleanup_release.set()
            await eventually(lambda: not session.macro_active)
    finally:
        session.cleanup_release.set()


@pytest.mark.parametrize("exit_method", ["eof", "application", "cancel"])
async def test_terminal_shutdown_joins_macro_cleanup_and_restores_terminal(
    monkeypatch, exit_method
):
    transport = MemoryTransport()
    session = GatedMacroSession(transport)
    previous = (session.notify, session.on_rx, session.on_change)
    raw = False
    with create_pipe_input() as pipe:
        original_raw_mode = pipe.raw_mode

        @contextmanager
        def raw_mode():
            nonlocal raw
            with original_raw_mode():
                raw = True
                try:
                    yield
                finally:
                    raw = False

        monkeypatch.setattr(pipe, "raw_mode", raw_mode)
        ui = _Terminal(session, shell=None, input=pipe, output=RecordingOutput(), auto_connect=True)
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: session.state == "CONNECTED")
            pipe.send_text(":buffer\rretained:macro run gated\r")
            await asyncio.wait_for(session.started.wait(), 2)
            assert raw and session.buffer == "retained"
            if exit_method == "eof":
                pipe.close()
            elif exit_method == "application":
                ui.app.exit(result=0)
            else:
                task.cancel()
            await asyncio.wait_for(session.cleanup_started.wait(), 2)
            assert session.closed and session.macro_active
            assert not task.done() and not session.shutdown_started.is_set()
            assert not raw and not ui.app._running_in_terminal
            assert transport.close_calls == 0
            session.cleanup_release.set()
            if exit_method == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
            else:
                assert await asyncio.wait_for(task, 3) == 0
            assert session.cleanup_finished.is_set() and session.shutdown_started.is_set()
            assert session.closed and not session.macro_active
            assert transport.close_calls == 1 and not transport.connected
            assert not raw and all(worker.done() for worker in ui.tasks)
            assert (session.notify, session.on_rx, session.on_change) == previous
        finally:
            session.cleanup_release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()


async def test_macro_startup_discoverability_does_not_execute_and_help_lists_commands():
    session = GatedMacroSession(MemoryTransport())
    async with running_macro(session) as (ui, pipe, transport, output):
        await eventually(lambda: "Loaded 1 macro(s)." in output.text)
        assert ":macro list, :macro show NAME or :macro run NAME [ARG ...]." in output.text
        assert not session.started.is_set() and not session.macro_active
        assert transport.written == b""
        output.parts.clear()
        pipe.send_text(":h\r")
        await eventually(lambda: ":macro list" in output.text and ":macro show" in output.text)
        assert ":macro run" in output.text


class GatedMemoryTool:
    def __init__(self):
        self.busy = False
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    def prepare(self, operation, instance, filename):
        return operation, instance, filename

    def discard(self, request):
        assert len(request) == 3

    async def run(self, request, target, notify):
        self.busy = True
        self.started.set()
        try:
            notify("memory output: \x1b[2J visible")
            await self.finish.wait()
        finally:
            self.busy = False

    async def close(self):
        self.busy = False


def parameterized_memory_session():
    return Session(
        MemoryTransport(),
        macros=MacroRegistry(
            (
                MacroDefinition(
                    "capture",
                    ("instance", "filename"),
                    (
                        MacroStep(
                            "memget",
                            (ParameterReference("instance"), ParameterReference("filename")),
                        ),
                        MacroStep("view", ("hex",)),
                    ),
                ),
            )
        ),
    )


@pytest.mark.parametrize("entry", ["typed", "pasted"])
@pytest.mark.parametrize(
    ("instance", "filename"),
    [
        ("測定 メモリ", r"C:\測定 データ\結果.mif"),
        ("측정 메모리", r"C:\측정 데이터\결과.mif"),
    ],
)
async def test_unicode_macro_arguments_reach_typed_handler_unchanged(
    monkeypatch, entry, instance, filename
):
    session = parameterized_memory_session()
    calls = []

    async def capture_memory(operation, instance, filename):
        calls.append((operation, instance, filename))
        return CommandResult()

    monkeypatch.setattr(session, "_execute_memory", capture_memory)
    command = f'macro run capture "{instance}" "{filename}"'
    async with running(session=session, auto_connect=True) as (ui, pipe, transport, output):
        text = ":" + command
        pipe.send_text(text if entry == "typed" else f"\x1b[200~{text}\x1b[201~")
        await eventually(lambda: session.command == command)
        # The trailing display cell anchors an end-of-line cursor; it is not input.
        assert "".join(fragment[1] for fragment in ui.editor()) == text + " "
        assert calls == [] and transport.written == b""
        pipe.send_text("\r")
        await eventually(lambda: "Macro capture: completed." in output.text)
        assert calls == [("memget", instance, filename)]
        assert session.view == "hex" and session.context == "TRANSMIT"
        assert session.history == [] and transport.written == b""
        pipe.send_text(":\x1b[A")
        await eventually(lambda: session.context == "COMMAND")
        assert session.command == ""


async def test_unicode_macro_cancellation_preserves_buffer_and_excludes_history():
    session = parameterized_memory_session()
    tool = GatedMemoryTool()
    session.memory = tool
    async with running(session=session, auto_connect=True) as (ui, pipe, transport, _):
        pipe.send_text(":buffer\rabc\x1b[D")
        await eventually(lambda: session.buffer == "abc" and session.cursor == 2)
        pipe.send_text(':macro run capture "測定 메모리" "C:\\測定 데이터\\結果.mif"\r')
        await asyncio.wait_for(tool.started.wait(), 2)
        assert session.macro_active
        pipe.send_text("無視\x1b[200~버릴 입력\x1b[201~\x03")
        await eventually(lambda: not session.macro_active and not session.memory_active)
        assert "cancelled" in session.last_error
        assert session.state == "CONNECTED" and not ui.app.is_done
        assert session.view == "text"
        assert (session.buffer, session.cursor) == ("abc", 2)
        assert session.history == ["buffer"] and transport.written == b""
        pipe.send_text("X")
        await eventually(lambda: session.buffer == "abXc")
        assert transport.written == b""


async def test_memory_discards_queued_input_and_ctrl_c_cancels_without_quitting():
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        tool = GatedMemoryTool()
        ui.session.memory = tool
        pipe.send_text(":buffer\rabc")
        await eventually(lambda: ui.session.buffer == "abc")
        pipe.send_text(":mget DMEM output.mif\rXYZ")
        await asyncio.wait_for(tool.started.wait(), 2)
        pipe.send_text("ignored\x1b[200~pasted\x1b[201~")
        await eventually(lambda: "memory output:" in output.text)
        assert ui.session.buffer == "abc"
        assert transport.written == b""
        assert "\\x1B[2J" in output.text
        assert "memory busy" in ui.status()
        pipe.send_text("\x03")
        await eventually(lambda: not ui.session.memory_active)
        assert ui.session.state == "CONNECTED"
        assert not ui.tasks[0].done()
        assert ui.session.buffer == "abc"
        assert transport.written == b""
        pipe.send_text("\r")
        await eventually(lambda: transport.written == b"abc")


@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_terminal_exit_during_memory_does_not_reconnect(monkeypatch, cleanup_failure):
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        tool = GatedMemoryTool()
        if cleanup_failure:

            def fail_discard(request):
                raise OSError("snapshot cleanup denied")

            monkeypatch.setattr(tool, "discard", fail_discard)
        ui.session.memory = tool
        pipe.send_text(":mget DMEM output.mif\r")
        await asyncio.wait_for(tool.started.wait(), 2)
        assert not transport.connected
        ui.app.exit(result=0)
        await eventually(lambda: ui.session.closed and all(task.done() for task in ui.tasks))
        assert ui.tasks[0].cancelled()
        if cleanup_failure:
            assert "snapshot cleanup denied" in ui.session.last_error
        assert not transport.connected
        assert not tool.busy


def test_render_rx_escapes_all_unsafe_bytes_and_hex_preserves_every_byte():
    data = bytes(range(256))
    text = render_rx(data, "text")
    assert "\x1b" not in text
    assert "\x00" not in text
    assert "\\x1B" in text and "\\x80" in text and "\\xFF" in text
    assert "\t\n" in text and "\r" in text
    assert bytes.fromhex(render_rx(data, "hex")) == data
    assert render_rx(b"Hello\r\n\t!", "text") == "Hello\r\n\t!"
    assert render_rx(b"\x1b[2J\x07", "text") == "\\x1B[2J\\x07"


def rx_rows(output):
    return re.findall(r"\[RX\] ?([^\r\n]*)", output.text)


def test_rx_lines_are_independent_of_read_boundaries():
    stream = b"Hello, world\r\nsecond\rthird\n\nlast\r\n"
    expected = [b"Hello, world", b"second", b"third", b"", b"last"]
    whole = RxLines()
    assert whole.feed(stream) == expected and not whole.pending
    for first in range(len(stream) + 1):
        for second in range(first, len(stream) + 1):
            lines = RxLines()
            chunks = (stream[:first], stream[first:second], stream[second:])
            assert [line for chunk in chunks for line in lines.feed(chunk)] == expected
            assert not lines.pending and lines.flush() == []


def test_rx_lines_keep_and_release_an_unterminated_tail(monkeypatch):
    lines = RxLines()
    assert lines.feed(b"Hel") == [] and lines.feed(b"lo") == []
    assert lines.pending
    assert lines.flush() == [b"Hello"]
    assert not lines.pending and lines.flush() == []
    # The terminator of an already shown partial line ends it without an empty line.
    for terminator in (b"\r\n", b"\r", b"\n"):
        assert lines.feed(b"prompt> ") == [] and lines.flush() == [b"prompt> "]
        assert lines.feed(terminator + b"next\n") == [b"next"]
    assert lines.feed(b"shown") == [] and lines.flush() == [b"shown"]
    assert lines.feed(b"\r") == [] and lines.feed(b"\n") == []
    assert lines.feed(b"\n") == [b""]
    monkeypatch.setattr(terminal, "RX_TAIL_LIMIT", 8)
    assert lines.feed(b"1234567") == []
    assert lines.feed(b"89") == [b"123456789"]
    assert lines.feed(b"\nabc\n") == [b"abc"]


async def test_rx_line_split_across_reads_is_one_row(monkeypatch):
    monkeypatch.setattr(terminal, "RX_IDLE_FLUSH_SECONDS", 30)
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        for chunk in (b"Hel", b"lo, wor", b"ld\r", b"\nnext line\r\n"):
            await transport.incoming.put(chunk)
        await eventually(lambda: "next line" in output.text)
        assert rx_rows(output) == ["Hello, world", "next line"]
        assert not ui.rx_lines.pending and ui.rx_timer is None


async def test_rx_tail_is_shown_after_idle_period_without_an_empty_row(monkeypatch):
    monkeypatch.setattr(terminal, "RX_IDLE_FLUSH_SECONDS", 0.02)
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        await transport.incoming.put(b"login: ")
        await eventually(lambda: "[RX] login: " in output.text)
        await transport.incoming.put(b"\r\nwelcome\r\n")
        await eventually(lambda: "welcome" in output.text)
        assert rx_rows(output) == ["login: ", "welcome"]


@pytest.mark.parametrize("trigger", ["notice", "view", "disconnect", "quit"])
async def test_rx_tail_is_flushed_in_order_before_notices_and_state_changes(monkeypatch, trigger):
    monkeypatch.setattr(terminal, "RX_IDLE_FLUSH_SECONDS", 30)
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        await transport.incoming.put(b"partial")
        await eventually(lambda: ui.rx_lines.pending)
        assert "[RX]" not in output.text
        if trigger == "notice":
            ui.session.notify("a notice")
            await eventually(lambda: "a notice" in output.text)
            assert output.text.index("[RX] partial") < output.text.index("[juart] a notice")
        elif trigger == "view":
            pipe.send_text(":view hex\r")
            await eventually(lambda: "[RX] partial" in output.text)
            await transport.incoming.put(b"\r\n")
            await eventually(lambda: "[RX] 0D 0A" in output.text)
            assert rx_rows(output) == ["partial", "0D 0A"]
        elif trigger == "disconnect":
            pipe.send_text(":d\r")
            await eventually(lambda: "[RX] partial" in output.text)
        else:
            pipe.send_text(":q\r")
            # Closing is marked before the release that flushes the tail.
            await eventually(lambda: ui.session.closed and not ui.rx_lines.pending)
        assert not ui.rx_lines.pending and ui.rx_timer is None
    assert output.text.index("[RX] partial") < output.text.index("Discarded 0 pending byte(s).")
    assert rx_rows(output)[0] == "partial"


async def test_actual_direct_sequences_controls_navigation_and_colon_escape():
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        pipe.send_text("a\t\x7f\x04\x1b[D\x1b[3~\x1bOP::\r")
        await eventually(lambda: bytes(transport.written) == b"a\t\x08\x04:\r")
        assert ui.session.buffer == ""
        # Direct mode never exposes the locally typed payload in its editor.
        assert "a" not in "".join(fragment[1] for fragment in ui.editor())
        assert ui.session.context == "TRANSMIT"
        pipe.send_text("\x01")
        await asyncio.sleep(0.02)
        assert bytes(transport.written) == b"a\t\x08\x04:\r"


def rendered_cursor_x(ui):
    # FormattedTextControl caches by the active application's render counter.
    # Inspect the live app, not the test task's unrelated DummyApplication.
    with set_app(ui.app):
        return ui.editor_control.create_content(80, 1).cursor_position.x


async def test_buffer_and_command_have_independent_real_cursors():
    async with running() as (ui, pipe, transport, output):
        pipe.send_text(":buffer\rabc\x1b[DX")
        await eventually(lambda: ui.session.buffer == "abXc")
        assert ui.session.cursor == 3
        await eventually(lambda: rendered_cursor_x(ui) == len("TX> abX"))
        pipe.send_text(":viw\x1b[De\x1b[F hex")
        await eventually(lambda: ui.session.command == "view hex")
        assert ui.session.command_cursor == 8
        assert ui.session.buffer == "abXc" and ui.session.cursor == 3
        await eventually(lambda: rendered_cursor_x(ui) == len(":view hex"))
        assert "[buffer]" in ui.status() and "[COMMAND]" in ui.status()
        pipe.send_text("\r")
        await eventually(lambda: ui.session.view == "hex")
        assert ui.session.context == "TRANSMIT"
        assert ui.session.buffer == "abXc" and ui.session.cursor == 3
        pipe.send_text("\x1b[H\x1b[3~\x1b[F\x7f")
        await eventually(lambda: ui.session.buffer == "bX")
        assert ui.session.cursor == 2
        pipe.send_text("\x1b")
        await eventually(lambda: ui.session.buffer == "")


async def test_unicode_command_editing_uses_display_cells_for_wide_and_combining_text():
    async with running(auto_connect=True) as (ui, pipe, transport, _):
        session = ui.session

        def cursor_at(column):
            info = ui.app.layout.current_window.render_info
            return info is not None and info.cursor_position.x == column

        pipe.send_text(":buffer\rabc\x1b[D:日é한")
        await eventually(lambda: session.command == "日é한")
        assert session.command_cursor == 4
        await eventually(lambda: cursor_at(6))
        pipe.send_text("\x1b[D\x1b[D")
        await eventually(lambda: session.command_cursor == 2)
        await eventually(lambda: cursor_at(4))
        pipe.send_text("\x1b[C\x7f")
        await eventually(lambda: session.command == "日e한")
        assert session.command_cursor == 2
        await eventually(lambda: cursor_at(4))
        pipe.send_text("\x1b[3~")
        await eventually(lambda: session.command == "日e")
        await eventually(lambda: cursor_at(4))
        pipe.send_text("\x1b[H\x1b[C本")
        await eventually(lambda: session.command == "日本e")
        assert session.command_cursor == 2
        await eventually(lambda: cursor_at(5))
        pipe.send_text("\x1b")
        await eventually(lambda: session.context == "TRANSMIT")
        assert (session.buffer, session.cursor) == ("abc", 2)
        assert session.history == ["buffer"] and transport.written == b""


async def test_linefeed_enter_after_cooked_mode_submits_command_and_buffer():
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        pipe.send_text(":buffer\nab\n")
        await eventually(lambda: bytes(transport.written) == b"ab")
        await ui.session.wait_idle()
        assert ui.session.mode == "buffer"
        assert ui.session.buffer == ""


async def test_bracketed_paste_is_atomic_and_honors_colon_rules():
    async with running() as (ui, pipe, transport, output):
        pipe.send_text(":buffer\r\x1b[200~ab::c\tZ\x1b[201~")
        await eventually(lambda: ui.session.buffer == "ab:c\tZ")
        before = (ui.session.buffer, ui.session.cursor)
        pipe.send_text("\x1b[200~unsafe\nline\x1b[201~")
        await eventually(lambda: "Paste rejected" in ui.session.last_error)
        assert (ui.session.buffer, ui.session.cursor) == before
        pipe.send_text("\x1b[200~\x1b[2J\x1b[201~")
        await asyncio.sleep(0.03)
        assert (ui.session.buffer, ui.session.cursor) == before
        assert not transport.written


@pytest.mark.parametrize("mode", ["direct", "buffer"])
@pytest.mark.parametrize("entry", ["typed", "pasted"])
async def test_unicode_uart_input_is_rejected_without_partial_paste(mode, entry):
    async with running(auto_connect=True) as (ui, pipe, transport, _):
        session = ui.session
        if mode == "buffer":
            pipe.send_text(":buffer\rab\x1b[D")
            await eventually(lambda: session.buffer == "ab" and session.cursor == 1)
        before = (session.buffer, session.cursor)
        text = "日本語한글"
        if entry == "pasted":
            # An invalid UART paste must reject its ASCII prefix and suffix too.
            text = f"\x1b[200~prefix{text}suffix\x1b[201~"
        pipe.send_text(text + ":s\r")
        await eventually(lambda: "s" in session.history)
        assert "ASCII" in session.last_error
        assert (session.buffer, session.cursor) == before
        assert session.context == "TRANSMIT" and transport.written == b""
        pipe.send_text("X")
        if mode == "buffer":
            await eventually(lambda: session.buffer == "aXb")
            assert transport.written == b""
        else:
            await eventually(lambda: transport.written == b"X")


async def test_rx_redraw_preserves_editing_and_labels_unsafe_bytes():
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        pipe.send_text(":buffer\rabc\x1b[D")
        await eventually(lambda: ui.session.buffer == "abc" and ui.session.cursor == 2)
        await transport.incoming.put(b"reply\x1b[2J\x00\r\n")
        await eventually(lambda: "[RX] reply\\x1B[2J\\x00" in output.text)
        assert ui.session.buffer == "abc" and ui.session.cursor == 2
        await eventually(lambda: rendered_cursor_x(ui) == 6)
        pipe.send_text(":view hex\r")
        await eventually(lambda: ui.session.view == "hex")
        await transport.incoming.put(b"\x00\x1b\xff")
        await eventually(lambda: "[RX] 00 1B FF" in output.text)
        assert ui.session.buffer == "abc" and ui.session.cursor == 2


async def test_sending_does_not_block_command_editing_rx_or_status():
    transport = MemoryTransport()
    transport.write_gate = asyncio.Event()
    async with running(auto_connect=True, transport=transport) as (ui, pipe, _, output):
        pipe.send_text(":buffer\rabc\r")
        await asyncio.wait_for(transport.write_started.wait(), 2)
        assert ui.session.sending
        assert "[sending 0/3]" in ui.status()
        pipe.send_text(":s\r")
        await eventually(lambda: "status" in ui.session.history or "s" in ui.session.history)
        assert ui.session.sending
        # The status command executed while the asynchronous write was still blocked.
        assert ui.session.context == "TRANSMIT"
        assert ui.session.buffer == "abc"
        transport.write_gate.set()
        await eventually(lambda: not ui.session.sending)
        assert bytes(transport.written) == b"abc"
        assert ui.session.buffer == ""
        assert "[sending" not in ui.status()


@pytest.mark.parametrize("command,status", [("echo 'a b'", 7), (None, 0)])
async def test_shell_handoff_is_cooked_and_restores_editor(monkeypatch, command, status):
    entered = asyncio.Event()
    release = asyncio.Event()
    observed = []
    monkeypatch.setattr(terminal, "resolve_shell", lambda explicit=None: "/test/sh")

    async def shell_runner(text, executable):
        app = get_app()
        observed.append((text, executable, app._running_in_terminal))
        entered.set()
        await release.wait()
        return status

    monkeypatch.setattr(terminal, "run_shell", shell_runner)
    async with running() as (ui, pipe, transport, output):
        pipe.send_text(":buffer\rabc\x1b[D:!" + (" " + command if command else "") + "\r")
        await asyncio.wait_for(entered.wait(), 2)
        assert ui.session.context == "SHELL"
        assert ui.session.buffer == "abc" and ui.session.cursor == 2
        assert observed == [(command, "/test/sh", True)]
        # A diagnostic arriving during the child must not redraw over its terminal.
        ui.session.notify("queued while shell runs")
        await asyncio.sleep(0.02)
        assert "queued while shell runs" not in output.text
        release.set()
        await eventually(lambda: ui.session.context == "TRANSMIT")
        await eventually(lambda: f"Shell exited with status {status}." in output.text)
        assert not ui.app._running_in_terminal
        assert (ui.session.mode, ui.session.buffer, ui.session.cursor) == ("buffer", "abc", 2)
        assert "queued while shell runs" in output.text


@pytest.mark.parametrize(
    "failure,expected",
    [
        (OSError("cannot execute\x1b[2J"), "Shell failed: cannot execute\\x1B[2J"),
        (KeyboardInterrupt(), "Shell interrupted (status 130)."),
    ],
)
async def test_shell_exception_restores_context_and_editor(monkeypatch, failure, expected):
    monkeypatch.setattr(terminal, "resolve_shell", lambda explicit=None: "/test/sh")

    async def failing_shell(command, executable):
        raise failure

    monkeypatch.setattr(terminal, "run_shell", failing_shell)
    async with running() as (ui, pipe, transport, output):
        pipe.send_text(":buffer\rabc\x1b[D:! fail\r")
        await eventually(lambda: expected in output.text)
        assert ui.session.context == "TRANSMIT"
        assert (ui.session.mode, ui.session.buffer, ui.session.cursor) == ("buffer", "abc", 2)
        assert not ui.app._running_in_terminal
        pipe.send_text("X")
        await eventually(lambda: ui.session.buffer == "abXc")


async def test_cancellation_during_shell_stops_worker_before_application_cleanup(monkeypatch):
    entered = asyncio.Event()
    stopped = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(terminal, "resolve_shell", lambda explicit=None: "/test/sh")

    async def shell_runner(command, executable):
        entered.set()
        try:
            await release.wait()
        finally:
            stopped.set()

    monkeypatch.setattr(terminal, "run_shell", shell_runner)
    session = Session(MemoryTransport())
    previous = (session.notify, session.on_rx, session.on_change)
    with create_pipe_input() as pipe:
        ui = _Terminal(
            session, shell=None, input=pipe, output=RecordingOutput(), auto_connect=False
        )
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: bool(ui.tasks))
            pipe.send_text(":! wait\r")
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=1)
            assert task in done, "Application cleanup waited for the uncancelled shell worker"
            with pytest.raises(asyncio.CancelledError):
                await task
            assert stopped.is_set()
            assert all(worker.done() for worker in ui.tasks)
            assert not ui.app._running_in_terminal
            assert session.closed and session.context == "TRANSMIT"
            assert (session.notify, session.on_rx, session.on_change) == previous
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()


async def test_failed_batched_output_is_retried_during_final_flush(monkeypatch):
    failure = BrokenPipeError("second message failed")
    printed = []
    attempted = False
    original = _Terminal.print_message

    def print_message(self, label, text):
        nonlocal attempted
        if text == "second" and not attempted:
            attempted = True
            raise failure
        original(self, label, text)
        printed.append(text)

    monkeypatch.setattr(_Terminal, "print_message", print_message)
    session = Session(MemoryTransport())
    with create_pipe_input() as pipe:
        ui = _Terminal(
            session, shell=None, input=pipe, output=RecordingOutput(), auto_connect=False
        )
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: bool(ui.tasks))
            for text in ("first", "second", "third"):
                ui.notify(text)
            with pytest.raises(BrokenPipeError) as raised:
                await asyncio.wait_for(task, 3)
            assert raised.value is failure
            assert [text for text in printed if text in {"first", "second", "third"}] == [
                "first",
                "second",
                "third",
            ]
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()


async def test_connected_shell_request_does_not_spawn(monkeypatch):
    calls = []

    async def unexpected_shell(command, executable):
        calls.append(command)
        return 0

    monkeypatch.setattr(terminal, "run_shell", unexpected_shell)
    async with running(auto_connect=True) as (ui, pipe, transport, output):
        pipe.send_text(":! unsafe\r")
        await eventually(lambda: ":d" in ui.session.last_error)
        assert calls == []
        assert ui.session.context == "TRANSMIT"
        assert ui.session.state == "CONNECTED"


async def test_startup_failure_remains_usable_then_quit_releases():
    transport = MemoryTransport()
    transport.connect_error = OSError("missing cable\x1b[2J")
    async with running(auto_connect=True, transport=transport) as (ui, pipe, _, output):
        assert ui.session.state == "DISCONNECTED"
        await eventually(lambda: "missing cable\\x1B[2J" in output.text)
        pipe.send_text(":buffer\rretained")
        await eventually(lambda: ui.session.buffer == "retained")
        pipe.send_text(":q\r")
        await eventually(lambda: ui.session.closed)
    assert not transport.connected
    assert "8" in output.text and "Discard" in output.text


@pytest.mark.parametrize(
    "exit_method,fail_release", [("eof", False), ("quit", True), ("eof", True)]
)
async def test_public_exit_status_shutdown_and_hook_restoration(exit_method, fail_release):
    transport = MemoryTransport()
    if fail_release:
        transport.close_error = OSError("release failed")
    session = Session(transport)
    notices = []
    session.notify = notices.append
    previous_notify = session.notify
    output = RecordingOutput()
    with create_pipe_input() as pipe:
        task = asyncio.create_task(
            run_terminal(session, input=pipe, output=output, auto_connect=fail_release)
        )
        await eventually(lambda: session.notify != previous_notify)
        if fail_release:
            await eventually(lambda: session.state == "CONNECTED")
        pipe.send_text(":buffer\rabc")
        await eventually(lambda: session.buffer == "abc")
        if exit_method == "eof":
            pipe.close()
        else:
            pipe.send_text(":q\r")
        assert await asyncio.wait_for(task, 3) == int(fail_release)
    assert session.state == ("ERROR" if fail_release else "DISCONNECTED")
    assert session.closed
    assert session.buffer == ""
    assert session.notify is previous_notify
    assert session.on_rx is None and session.on_change is None
    assert "3" in output.text and "Discard" in output.text


@pytest.mark.parametrize(
    "fail_application,fail_final_render", [(False, False), (False, True), (True, True)]
)
async def test_failed_print_worker_releases_resources_and_restores_hooks(
    monkeypatch, tmp_path, fail_application, fail_final_render
):
    transport = MemoryTransport()
    logger = JsonLogger()
    await logger.start(tmp_path / "worker-failure.jsonl")
    notices, received = [], []
    session = Session(
        transport,
        logger=logger,
        notify=notices.append,
        on_rx=received.append,
        on_change=lambda: None,
    )
    previous = (session.notify, session.on_rx, session.on_change)
    application_failure = OSError("application output failed")
    worker_failure = BrokenPipeError("output pipe closed")
    final_failure = OSError("final output unavailable")
    original_print = terminal.print_formatted_text
    attempts = 0

    def failing_print(text, **kwargs):
        nonlocal attempts
        if attempts or any("worker output" in fragment[1] for fragment in text):
            attempts += 1
            if attempts == 1:
                raise worker_failure
            if fail_final_render:
                raise final_failure
        return original_print(text, **kwargs)

    monkeypatch.setattr(terminal, "print_formatted_text", failing_print)
    with create_pipe_input() as pipe:
        ui = _Terminal(session, shell=None, input=pipe, output=RecordingOutput(), auto_connect=True)
        if fail_application:
            original_run = ui.app.run_async

            async def failing_run(**kwargs):
                try:
                    return await original_run(**kwargs)
                except BrokenPipeError as exc:
                    assert exc is worker_failure
                    raise application_failure from exc

            monkeypatch.setattr(ui.app, "run_async", failing_run)
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: session.state == "CONNECTED")
            session.notify("worker output")
            # Keep input open: a fatal worker failure must exit without EOF or a key.
            expected_failure = application_failure if fail_application else worker_failure
            with pytest.raises(type(expected_failure)) as raised:
                await asyncio.wait_for(task, 3)
            assert raised.value is expected_failure
            assert ui.tasks[1].exception() is worker_failure
            assert attempts >= 2
            if fail_application:
                assert any("output pipe closed" in note for note in expected_failure.__notes__)
            if fail_final_render:
                assert any(
                    "final output unavailable" in note for note in expected_failure.__notes__
                )
            assert session.closed and session.state == "DISCONNECTED"
            assert transport.close_calls == 1 and not transport.connected
            assert not logger.active and logger._process is None
            assert (session.notify, session.on_rx, session.on_change) == previous
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
            await logger.stop()


async def test_cancellation_during_worker_join_still_shuts_down(monkeypatch, tmp_path):
    transport = MemoryTransport()
    logger = JsonLogger()
    await logger.start(tmp_path / "join-cancellation.jsonl")
    notices, received = [], []
    session = Session(
        transport,
        logger=logger,
        notify=notices.append,
        on_rx=received.append,
        on_change=lambda: None,
    )
    previous = (session.notify, session.on_rx, session.on_change)
    await session.connect()
    joining = asyncio.Event()
    release = asyncio.Event()

    async def slow_dispatch_cleanup():
        try:
            await asyncio.Event().wait()
        finally:
            joining.set()
            await release.wait()

    with create_pipe_input() as pipe:
        ui = _Terminal(
            session, shell=None, input=pipe, output=RecordingOutput(), auto_connect=False
        )
        monkeypatch.setattr(ui, "dispatch", slow_dispatch_cleanup)
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: bool(ui.tasks))
            pipe.close()
            await asyncio.wait_for(joining.wait(), 3)
            task.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert all(worker.done() for worker in ui.tasks)
            assert session.closed and session.state == "DISCONNECTED"
            assert transport.close_calls == 1 and not transport.connected
            assert not logger.active and logger._process is None
            assert (session.notify, session.on_rx, session.on_change) == previous
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
            await logger.stop()


async def test_final_diagnostic_flush_failure_releases_resources_and_restores_hooks(tmp_path):
    failure = OSError("diagnostic flush failed")

    class FailingOutput(RecordingOutput):
        def flush(self):
            if "Discarded 3 pending byte(s)." in self.text:
                raise failure
            super().flush()

    transport = MemoryTransport()
    logger = JsonLogger()
    await logger.start(tmp_path / "flush-failure.jsonl")
    notices, received = [], []
    session = Session(
        transport,
        logger=logger,
        notify=notices.append,
        on_rx=received.append,
        on_change=lambda: None,
    )
    previous = (session.notify, session.on_rx, session.on_change)
    with create_pipe_input() as pipe:
        task = asyncio.create_task(
            run_terminal(session, input=pipe, output=FailingOutput(), auto_connect=True)
        )
        try:
            await eventually(lambda: session.state == "CONNECTED")
            pipe.send_text(":buffer\rabc")
            await eventually(lambda: session.buffer == "abc")
            pipe.close()
            with pytest.raises(OSError) as raised:
                await asyncio.wait_for(task, 3)
            assert raised.value is failure
            assert session.closed and session.state == "DISCONNECTED"
            assert session.buffer == ""
            assert transport.close_calls == 1 and not transport.connected
            assert not logger.active and logger._process is None
            assert (session.notify, session.on_rx, session.on_change) == previous
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
            await logger.stop()


EXIT_SIGNALS = [
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)
]


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("signum", EXIT_SIGNALS)
async def test_termination_signal_takes_the_quit_path_and_reports_the_signal(
    monkeypatch, tmp_path, signum, fallback
):
    if fallback:
        # Windows event loops have no add_signal_handler/remove_signal_handler.
        loop = asyncio.get_running_loop()
        for name in ("add_signal_handler", "remove_signal_handler"):

            def unavailable(number, *args, supported=getattr(loop, name)):
                if number in EXIT_SIGNALS:
                    raise NotImplementedError
                return supported(number, *args)

            monkeypatch.setattr(loop, name, unavailable)
    original = signal.getsignal(signum)
    transport = MemoryTransport()
    logger = JsonLogger()
    await logger.start(tmp_path / "terminated.jsonl")
    session = Session(transport, logger=logger)
    output = RecordingOutput()
    with create_pipe_input() as pipe:
        task = asyncio.create_task(run_terminal(session, input=pipe, output=output))
        try:
            await eventually(lambda: session.state == "CONNECTED")
            pipe.send_text(":buffer\rabc")
            await eventually(lambda: session.buffer == "abc")
            # Never raise a signal that would end the test run itself.
            assert signal.getsignal(signum) not in (signal.SIG_DFL, original)
            signal.raise_signal(signum)
            assert await asyncio.wait_for(task, 3) == 128 + signum
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
            await logger.stop()
    assert signal.getsignal(signum) is original
    assert session.closed and session.state == "DISCONNECTED"
    assert transport.close_calls == 1 and not transport.connected
    assert not logger.active and logger._process is None
    assert "Discarded 3 pending byte(s)." in output.text


async def test_ignored_termination_signal_stays_ignored():
    signum = EXIT_SIGNALS[0]
    original = signal.signal(signum, signal.SIG_IGN)
    try:
        async with running() as (ui, pipe, transport, output):
            assert signal.getsignal(signum) is signal.SIG_IGN
            signal.raise_signal(signum)
            await asyncio.sleep(0.02)
            assert ui.exit_signal is None and not ui.app.is_done
        assert signal.getsignal(signum) is signal.SIG_IGN
    finally:
        signal.signal(signum, original)


async def test_repeated_termination_signal_does_not_interrupt_release():
    signum = EXIT_SIGNALS[0]
    transport = MemoryTransport()
    closing = asyncio.Event()
    finish = asyncio.Event()
    original_close = transport.close

    async def slow_close():
        closing.set()
        await finish.wait()
        await original_close()

    transport.close = slow_close
    session = Session(transport)
    with create_pipe_input() as pipe:
        task = asyncio.create_task(
            run_terminal(session, input=pipe, output=RecordingOutput(), auto_connect=True)
        )
        try:
            await eventually(lambda: session.state == "CONNECTED")
            assert signal.getsignal(signum) is not signal.SIG_DFL
            signal.raise_signal(signum)
            await asyncio.wait_for(closing.wait(), 3)
            signal.raise_signal(signum)
            await asyncio.sleep(0.02)
            assert not task.done()
            finish.set()
            assert await asyncio.wait_for(task, 3) == 128 + signum
        finally:
            finish.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
    assert transport.close_calls == 1 and not transport.connected


async def test_signal_exit_tolerates_a_closed_terminal(monkeypatch):
    class ClosedOutput(RecordingOutput):
        closed = False

        def flush(self):
            if self.closed:
                raise OSError(5, "Input/output error")
            super().flush()

    signum = EXIT_SIGNALS[0]
    transport = MemoryTransport()
    session = Session(transport)
    output = ClosedOutput()
    with create_pipe_input() as pipe:
        task = asyncio.create_task(
            run_terminal(session, input=pipe, output=output, auto_connect=True)
        )
        try:
            await eventually(lambda: session.state == "CONNECTED")
            assert signal.getsignal(signum) is not signal.SIG_DFL
            output.closed = True
            signal.raise_signal(signum)
            assert await asyncio.wait_for(task, 3) == 128 + signum
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()
    assert session.closed and session.state == "DISCONNECTED"
    assert transport.close_calls == 1 and not transport.connected


async def test_interrupt_still_queued_when_the_shell_exits_does_not_quit(monkeypatch):
    monkeypatch.setattr(terminal, "resolve_shell", lambda explicit=None: "/test/sh")

    async def shell_runner(command, executable):
        # The terminal signals the child and juart together. Under load the
        # child's exit can be observed while juart's own signal is still queued.
        asyncio.get_running_loop().call_soon(get_app().key_processor.send_sigint)
        return 130

    monkeypatch.setattr(terminal, "run_shell", shell_runner)
    async with running() as (ui, pipe, transport, output):
        pipe.send_text(":! interrupted\r")
        await eventually(lambda: "Shell exited with status 130." in output.text)
        await asyncio.sleep(0.02)
        assert not ui.session.closed and not ui.app.is_done
        assert ui.session.context == "TRANSMIT"


@pytest.mark.parametrize("command", ["", " echo ok"])
async def test_unusable_shell_is_reported_at_first_use_and_names_the_option(monkeypatch, command):
    calls = []

    async def unexpected_shell(text, executable):
        calls.append(text)
        return 0

    monkeypatch.setattr(terminal, "run_shell", unexpected_shell)
    session = Session(MemoryTransport())
    output = RecordingOutput()
    with create_pipe_input() as pipe:
        ui = _Terminal(
            session,
            shell="juart-shell-does-not-exist",
            input=pipe,
            output=output,
            auto_connect=False,
        )
        task = asyncio.create_task(ui.run())
        try:
            await eventually(lambda: bool(ui.tasks))
            pipe.send_text(":s\r")
            await eventually(lambda: "shell=not selected" in output.text)
            assert "Shell" not in output.text
            pipe.send_text(f":buffer\rab:!{command}\r")
            await eventually(lambda: "Shell unavailable:" in output.text)
            assert (
                "[juart] Shell unavailable: Shell executable not found: "
                "juart-shell-does-not-exist. Select another with --shell <path>."
            ) in output.text
            assert calls == []
            assert session.context == "TRANSMIT" and session.buffer == "ab"
            pipe.send_text(":q\r")
            assert await asyncio.wait_for(task, 3) == 0
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.shutdown()


async def test_first_screen_shows_a_command_hint_and_the_connected_target():
    class NamedTransport(MemoryTransport):
        def info(self):
            return {"driver": "test", "target": {"cable": "bench", "device": 1, "instance": 0}}

    async with running(auto_connect=True, transport=NamedTransport()) as (ui, pipe, _, output):
        hint = "[juart] Type : to enter a command - :h shows help, :q quits."
        connected = "[juart] Connected: cable bench, device 1, instance 0."
        await eventually(lambda: connected in output.text)
        assert output.text.count(hint) == 1
        assert "Load command macros with --macro-file PATH; :macro list shows them." in output.text
        assert output.text.index(hint) < output.text.index(connected)
        pipe.send_text(":nope\r")
        await eventually(lambda: "[juart] Unknown command: nope." in output.text)
        pipe.send_text(":i\r")
        await eventually(lambda: "[juart] state: CONNECTED" in output.text)
        assert "[juart] driver: test" in output.text and "[juart] cable: bench" in output.text
