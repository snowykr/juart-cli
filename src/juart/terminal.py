"""Scrolling prompt_toolkit front end; transport and editor state live in Session."""

from __future__ import annotations

import asyncio
import re
import signal
from typing import TYPE_CHECKING

from prompt_toolkit import Application
from prompt_toolkit.application import in_terminal
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import Output
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.utils import get_cwidth

from juart.shell import resolve_shell, run_shell

if TYPE_CHECKING:
    from juart.commands import CommandResult
    from juart.session import Session


# Requests to end the process: kill, a closed terminal window, console Ctrl+Break.
EXIT_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)
)

# An unterminated tail (a prompt, for example) is shown after this much silence.
RX_IDLE_FLUSH_SECONDS = 0.1
# A device that never ends a line cannot hold back more than this many bytes.
RX_TAIL_LIMIT = 4096


def render_rx(data: bytes, view: str = "text") -> str:
    """Render bytes without allowing device-controlled terminal escape sequences."""
    if view == "hex":
        return " ".join(f"{byte:02X}" for byte in data)
    return "".join(
        chr(byte) if byte in (9, 10, 13) or 32 <= byte <= 126 else f"\\x{byte:02X}" for byte in data
    )


class RxLines:
    """Assemble text-view bytes into display lines, whatever the read boundaries.

    CR, LF and CRLF each end exactly one line, as they do within a single read.
    """

    def __init__(self) -> None:
        self._tail = bytearray()
        # The last byte was CR; a directly following LF belongs to the same break.
        self._after_cr = False
        # The start of the current line was already shown by flush(); the
        # terminator that ends it must not add an empty line.
        self._shown = False

    @property
    def pending(self) -> bool:
        return bool(self._tail)

    def feed(self, data: bytes) -> list[bytes]:
        """Return the lines completed by ``data`` and keep the unterminated rest."""
        if not data:
            return []
        if self._after_cr and data[:1] == b"\n":
            data = data[1:]
        self._after_cr = False
        *lines, tail = re.split(rb"\r\n|\r|\n", bytes(self._tail) + data)
        if lines:
            if self._shown and not lines[0]:
                del lines[0]
            self._shown = False
            self._after_cr = data.endswith(b"\r")
        self._tail = bytearray(tail)
        if len(self._tail) >= RX_TAIL_LIMIT:
            lines.extend(self.flush())
        return lines

    def flush(self) -> list[bytes]:
        """Release the unterminated tail as a line of its own."""
        if not self._tail:
            return []
        line = bytes(self._tail)
        self._tail.clear()
        self._shown = True
        return [line]


def _safe_text(text: str, *, column: int = 0) -> str:
    """Keep diagnostic/editor text on one line, including unknown error strings."""
    parts = []
    for char in text:
        if char == "\t":
            rendered = " " * (8 - column % 8)
        elif char.isprintable():
            rendered = char
        else:
            code = ord(char)
            rendered = f"\\x{code:02X}" if code <= 255 else f"\\u{code:04X}"
        parts.append(rendered)
        column += get_cwidth(rendered)
    return "".join(parts)


class _Terminal:
    """One app instance and its ordered input/output workers."""

    def __init__(
        self,
        session: Session,
        *,
        shell: str | None,
        input: Input | None,
        output: Output | None,
        auto_connect: bool,
    ) -> None:
        self.session = session
        self.shell = shell
        self.auto_connect = auto_connect
        self.input_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.output_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.pending_output: tuple[str, str] | None = None
        self.output_lock = asyncio.Lock()
        self.tasks: list[asyncio.Task] = []
        self.shell_task: asyncio.Task | None = None
        self.shell_executable: str | None = None
        self.return_code = 0
        self.exit_signal: int | None = None
        self.rx_lines = RxLines()
        self.rx_timer: asyncio.TimerHandle | None = None
        self.status_control = FormattedTextControl(self.status)
        self.editor_control = FormattedTextControl(self.editor, focusable=True, show_cursor=True)
        self.app: Application[int] = Application(
            layout=Layout(
                HSplit(
                    [
                        Window(self.status_control, height=1, wrap_lines=False),
                        Window(self.editor_control, wrap_lines=True, dont_extend_height=True),
                    ]
                ),
                focused_element=self.editor_control,
            ),
            key_bindings=self.bindings(),
            full_screen=False,
            mouse_support=False,
            input=input,
            output=output,
        )
        # A lone Esc must cancel promptly rather than waiting for another key.
        self.app.ttimeoutlen = 0.05

    def status(self) -> str:
        session = self.session
        logger = session.logger
        logging = "on" if logger is not None and logger.active else "off"
        pending = len(session.buffer)
        sending = ""
        if session.macro_active:
            sending = " [macro busy; Ctrl+C cancels; input discarded]"
        elif session.memory_active:
            sending = " [memory busy; Ctrl+C cancels; input discarded]"
        elif session.sending:
            sending = f" [sending {session.send_accepted}/{session.send_requested}]"
        return (
            f"[{session.state.lower()}] [{session.mode}] [{session.context}] "
            f"[pending {pending} bytes]{sending} [log {logging}] [view {session.view}]"
        )

    def editor(self) -> FormattedText:
        session = self.session
        if session.context == "COMMAND":
            prefix, text, cursor = ":", session.command, session.command_cursor
        elif session.mode == "buffer":
            prefix, text, cursor = "TX> ", session.buffer, session.cursor
        else:
            prefix, text, cursor = "TX> ", "", 0
        cursor = max(0, min(cursor, len(text)))
        before = _safe_text(text[:cursor], column=len(prefix))
        after = _safe_text(text[cursor:], column=len(prefix) + get_cwidth(before))
        return FormattedText(
            [
                ("", prefix + before),
                ("[SetCursorPosition]", ""),
                # FormattedTextControl needs a real cell at the end position so
                # Window can map the logical cursor to its display column.
                ("", after + " "),
            ]
        )

    def notify(self, text: str) -> None:
        # Received bytes held for line assembly precede the notice they arrived before.
        self.flush_rx()
        # FormattedText is deliberately plain text, never ANSI/HTML.
        lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.output_queue.put_nowait(("juart", "\n".join(_safe_text(line) for line in lines)))
        self.app.invalidate()

    def on_rx(self, data: bytes) -> None:
        if data and self.session.view == "hex":
            # Hex view has no line structure: each read stays one row of byte pairs.
            self.flush_rx()
            self.rx_lines = RxLines()
            self.output_queue.put_nowait(("RX", render_rx(data, "hex")))
        elif data:
            self.queue_rx(self.rx_lines.feed(data))
            self.cancel_rx_timer()
            if self.rx_lines.pending:
                self.rx_timer = asyncio.get_running_loop().call_later(
                    RX_IDLE_FLUSH_SECONDS, self.flush_rx
                )
        self.app.invalidate()

    def queue_rx(self, lines: list[bytes]) -> None:
        if lines:
            self.output_queue.put_nowait(("RX", "\n".join(render_rx(line) for line in lines)))

    def cancel_rx_timer(self) -> None:
        if self.rx_timer is not None:
            self.rx_timer.cancel()
            self.rx_timer = None

    def flush_rx(self) -> None:
        self.cancel_rx_timer()
        if self.rx_lines.pending:
            self.queue_rx(self.rx_lines.flush())
            self.app.invalidate()

    def changed(self) -> None:
        if self.session.view != "text" or self.session.state != "CONNECTED":
            self.flush_rx()
        if self.session.macro_active or self.session.memory_active:
            # Input already queued with the command must not become UART data later.
            cancel = False
            while not self.input_queue.empty():
                operation, value = self.input_queue.get_nowait()
                cancel = cancel or (operation == "key" and value == "ctrl-c")
            # Cancellation can notify another change; drain first to avoid reentry.
            if cancel:
                self.enqueue("key", "ctrl-c")
        self.app.invalidate()

    def enqueue(self, operation: str, value: str) -> None:
        if self.session.macro_active:
            # The dispatcher may be awaiting :macro run; cancellation cannot queue.
            if operation == "key" and value == "ctrl-c":
                self.session.cancel_macro()
            return
        if self.session.memory_active:
            if operation == "key" and value == "ctrl-c":
                self.session.cancel_memory()
            return
        self.input_queue.put_nowait((operation, value))

    def bindings(self) -> KeyBindings:
        bindings = KeyBindings()
        names = {
            "enter": "enter",
            # ICRNL can translate a physical Enter while output/shell handoff is cooked.
            "c-j": "enter",
            "escape": "escape",
            "backspace": "backspace",
            "delete": "delete",
            "left": "left",
            "right": "right",
            "home": "home",
            "end": "end",
            "up": "up",
            "down": "down",
            "tab": "tab",
            "c-c": "ctrl-c",
            "c-d": "ctrl-d",
        }
        for key, name in names.items():

            def handler(event, name=name):
                self.enqueue("key", name)

            bindings.add(key)(handler)

        @bindings.add(Keys.SIGINT)
        def terminal_signal(event):
            # POSIX foreground SIGINT reaches both CLI and child shell. During
            # shell handoff the child handles it; otherwise use normal cleanup.
            if self.session.context != "SHELL":
                self.enqueue("key", "ctrl-c")

        @bindings.add(Keys.BracketedPaste)
        def paste(event):
            self.enqueue("paste", event.data)

        @bindings.add(Keys.Any)
        def literal(event):
            # Unknown terminal/function/control sequences must not become TX bytes.
            key = event.key_sequence[-1].key
            if isinstance(key, str) and not isinstance(key, Keys) and len(key) == 1:
                self.enqueue("key", key)

        return bindings

    def print_message(self, label: str, text: str) -> None:
        # A label on every physical line distinguishes device output from diagnostics.
        # CR is allowed by the RX contract but cannot move over the RX label.
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        print_formatted_text(
            FormattedText([("", "\n".join(f"[{label}] {line}" for line in lines))]),
            output=self.app.output,
        )

    async def print_output(self) -> None:
        while True:
            self.pending_output = await self.output_queue.get()
            async with self.output_lock:
                async with in_terminal():
                    self.print_message(*self.pending_output)
                    self.pending_output = None
                    for _ in range(63):
                        try:
                            self.pending_output = self.output_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        self.print_message(*self.pending_output)
                        self.pending_output = None

    def exit_app(self) -> None:
        # A signal and a quit command can both ask; the first request ends the app.
        if self.app.future is not None and not self.app.future.done():
            self.app.exit(result=self.return_code)

    def terminate(self, signum: int) -> None:
        """End through the same release path as quitting; run() reports the signal."""
        if self.exit_signal is None:
            self.exit_signal = signum
        self.exit_app()

    def watch_exit_signals(self) -> list[tuple[int, object]]:
        """Route termination signals to an orderly shutdown; return what to restore."""
        loop = asyncio.get_running_loop()
        watched: list[tuple[int, object]] = []
        for signum in EXIT_SIGNALS:
            try:
                previous = signal.getsignal(signum)
                if previous is signal.SIG_IGN:
                    # Deliberately ignored by the caller (nohup, for example).
                    continue
                try:
                    loop.add_signal_handler(signum, self.terminate, signum)
                except NotImplementedError:
                    # Windows event loops: the handler runs in the main thread.
                    signal.signal(
                        signum,
                        lambda number, frame: loop.call_soon_threadsafe(self.terminate, number),
                    )
            except (ValueError, RuntimeError, OSError):
                # Signal handlers exist only in the main thread of the main interpreter.
                continue
            watched.append((signum, previous))
        return watched

    def restore_exit_signals(self, watched: list[tuple[int, object]]) -> None:
        loop = asyncio.get_running_loop()
        for signum, previous in watched:
            try:
                loop.remove_signal_handler(signum)
            except NotImplementedError:
                pass
            if previous is not None:
                signal.signal(signum, previous)

    async def handle_result(self, result: CommandResult | None) -> bool:
        if result is None:
            return False
        if result.exit_requested:
            if not result.ok:
                self.return_code = 1
            self.exit_app()
            return True
        if result.shell_requested:
            await self.invoke_shell(result.shell_command)
        return False

    async def invoke_shell(self, command: str | None) -> None:
        session = self.session
        # Session.execute enforces this too; retain the boundary at terminal handoff.
        if session.state != "DISCONNECTED":
            self.notify(f"Shell requires DISCONNECTED (currently {session.state}); use :d.")
            return
        saved = (session.mode, session.buffer, session.cursor)
        session.context = "SHELL"
        self.app.invalidate()
        try:
            if self.shell_executable is None:
                try:
                    self.shell_executable = resolve_shell(self.shell)
                except (OSError, ValueError) as exc:
                    self.notify(f"Shell unavailable: {exc}")
                    return
                session.shell = self.shell_executable
            async with self.output_lock:
                async with in_terminal():
                    if self.app.is_done:
                        return
                    self.shell_task = asyncio.current_task()
                    try:
                        status = await run_shell(command, self.shell_executable)
                        # The Ctrl+C that ended the child signalled juart too. Handle
                        # that queued signal while the context still says SHELL.
                        await asyncio.sleep(0)
                    finally:
                        self.shell_task = None
            self.notify(f"Shell exited with status {status}.")
        except asyncio.CancelledError:
            self.notify("Shell interrupted.")
            raise
        except KeyboardInterrupt:
            self.notify("Shell interrupted (status 130).")
        except Exception as exc:
            self.notify(f"Shell failed: {exc}")
        finally:
            session.mode, session.buffer, session.cursor = saved
            session.context = "TRANSMIT"
            self.app.invalidate()

    async def dispatch(self) -> None:
        while True:
            operation, value = await self.input_queue.get()
            try:
                if operation == "connect":
                    await self.session.connect()
                    result = None
                elif operation == "paste":
                    result = await self.session.paste(value)
                else:
                    result = await self.session.key(value)
                if await self.handle_result(result):
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.notify(f"Input operation failed: {exc}")
            finally:
                self.app.invalidate()

    def worker_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        failure = task.exception()
        if failure is not None and self.app.is_running and not self.app.is_done:
            self.app.exit(exception=failure)

    def cancel_shell(self, future: asyncio.Future) -> None:
        if self.shell_task is not None:
            self.shell_task.cancel()

    def start(self) -> None:
        if self.exit_signal is not None:
            self.exit_app()
        try:
            self.shell_executable = resolve_shell(self.shell)
            self.session.shell = self.shell_executable
        except (OSError, ValueError):
            # Only `:!` needs a shell; it reports the problem when it is used.
            pass
        self.notify("Type : to enter a command - :h shows help, :q quits.")
        if self.session.macros.names:
            self.notify(
                f"Loaded {len(self.session.macros.names)} macro(s). "
                "Use :macro list, :macro show NAME or :macro run NAME [ARG ...]."
            )
        else:
            self.notify("Load command macros with --macro-file PATH; :macro list shows them.")
        if self.auto_connect:
            self.input_queue.put_nowait(("connect", ""))
        self.tasks = [
            asyncio.create_task(self.dispatch()),
            asyncio.create_task(self.print_output()),
        ]
        for task in self.tasks:
            task.add_done_callback(self.worker_done)
        # Stop an active shell before run_async waits for its terminal handoff.
        # Do not cancel workers entering in_terminal() while awaiting cursor reports.
        assert self.app.future is not None
        self.app.future.add_done_callback(self.cancel_shell)

    async def run(self) -> int:
        session = self.session
        previous = (session.notify, session.on_rx, session.on_change)
        session.notify, session.on_rx, session.on_change = (
            self.notify,
            self.on_rx,
            self.changed,
        )
        failures: list[BaseException] = []
        # Watched until release has finished: a repeated signal must not cut it short.
        watched = self.watch_exit_signals()
        try:
            try:
                result = await self.app.run_async(pre_run=self.start)
                self.return_code = max(self.return_code, result)
            except (EOFError, KeyboardInterrupt):
                pass
            except BaseException as exc:
                failures.append(exc)
            try:
                session.closed = True
                for task in self.tasks:
                    task.cancel()
                for task in self.tasks:
                    while True:
                        try:
                            await asyncio.shield(task)
                            break
                        except asyncio.CancelledError as exc:
                            if task.cancelled():
                                break
                            # Cancellation of run() must not interrupt worker cleanup.
                            failures.append(exc)
                        except BaseException as exc:
                            failures.append(exc)
                            break
            finally:
                try:
                    await session.shutdown()
                    if session.state == "ERROR":
                        self.return_code = 1
                except BaseException as exc:
                    self.return_code = 1
                    failures.append(exc)
                finally:
                    try:
                        self.flush_rx()
                        # run_async restored cooked mode; show final discard/close notices.
                        if self.pending_output is not None:
                            self.print_message(*self.pending_output)
                            self.pending_output = None
                        while not self.output_queue.empty():
                            self.print_message(*self.output_queue.get_nowait())
                    except BaseException as exc:
                        failures.append(exc)
        except BaseException as exc:
            failures.append(exc)
        finally:
            self.cancel_rx_timer()
            session.notify, session.on_rx, session.on_change = previous
            self.restore_exit_signals(watched)
        if self.exit_signal is not None:
            # A closed terminal makes every remaining write fail; that is not a new error.
            failures = [failure for failure in failures if not isinstance(failure, OSError)]
        if failures:
            failure = failures[0]
            for extra in failures[1:]:
                if extra is not failure:
                    failure.add_note(f"Additional terminal cleanup failure: {extra!r}")
            raise failure
        if self.exit_signal is not None:
            return 128 + self.exit_signal
        return self.return_code


async def run_terminal(
    session: Session,
    *,
    shell: str | None = None,
    input: Input | None = None,
    output: Output | None = None,
    auto_connect: bool = True,
) -> int:
    """Run the inline CLI and always release session resources, including on EOF."""
    terminal = _Terminal(
        session, shell=shell, input=input, output=output, auto_connect=auto_connect
    )
    return await terminal.run()
