"""Session/editor state and bounded, serialized byte transport orchestration."""

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from math import isfinite

from .backends.base import Target, Transport, TransportError
from .commands import (
    MAX_PAYLOAD,
    CommandResult,
    complete_command,
    history_allowed,
    parse_command,
    parse_hex,
    parse_log,
)


@dataclass(frozen=True)
class _Submission:
    data: bytes
    kind: str


class Session:
    def __init__(
        self,
        transport: Transport,
        target: Target = Target(),
        *,
        logger=None,
        notify: Callable[[str], None] | None = None,
        on_rx: Callable[[bytes], None] | None = None,
        on_change: Callable[[], None] | None = None,
        write_timeout: float = 2.0,
    ):
        if not isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError("write_timeout must be finite and positive")
        self.transport = transport
        self.target = target
        self.logger = logger
        self.notify = notify
        self.on_rx = on_rx
        self.on_change = on_change
        self.write_timeout = write_timeout
        self.state = "DISCONNECTED"
        self.mode = "direct"
        self.context = "TRANSMIT"
        self.buffer = ""
        self.cursor = 0
        self.command = ""
        self.command_cursor = 0
        self.view = "text"
        self.last_error = ""
        self.history: list[str] = []
        self.closed = False
        self.shell: str | None = None
        self.send_requested = 0
        self.send_accepted = 0
        self._lifecycle_lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._send_task: asyncio.Task | None = None
        self._rx_task: asyncio.Task | None = None
        self._cleanup_task: asyncio.Task | None = None
        self._shutdown_task: asyncio.Task | None = None
        self._queue: deque[_Submission] = deque()
        self._queued_bytes = 0
        self._send_kind: str | None = None
        self._stop_io = False
        self._owns_transport = False
        self._generation = 0
        self._history_position = 0
        self._history_draft = ""
        self._history_draft_cursor = 0

    @property
    def sending(self) -> bool:
        return self._send_task is not None and not self._send_task.done()

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def _notice(self, message: str) -> None:
        if self.notify is not None:
            self.notify(message)
        self._changed()

    def _error(self, message: str) -> CommandResult:
        self.last_error = message
        self._notice(message)
        return CommandResult(ok=False)

    def _info(self) -> dict:
        try:
            return self.transport.info()
        except Exception:
            return {}

    def _log(self, event: str, **fields) -> None:
        if self.logger is None:
            return
        info = self._info()
        self.logger.emit(
            event,
            driver=info.get("driver", "unavailable"),
            target={
                "cable": self.target.cable,
                "device": self.target.device,
                "instance": self.target.instance,
            },
            **fields,
        )

    def _state(self, state: str, code: str) -> None:
        self.state = state
        self._log("state", state=state, code=code)
        self._changed()

    async def connect(self) -> None:
        async with self._lifecycle_lock:
            if self.closed:
                self._error("Session is closed.")
                return
            if self.state == "CONNECTED":
                self._notice("Already connected.")
                return
            if self.state != "DISCONNECTED":
                self._error("Release is not confirmed. Use :disconnect before connecting.")
                return
            self._state("CONNECTING", "connect_started")
            self._owns_transport = True
            try:
                async with self._io_lock:
                    await asyncio.wait_for(
                        self.transport.connect(self.target), max(3.0, self.write_timeout)
                    )
                info = self._info()
                selected = info.get("target", info)
                if isinstance(selected, Target):
                    self.target = selected
                elif isinstance(selected, dict):
                    self.target = Target(
                        cable=selected.get("cable", self.target.cable),
                        device=selected.get("device", self.target.device),
                        instance=selected.get("instance", self.target.instance),
                    )
            except asyncio.CancelledError:
                await self._release()
                raise
            except Exception as error:
                self._error(f"Connection failed: {error}")
                code = error.code if isinstance(error, TransportError) else "connect_failed"
                self._state("ERROR", code)
                await self._release()
                return
            self._generation += 1
            self._stop_io = False
            self.last_error = ""
            self._state("CONNECTED", "connected")
            self._rx_task = asyncio.create_task(self._receive(self._generation))

    async def _release(self) -> bool:
        try:
            async with self._io_lock:
                await asyncio.wait_for(self.transport.close(), max(3.0, self.write_timeout))
        except Exception as error:
            self._owns_transport = True
            self._error(f"Release failed; transport ownership is unconfirmed: {error}")
            self._state("ERROR", "release_failed")
            return False
        self._owns_transport = False
        self._state("DISCONNECTED", "released")
        return True

    def _cancel_queue(self) -> None:
        direct_discarded = 0
        while self._queue:
            submission = self._queue.popleft()
            if submission.kind == "direct":
                direct_discarded += len(submission.data)
                self._log(
                    "send_result", requested=len(submission.data), accepted=0, uncertain=False
                )
            else:
                self._settle(
                    submission, 0, False, TransportError("Send cancelled.", code="cancelled")
                )
        self._queued_bytes = 0
        if direct_discarded:
            self._notice(f"Discarded {direct_discarded} queued direct byte(s).")

    async def _stop_workers(self) -> None:
        self._stop_io = True
        self._cancel_queue()
        if self._rx_task is not None:
            self._rx_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._rx_task
            self._rx_task = None
        if self._send_task is not None:
            # Do not cancel an in-flight write: its bounded result determines delivery.
            with suppress(asyncio.CancelledError):
                await asyncio.shield(self._send_task)
            self._send_task = None

    async def disconnect(self) -> None:
        operation = asyncio.create_task(self._disconnect())
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await asyncio.shield(operation)
            raise

    async def _disconnect(self) -> None:
        async with self._lifecycle_lock:
            if self.state == "DISCONNECTED" and not self._owns_transport:
                self._notice("Already disconnected.")
                return
            self._state("DISCONNECTING", "disconnect_started")
            await self._stop_workers()
            await self._release()

    async def shutdown(self) -> None:
        # A cancelled UI handler must not strand a vendor operation or handle.
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown())
        try:
            await asyncio.shield(self._shutdown_task)
        except asyncio.CancelledError:
            await asyncio.shield(self._shutdown_task)
            raise

    async def _shutdown(self) -> None:
        self.closed = True
        await self.disconnect()
        discarded = len(self.buffer)
        self.buffer = ""
        self.cursor = 0
        self.command = ""
        self.command_cursor = 0
        self.context = "TRANSMIT"
        self._notice(f"Discarded {discarded} pending byte(s).")
        if self.logger is not None:
            try:
                report = await self.logger.stop()
                if report.get("unwritten") or report.get("error"):
                    self._notice(
                        f"Log stopped: last sequence {report.get('last_written', 0)}, "
                        f"unwritten {report.get('unwritten', 0)}."
                    )
            except Exception as error:
                self._error(f"Log shutdown failed: {error}")
        self._changed()

    def _transport_failure(self, error: Exception, generation: int) -> None:
        if generation != self._generation or self._stop_io:
            return
        self._error(f"Transport failed: {error}")
        code = error.code if isinstance(error, TransportError) else "io_failed"
        self._state("ERROR", code)
        self._stop_io = True
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._failed_cleanup(generation))

    async def _failed_cleanup(self, generation: int) -> None:
        async with self._lifecycle_lock:
            if generation != self._generation or not self._owns_transport:
                return
            await self._stop_workers()
            await self._release()

    async def _receive(self, generation: int) -> None:
        try:
            while not self._stop_io and generation == self._generation:
                async with self._io_lock:
                    if self._stop_io:
                        return
                    data = await asyncio.wait_for(self.transport.read(4096, 0.5), 0.75)
                if data:
                    self._log("rx", data=data.hex())
                    if self.on_rx is not None:
                        self.on_rx(data)
                    self._changed()
                else:
                    await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._transport_failure(error, generation)

    def _submit(self, data: bytes, kind: str) -> CommandResult:
        if self.closed:
            return self._error("Session is closed.")
        if self.state != "CONNECTED" or self._stop_io:
            return self._error("Not connected. Use :connect; input was not transmitted.")
        if self.sending and (kind != "direct" or self._send_kind != "direct"):
            return self._error("Busy sending; payload editing and submissions are locked.")
        if self._queued_bytes + len(data) > MAX_PAYLOAD + 1:
            return self._error("Transmit queue is full; input was not transmitted.")
        if (
            kind == "direct"
            and self._queue
            and self._queue[-1].kind == "direct"
            and len(self._queue[-1].data) + len(data) <= 256
        ):
            previous = self._queue.pop()
            self._queue.append(_Submission(previous.data + data, kind))
        else:
            self._queue.append(_Submission(data, kind))
        self._queued_bytes += len(data)
        if not self.sending:
            self._send_kind = kind
            self.send_requested = len(data)
            self.send_accepted = 0
            self._send_task = asyncio.create_task(self._send())
        self._changed()
        return CommandResult()

    async def _send(self) -> None:
        generation = self._generation
        try:
            while self._queue and not self._stop_io:
                submission = self._queue.popleft()
                self._queued_bytes -= len(submission.data)
                self._send_kind = submission.kind
                self.send_requested = len(submission.data)
                self.send_accepted = 0
                accepted, uncertain, error = await self._deliver(submission.data)
                self._settle(submission, accepted, uncertain, error)
                if error is not None:
                    self._cancel_queue()
                    if not self._stop_io:
                        self._transport_failure(error, generation)
                    break
        finally:
            self._changed()
            # Invalidate after the task becomes done as well, so the busy badge clears.
            asyncio.get_running_loop().call_soon(self._changed)

    async def _deliver(self, data: bytes) -> tuple[int, bool, Exception | None]:
        accepted = 0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.write_timeout
        in_flight = False
        try:
            while accepted < len(data):
                if self._stop_io:
                    return accepted, False, TransportError("Send cancelled.", code="cancelled")
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return (
                        accepted,
                        False,
                        TransportError("Write made no progress.", code="stalled"),
                    )
                chunk = data[accepted : accepted + 256]
                async with self._io_lock:
                    if self._stop_io:
                        continue
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return (
                            accepted,
                            False,
                            TransportError("Write made no progress.", code="stalled"),
                        )
                    in_flight = True
                    count = await asyncio.wait_for(
                        self.transport.write(chunk, remaining), remaining
                    )
                    in_flight = False
                if (
                    not isinstance(count, int)
                    or isinstance(count, bool)
                    or not 0 <= count <= len(chunk)
                ):
                    raise TransportError(
                        "Driver returned an invalid accepted count.",
                        code="invalid_count",
                        uncertain=True,
                    )
                if count:
                    self._log("tx", data=chunk[:count].hex())
                    accepted += count
                    self.send_accepted = accepted
                    deadline = loop.time() + self.write_timeout
                    self._changed()
                await asyncio.sleep(0 if count else min(0.01, self.write_timeout))
            return accepted, False, None
        except asyncio.CancelledError:
            return (
                accepted,
                in_flight,
                TransportError("Send cancelled.", code="cancelled", uncertain=in_flight),
            )
        except TimeoutError:
            return (
                accepted,
                True,
                TransportError(
                    "Write timed out; delivery is uncertain.", code="write_timeout", uncertain=True
                ),
            )
        except Exception as error:
            uncertain = error.uncertain if isinstance(error, TransportError) else True
            if isinstance(error, TransportError) and in_flight:
                count = error.accepted
                if (
                    isinstance(count, int)
                    and not isinstance(count, bool)
                    and 0 <= count <= len(chunk)
                ):
                    if count:
                        self._log("tx", data=chunk[:count].hex())
                        accepted += count
                        self.send_accepted = accepted
                        self._changed()
                else:
                    error = TransportError(
                        "Driver returned an invalid failure accepted count.",
                        code="invalid_count",
                        uncertain=True,
                    )
                    uncertain = True
            return accepted, uncertain, error

    def _settle(
        self, submission: _Submission, accepted: int, uncertain: bool, error: Exception | None
    ) -> None:
        requested = len(submission.data)
        self._log("send_result", requested=requested, accepted=accepted, uncertain=uncertain)
        if error is None:
            if submission.kind == "buffer":
                self.buffer = ""
                self.cursor = 0
            self._changed()
            return
        self.last_error = (
            f"Send stopped: accepted {accepted}/{requested}, uncertain={uncertain}: {error}"
        )
        if accepted or uncertain:
            if submission.kind == "buffer":
                self.buffer = ""
                self.cursor = 0
            snapshot = (
                submission.data.hex(" ")
                if submission.kind == "hex"
                else repr(submission.data.decode("ascii"))
            )
            self._notice(
                f"Send stopped: accepted {accepted}/{requested}, uncertain={uncertain}. "
                f"Snapshot: {snapshot}. Re-enter deliberately; no automatic replay."
            )
        elif submission.kind == "hex":
            self._notice(
                f"Send stopped: accepted 0/{requested}, uncertain=False. "
                f"Retry explicitly: :hex {submission.data.hex(' ')}"
            )
        else:
            self._notice(
                f"Send stopped: accepted 0/{requested}, uncertain=False; "
                + (
                    "buffer retained for explicit retry."
                    if submission.kind == "buffer"
                    else "queued direct input discarded."
                )
            )

    async def wait_idle(self) -> None:
        while True:
            sender = self._send_task
            cleanup = self._cleanup_task
            if sender is not None and not sender.done():
                await asyncio.shield(sender)
            if cleanup is not None and not cleanup.done():
                await asyncio.shield(cleanup)
            if not self.sending and (self._cleanup_task is None or self._cleanup_task.done()):
                return

    def status(self) -> str:
        logging = "on" if self.logger is not None and self.logger.active else "off"
        progress = f"sending {self.send_accepted}/{self.send_requested}" if self.sending else "idle"
        return (
            f"[{self.state.lower()}] [{self.mode}] [{self.context.lower()}] "
            f"pending={len(self.buffer)}/{MAX_PAYLOAD} [{progress}] "
            f"view={self.view} log={logging} shell={self.shell or 'not selected'} "
            f"last_error={self.last_error or 'none'}"
        )

    async def execute(self, line: str) -> CommandResult:
        if self.closed:
            return self._error("Session is closed.")
        try:
            parsed = parse_command(line)
        except ValueError as error:
            return self._error(str(error))
        name = parsed.name
        if not name:
            return CommandResult()
        result = CommandResult()
        if name in {"direct", "buffer"}:
            if self.sending:
                return self._error("Busy sending; mode changes are locked.")
            if name == "direct" and self.buffer:
                return self._error("Buffer is not empty. Send with Enter or clear with Esc.")
            self.mode = name
        elif name == "connect":
            await self.connect()
            result = CommandResult(ok=self.state == "CONNECTED")
        elif name == "disconnect":
            await self.disconnect()
            result = CommandResult(ok=self.state == "DISCONNECTED")
        elif name == "reconnect":
            await self.disconnect()
            if self.state == "DISCONNECTED":
                await self.connect()
            result = CommandResult(ok=self.state == "CONNECTED")
        elif name == "quit":
            await self.shutdown()
            result = CommandResult(ok=self.state == "DISCONNECTED", exit_requested=True)
        elif name == "status":
            self._notice(self.status())
        elif name == "info":
            info = self._info()
            metadata = {
                key: value
                for key, value in info.items()
                if key not in {"driver", "target", "cable", "device", "instance"}
            }
            fields = {
                "driver": info.get("driver", "unavailable"),
                "cable": self.target.cable,
                "device": self.target.device,
                "instance": self.target.instance,
                "state": self.state,
                "metadata": metadata or "unavailable",
            }
            self._notice(
                " ".join(
                    f"{key}={value if value is not None else 'unavailable'}"
                    for key, value in fields.items()
                )
            )
        elif name == "help":
            self._notice(
                "Commands\n"
                "  :direct              Send each key immediately.\n"
                "  :buffer              Edit bytes before sending with Enter.\n"
                "  :c / :connect        Connect to the selected UART.\n"
                "  :d / :disconnect     Release the UART; keep pending input.\n"
                "  :r / :reconnect      Disconnect, then connect again.\n"
                "  :s / :status         Show connection, mode and pending input.\n"
                "  :i / :info           Show driver and target details.\n"
                "  :h / :help           Show this help.\n"
                "  :q / :quit           Release resources and exit.\n"
                "  :hex <pairs>         Send exact bytes, e.g. :hex 61 62 63.\n"
                "  :view text|hex       Select receive display format.\n"
                "  :log start <path>    Create a new JSONL log; quote paths with spaces.\n"
                "  :log stop            Flush and close the log.\n"
                "  :! [shell command]   Run a command, or open an interactive shell.\n"
                "  ::                   Send/insert a literal colon.\n"
                "\n"
                "Input and editing\n"
                "  : opens command input in either transmission mode.\n"
                "  Direct: Enter sends CR (0D); Tab sends 09; Backspace sends 08.\n"
                "  Buffer: ASCII/Tab; arrows/Home/End move; Backspace/Delete edit.\n"
                "  Buffer Enter sends only edited bytes; empty Enter sends nothing.\n"
                "  Buffer Esc clears input. Use :hex 0d for an explicit CR.\n"
                "  Command: Enter executes; Tab completes; Up/Down browse history.\n"
                "  Command Esc cancels and restores pending transmission input.\n"
                "  Ctrl+D sends 04 in direct; ignored in buffer/command.\n"
                "  Ctrl+C quits outside the child shell.\n"
                "\n"
                "Status and shell\n"
                "  Indicators: connection, mode, pending bytes, sending progress, view/log.\n"
                "  Shell requires :d first; return from the shell to resume editing.\n"
                f"  Selected shell: {self.shell or 'not selected'}."
            )
        elif name == "!":
            if self.state != "DISCONNECTED" or self._owns_transport:
                return self._error(f"Shell requires DISCONNECTED (now {self.state}); use :d first.")
            result = CommandResult(shell_requested=True, shell_command=parsed.argument or None)
        elif name == "hex":
            try:
                payload = parse_hex(parsed.argument)
            except ValueError as error:
                return self._error(str(error))
            if self.buffer:
                return self._error("HEX requires an empty pending text buffer.")
            result = self._submit(payload, "hex")
        elif name == "view":
            if parsed.argument not in {"text", "hex"}:
                return self._error("Use :view text or :view hex.")
            self.view = parsed.argument
        elif name == "log":
            try:
                action, path = parse_log(parsed.argument)
                if self.logger is None:
                    return self._error("Logging is unavailable.")
                if action == "start":
                    await self.logger.start(path)
                    self._log("state", state=self.state, code="log_started")
                else:
                    report = await self.logger.stop()
                    self._notice(
                        f"Log stopped: last sequence {report.get('last_written', 0)}, "
                        f"unwritten {report.get('unwritten', 0)}."
                    )
                    if report.get("error") or report.get("unwritten"):
                        result = CommandResult(ok=False)
            except (OSError, ValueError) as error:
                return self._error(f"Log command failed: {error}")
        if result.ok and history_allowed(parsed):
            self.history.append(line.strip().removeprefix(":").lstrip())
            del self.history[:-100]
        self._changed()
        return result

    def _open_command(self) -> None:
        self.context = "COMMAND"
        self.command = ""
        self.command_cursor = 0
        self._history_position = len(self.history)
        self._history_draft = ""
        self._history_draft_cursor = 0
        self._changed()

    def _insert_command(self, text: str) -> CommandResult:
        self.command = (
            self.command[: self.command_cursor] + text + self.command[self.command_cursor :]
        )
        self.command_cursor += len(text)
        self._changed()
        return CommandResult()

    def _insert_buffer(self, text: str) -> CommandResult:
        if self.sending:
            return self._error("Busy sending; payload editing is locked.")
        if len(self.buffer) + len(text) > MAX_PAYLOAD:
            return self._error("Buffer exceeds 4096 bytes.")
        self.buffer = self.buffer[: self.cursor] + text + self.buffer[self.cursor :]
        self.cursor += len(text)
        self._changed()
        return CommandResult()

    def _literal(self, text: str) -> CommandResult:
        if self.mode == "buffer":
            return self._insert_buffer(text)
        return self._submit(text.encode("ascii"), "direct")

    async def key(self, name: str) -> CommandResult:
        if self.closed:
            return self._error("Session is closed.")
        if self.context == "SHELL":
            return CommandResult()
        if name == "ctrl-c":
            await self.shutdown()
            return CommandResult(exit_requested=True, ok=self.state == "DISCONNECTED")
        if self.context == "COMMAND":
            return await self._command_key(name)
        if name == ":":
            self._open_command()
            return CommandResult()
        if self.mode == "direct":
            special = {"enter": "\r", "tab": "\t", "backspace": "\b", "ctrl-d": "\x04"}
            if name in special:
                return self._literal(special[name])
            if len(name) == 1:
                if not " " <= name <= "~":
                    return self._error("Only printable ASCII is accepted.")
                return self._literal(name)
            return CommandResult()
        editing = {"enter", "escape", "backspace", "delete", "left", "right", "home", "end", "tab"}
        if self.sending and (name in editing or len(name) == 1):
            return self._error("Busy sending; payload editing is locked.")
        if name == "enter":
            if not self.buffer:
                return CommandResult()
            return self._submit(self.buffer.encode("ascii"), "buffer")
        if name == "escape":
            self.buffer = ""
            self.cursor = 0
        elif name == "backspace" and self.cursor:
            self.buffer = self.buffer[: self.cursor - 1] + self.buffer[self.cursor :]
            self.cursor -= 1
        elif name == "delete":
            self.buffer = self.buffer[: self.cursor] + self.buffer[self.cursor + 1 :]
        elif name == "left":
            self.cursor = max(0, self.cursor - 1)
        elif name == "right":
            self.cursor = min(len(self.buffer), self.cursor + 1)
        elif name == "home":
            self.cursor = 0
        elif name == "end":
            self.cursor = len(self.buffer)
        elif name == "tab":
            return self._insert_buffer("\t")
        elif len(name) == 1:
            if not " " <= name <= "~":
                return self._error("Only printable ASCII and Tab are accepted.")
            return self._insert_buffer(name)
        self._changed()
        return CommandResult()

    async def _command_key(self, name: str) -> CommandResult:
        if name == "enter":
            line = self.command
            self.context = "TRANSMIT"
            self.command = ""
            self.command_cursor = 0
            result = await self.execute(line)
            self._changed()
            return result
        if name == "escape":
            self.context = "TRANSMIT"
            self.command = ""
            self.command_cursor = 0
        elif name == ":" and not self.command:
            self.context = "TRANSMIT"
            return self._literal(":")
        elif name == "backspace" and self.command_cursor:
            self.command = (
                self.command[: self.command_cursor - 1] + self.command[self.command_cursor :]
            )
            self.command_cursor -= 1
        elif name == "delete":
            self.command = (
                self.command[: self.command_cursor] + self.command[self.command_cursor + 1 :]
            )
        elif name == "left":
            self.command_cursor = max(0, self.command_cursor - 1)
        elif name == "right":
            self.command_cursor = min(len(self.command), self.command_cursor + 1)
        elif name == "home":
            self.command_cursor = 0
        elif name == "end":
            self.command_cursor = len(self.command)
        elif name in {"up", "down"}:
            if self._history_position == len(self.history):
                self._history_draft = self.command
                self._history_draft_cursor = self.command_cursor
            self._history_position = max(
                0, min(len(self.history), self._history_position + (-1 if name == "up" else 1))
            )
            if self._history_position == len(self.history):
                self.command = self._history_draft
                self.command_cursor = self._history_draft_cursor
            else:
                self.command = self.history[self._history_position]
                self.command_cursor = len(self.command)
        elif name == "tab":
            prefix = self.command[: self.command_cursor]
            completed, candidates = complete_command(prefix)
            if completed != prefix:
                end = self.command_cursor
                while end < len(self.command) and not self.command[end].isspace():
                    end += 1
                suffix = self.command[end:]
                cursor = len(completed)
                if completed.endswith(" ") and suffix[:1].isspace():
                    completed = completed[:-1]
                self.command = completed + suffix
                self.command_cursor = cursor
            if len(candidates) > 1:
                self._notice("Completions: " + " ".join(candidates))
        elif len(name) == 1:
            if not " " <= name <= "~":
                return self._error("Only printable ASCII is accepted in commands.")
            return self._insert_command(name)
        self._changed()
        return CommandResult()

    def _validate_paste(self, text: str) -> str | None:
        if any(character != "\t" and not " " <= character <= "~" for character in text):
            return "Paste rejected: use single-line printable ASCII/Tab without CR/LF."
        # Simulate colon transitions before applying any portion of the paste.
        context = self.context
        command_length = len(self.command)
        buffer_length = len(self.buffer)
        direct_bytes = 0
        for character in text:
            if context == "COMMAND":
                if character == ":" and command_length == 0:
                    context = "TRANSMIT"
                else:
                    command_length += 1
                    continue
            elif character == ":":
                context = "COMMAND"
                command_length = 0
                continue
            if self.mode == "buffer":
                if self.sending:
                    return "Busy sending; paste was not applied."
                buffer_length += 1
                if buffer_length > MAX_PAYLOAD:
                    return "Paste rejected: buffer exceeds 4096 bytes."
            else:
                if self.sending and self._send_kind != "direct":
                    return "Busy sending; paste was not applied."
                direct_bytes += 1
        if direct_bytes + self._queued_bytes > MAX_PAYLOAD + 1:
            return "Paste rejected: transmit queue capacity exceeded."
        return None

    async def paste(self, text: str) -> CommandResult:
        if self.closed:
            return self._error("Session is closed.")
        if self.context == "SHELL":
            return CommandResult()
        error = self._validate_paste(text)
        if error is not None:
            return self._error(error)
        ok = True
        for character in text:
            if character == "\t" and self.context == "COMMAND":
                result = self._insert_command(character)
            else:
                result = await self.key("tab" if character == "\t" else character)
            ok = result.ok and ok
        return CommandResult(ok=ok)
