"""Session/editor state and bounded, serialized byte transport orchestration."""

import asyncio
import os
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite

from .backends.base import Target, Transport, TransportError
from .commands import (
    MAX_PAYLOAD,
    CommandInvocation,
    CommandResult,
    command_invocation,
    complete_command,
    history_allowed,
    parse_command,
)
from .macros import MacroRegistry, ParameterReference

# Each backend bounds a connect at its connect_timeout, a close at its
# operation_timeout and a read at the timeout it is given, then reports the failure
# in its own words after releasing its worker. The session deadlines only catch a
# driver that does not answer at all, so each one is longer by a margin that lets
# the backend's own message arrive first.
_LIFECYCLE_MARGIN = 1.0
# A backend's release ends with containment steps (a grace period, a kill, a reap)
# whose length does not shrink with its operation_timeout. The session waits at
# least this long for a close, so a release that completes is never reported as
# unconfirmed.
_RELEASE_BOUND = 3.0
_READ_TIMEOUT = 0.5
_READ_MARGIN = 0.25


def _timed_out(operation: str, seconds: float, advice: str) -> TransportError:
    # TimeoutError has no text of its own; say what was waited for and what to do.
    return TransportError(
        f"timed out after {seconds:g} s waiting for the driver to {operation}. {advice}",
        code="timeout",
    )


@dataclass(frozen=True)
class _Submission:
    data: bytes
    kind: str
    completion: asyncio.Future[bool] | None = None


class Session:
    def __init__(
        self,
        transport: Transport,
        target: Target = Target(),
        *,
        logger=None,
        memory=None,
        macros: MacroRegistry | None = None,
        notify: Callable[[str], None] | None = None,
        on_rx: Callable[[bytes], None] | None = None,
        on_change: Callable[[], None] | None = None,
        write_timeout: float = 2.0,
        concurrent_io: bool = False,
    ):
        if not isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError("write_timeout must be finite and positive")
        self.transport = transport
        self.target = target
        self.logger = logger
        self.memory = memory
        self.macros = macros if macros is not None else MacroRegistry()
        self.notify = notify
        self.on_rx = on_rx
        self.on_change = on_change
        self.write_timeout = write_timeout
        self.concurrent_io = concurrent_io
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
        self._memory_task: asyncio.Task | None = None
        self._macro_task: asyncio.Task | None = None
        self._macro_cancel_requested = False
        self._disconnect_requests = 0
        self._transport_failures = 0
        self._memory_needs_close = False
        self._memory_release_failed = False
        self._memory_cancel_requested = False
        self._memory_reconnect = False
        self._queue: deque[_Submission] = deque()
        self._queued_bytes = 0
        self._send_kind: str | None = None
        self._stop_io = False
        self._owns_transport = False
        self._log_reporting = 0
        self._generation = 0
        self._history_position = 0
        self._history_draft = ""
        self._history_draft_cursor = 0

    @property
    def sending(self) -> bool:
        return self._send_task is not None and not self._send_task.done()

    @property
    def memory_active(self) -> bool:
        return self._memory_task is not None and not self._memory_task.done()

    @property
    def macro_active(self) -> bool:
        return self._macro_task is not None and not self._macro_task.done()

    def cancel_macro(self) -> None:
        if self.macro_active:
            self._macro_cancel_requested = True
            self.cancel_memory()
            self._changed()

    async def _join_macro(self, task: asyncio.Task | None = None) -> None:
        task = self._macro_task if task is None else task
        if task is None or task is asyncio.current_task():
            return
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue

    def _outside_macro(self) -> bool:
        return self.macro_active and asyncio.current_task() is not self._macro_task

    @property
    def _memory_owned(self) -> bool:
        return self._memory_release_failed or (self.memory is not None and self.memory.busy)

    def cancel_memory(self) -> None:
        if self.memory_active and not self._memory_cancel_requested:
            self._memory_cancel_requested = True
            self._memory_task.cancel()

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

    @staticmethod
    def _shown(value) -> str:
        return "unavailable" if value is None else str(value)

    def _info_lines(self) -> list[str]:
        """The same leading keys on every driver, then driver-specific metadata."""
        info = self._info()
        fields = {
            "driver": info.get("driver"),
            "cable": self.target.cable,
            "device": self.target.device,
            "instance": self.target.instance,
            "state": self.state,
        }
        pending = [
            (f"metadata.{key}", value)
            for key, value in info.items()
            if key not in {"driver", "target", "cable", "device", "instance"}
        ]
        while pending:
            key, value = pending.pop(0)
            if isinstance(value, dict):
                pending[:0] = [(f"{key}.{name}", item) for name, item in value.items()]
            else:
                fields[key] = value
        return [f"{key}: {self._shown(value)}" for key, value in fields.items()]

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

    def log_error(self, message: str) -> None:
        """Show a diagnostic the logger raised on its own (its ``on_error`` hook)."""
        # A :log command or shutdown in progress reports the same failure itself.
        if not self._log_reporting:
            self._notice(message)

    async def _reported(self, logger_call):
        self._log_reporting += 1
        try:
            return await logger_call
        finally:
            self._log_reporting -= 1

    @staticmethod
    def _log_stopped(report: dict) -> str:
        message = (
            f"Log stopped: last sequence {report.get('last_written', 0)}, "
            f"unwritten {report.get('unwritten', 0)}."
        )
        if report.get("error"):
            message += f" Error: {report['error']}."
        return message

    async def _start_log(self, path: str) -> None:
        path = os.path.expanduser(path)
        if not self.logger.active:
            # Settle a log that failed earlier, outside the window that hides
            # this command's own diagnostics.
            await self.logger.stop()
        await self._reported(self.logger.start(path))
        self._log("state", state=self.state, code="log_started")
        self._notice(f"Logging to {os.path.abspath(path)}.")

    async def _stop_log(self) -> CommandResult:
        if not self.logger.active:
            await self.logger.stop()
            self._notice("Logging is not active.")
            return CommandResult()
        report = await self._reported(self.logger.stop())
        self._notice(self._log_stopped(report))
        return CommandResult(ok=not (report.get("error") or report.get("unwritten")))

    def _state(self, state: str, code: str) -> None:
        self.state = state
        self._log("state", state=state, code=code)
        self._changed()

    def _lifecycle_timeout(self, backend_deadline: float) -> float:
        """The session's deadline for a connect or close the backend bounds itself."""
        return max(backend_deadline, self.write_timeout) + _LIFECYCLE_MARGIN

    async def connect(self) -> None:
        if self._outside_macro():
            self._error("Macro is active; UART connect is locked.")
            return
        if self.memory_active:
            self._error("Memory access is active; UART connect is locked.")
            return
        async with self._lifecycle_lock:
            if self._outside_macro():
                self._error("Macro is active; UART connect is locked.")
                return
            if self.memory_active:
                self._error("Memory access is active; UART connect is locked.")
                return
            generation = self._generation
            await self._connect_unlocked()
            if self._generation != generation:
                # Only for a requested connect: a memory command reports its own restore.
                target = ", ".join(
                    f"{name} {self._shown(getattr(self.target, name))}"
                    for name in ("cable", "device", "instance")
                )
                self._notice(f"Connected: {target}.")

    async def _connect_unlocked(self) -> None:
        if self.closed:
            self._error("Session is closed.")
            return
        if self._memory_owned:
            self._error("Memory release is not confirmed. Use :disconnect before connecting.")
            return
        if self.state == "CONNECTED":
            self._notice("Already connected.")
            return
        if self.state != "DISCONNECTED" or self._owns_transport:
            self._error("Release is not confirmed. Use :disconnect before connecting.")
            return
        # Read before any state changes: a transport without the attribute fails here.
        timeout = self._lifecycle_timeout(self.transport.connect_timeout)
        self._state("CONNECTING", "connect_started")
        self._owns_transport = True
        try:
            async with self._io_lock:
                await asyncio.wait_for(self.transport.connect(self.target), timeout)
            if self.closed:
                await self._release()
                return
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
            if isinstance(error, TimeoutError):
                error = _timed_out(
                    "connect",
                    timeout,
                    "Check the cable and board power, then use :connect.",
                )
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
            # Inside the try so that a transport without the attribute is a failed
            # release. The connect timeout never shortens or lengthens this wait.
            timeout = self._lifecycle_timeout(max(self.transport.operation_timeout, _RELEASE_BOUND))
            async with self._io_lock:
                await asyncio.wait_for(self.transport.close(), timeout)
        except Exception as error:
            retry = "Use :disconnect to retry."
            # The backend's own deadline expires first and reports in its own words;
            # the session deadline only catches a driver that does not answer.
            timed_out = isinstance(error, TimeoutError) or (
                isinstance(error, TransportError) and error.code == "timeout"
            )
            if isinstance(error, TimeoutError):
                error = _timed_out("close", timeout, retry)
            elif timed_out:
                error = f"{error} {retry}"
            self._owns_transport = True
            self._error(f"Release failed; transport ownership is unconfirmed: {error}")
            self._state("ERROR", "timeout" if timed_out else "release_failed")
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
            self._settle(
                submission,
                0,
                False,
                TransportError("Send cancelled.", code="cancelled"),
                queued=True,
            )
        self._queued_bytes = 0
        if direct_discarded:
            self._notice(f"Discarded {direct_discarded} queued direct byte(s).")

    async def _stop_workers(self) -> None:
        self._stop_io = True
        self._cancel_queue()
        if self._rx_task is not None:
            if not self._rx_task.cancelling():
                self._rx_task.cancel()
            # Child cancellation is expected; caller cancellation must propagate.
            # Shield keeps RX cleanup alive for the protected release retry.
            await asyncio.shield(asyncio.gather(self._rx_task, return_exceptions=True))
            self._rx_task = None
        if self._send_task is not None:
            # Do not cancel an in-flight write: its bounded result determines delivery.
            await asyncio.shield(asyncio.gather(self._send_task, return_exceptions=True))
            self._send_task = None

    async def disconnect(self) -> None:
        external = asyncio.current_task() is not self._macro_task
        if external:
            self._disconnect_requests += 1
        macro = self._macro_task if self._outside_macro() else None
        if macro is not None:
            self._memory_reconnect = False
            self.cancel_macro()
        if self.memory_active:
            self._memory_reconnect = False
            self.cancel_memory()
        operation = asyncio.create_task(self._disconnect_after_macro(macro, external))
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await asyncio.shield(operation)
            raise

    async def _disconnect_after_macro(self, macro: asyncio.Task | None, external: bool) -> None:
        try:
            if macro is not None:
                await self._join_macro(macro)
            await self._disconnect()
        finally:
            if external:
                self._disconnect_requests -= 1

    async def _disconnect(self) -> None:
        async with self._lifecycle_lock:
            await self._disconnect_unlocked()
            await self._close_memory_unlocked()

    async def _disconnect_unlocked(self) -> None:
        if self.state == "DISCONNECTED" and not self._owns_transport:
            self._notice("Already disconnected.")
            return
        self._state("DISCONNECTING", "disconnect_started")
        await self._stop_workers()
        await self._release()

    async def _close_memory_unlocked(self) -> bool:
        if self.memory is None:
            return True
        try:
            notice = await self.memory.close()
            if notice:
                self._notice(notice)
            if self.memory.busy:
                raise RuntimeError("memory tool still owns a child process")
        except (Exception, asyncio.CancelledError) as error:
            self._memory_release_failed = True
            detail = str(error) or "cleanup cancelled"
            self._error(f"Memory release failed; ownership is unconfirmed: {detail}")
            self._state("ERROR", "memory_release_failed")
            return False
        self._memory_release_failed = False
        self._memory_needs_close = False
        return True

    async def shutdown(self) -> None:
        # Mark closed before waiting for the transaction's lifecycle lock.
        self.closed = True
        self.cancel_macro()
        self.cancel_memory()
        # A cancelled UI handler must not strand a vendor operation or handle.
        if self._shutdown_task is None or (
            self._shutdown_task.done() and (self._owns_transport or self._memory_owned)
        ):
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
                # A log that already failed or never started was reported then.
                active = self.logger.active
                report = await (
                    self._reported(self.logger.stop()) if active else self.logger.stop()
                )
                if active and (report.get("unwritten") or report.get("error")):
                    self._notice(self._log_stopped(report))
            except Exception as error:
                self._error(f"Log shutdown failed: {error}")
        self._changed()

    async def _execute_memory(self, operation: str, instance: str, filename: str) -> CommandResult:
        try:
            if self.memory is None:
                raise ValueError("Memory commands are unavailable in this session.")
            if self.memory_active or self._memory_owned:
                raise ValueError("Memory tool is busy or release is unconfirmed; use :disconnect.")
            if self.sending:
                raise ValueError("Busy sending; memory access is locked.")
            if self.context == "SHELL" or self.state not in {"DISCONNECTED", "CONNECTED"}:
                raise ValueError("Memory access requires DISCONNECTED or CONNECTED.")
            if self._owns_transport != (self.state == "CONNECTED"):
                raise ValueError("Transport ownership is unconfirmed; use :disconnect.")
            request = self.memory.prepare(operation, instance, filename)
        except Exception as error:
            return self._error(f"Memory preflight failed: {error}")
        self._memory_cancel_requested = False
        self._memory_reconnect = self.state == "CONNECTED"
        task = asyncio.create_task(self._memory_transaction(operation, request, self.target))
        self._memory_task = task
        result = None
        try:
            self._changed()
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            caller_cancelled = asyncio.current_task().cancelling()
            if self._memory_task is task:
                self.cancel_memory()
            # The dispatcher may be cancelled, but it must not abandon cleanup.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            if caller_cancelled:
                raise
            result = self._error("Memory command cancelled; no UART bytes were replayed.")
        finally:
            # A task cancelled before its coroutine starts never reaches transaction cleanup.
            # Disposal failure must not replace cancellation and strand the dispatcher.
            try:
                self.memory.discard(request)
            except Exception as error:
                previous = self.last_error + " " if result is not None and not result.ok else ""
                result = self._error(f"{previous}Memory input cleanup failed: {error}")
            self._changed()
        return result

    async def _memory_transaction(self, operation: str, request, target: Target) -> CommandResult:
        async with self._lifecycle_lock:
            if self.closed:
                return self._error("Session is closed.")
            if self.sending or self._memory_owned:
                return self._error("Memory preflight failed: transport or memory tool is busy.")
            if self.state not in {"CONNECTED", "DISCONNECTED"} or (
                self._owns_transport != (self.state == "CONNECTED")
            ):
                return self._error("Memory preflight failed: transport ownership is unconfirmed.")
            command_error = ""
            self._notice(f"Memory {operation}: releasing UART access; pending bytes retained.")
            try:
                await self._disconnect_unlocked()
                if self.state != "DISCONNECTED" or self._owns_transport:
                    return self._error("Memory command not started: UART release is unconfirmed.")
                self._memory_needs_close = True
                tool = getattr(self.memory, "TOOL_NAME", "memory tool")
                self._notice(f"Memory {operation}: running {tool}.")
                await self.memory.run(request, target, self._notice)
            except asyncio.CancelledError:
                command_error = "Memory command cancelled; no UART bytes were replayed."
            except Exception as error:
                command_error = f"Memory command failed: {error}"
            # Shield finalization from further cancellation. The lock stays held until
            # the child is reaped and any permitted UART restoration has settled.
            cleanup = asyncio.create_task(self._finish_memory(target))
            while True:
                try:
                    restore_error = await asyncio.shield(cleanup)
                    break
                except asyncio.CancelledError:
                    command_error = "Memory command cancelled; no UART bytes were replayed."
                    if cleanup.cancelled():
                        self._memory_release_failed = True
                        self._state("ERROR", "memory_release_failed")
                        restore_error = "Memory cleanup cancelled; ownership is unconfirmed."
                        break
            errors = [message for message in (command_error, restore_error) if message]
            if errors:
                if command_error and operation == "memeset" and self.memory.started:
                    errors.append(
                        "Memory may be partially modified; read back before retrying. No automatic retry."
                    )
                return self._error(" ".join(errors))
            self.last_error = ""
            self._notice(f"Memory {operation}: completed; no UART bytes were replayed.")
            return CommandResult()

    async def _finish_memory(self, target: Target) -> str:
        self.target = target
        if not await self._close_memory_unlocked():
            return self.last_error
        # Cancellation can arrive while the original UART disconnect is settling.
        if self._owns_transport:
            await self._disconnect_unlocked()
        if self.state != "DISCONNECTED":
            return f"UART release failed: {self.last_error or 'ownership is unconfirmed'}"
        if self._memory_reconnect and not self.closed:
            self._notice("Memory access released; restoring the original UART target.")
            await self._connect_unlocked()
            self.target = target
            if self.state != "CONNECTED":
                return f"UART reconnect failed: {self.last_error or 'connection not restored'}"
        else:
            self._notice("Memory access released; UART remains disconnected.")
        return ""

    def _transport_failure(self, error: Exception, generation: int) -> None:
        if generation != self._generation or self._stop_io:
            return
        self._transport_failures += 1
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
        timeout = _READ_TIMEOUT + _READ_MARGIN
        try:
            while not self._stop_io and generation == self._generation:
                if self.concurrent_io:
                    data = await asyncio.wait_for(self.transport.read(4096, _READ_TIMEOUT), timeout)
                else:
                    async with self._io_lock:
                        if self._stop_io or generation != self._generation:
                            return
                        data = await asyncio.wait_for(
                            self.transport.read(4096, _READ_TIMEOUT), timeout
                        )
                if self._stop_io or generation != self._generation:
                    return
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
            if isinstance(error, TimeoutError):
                error = _timed_out(
                    "read",
                    timeout,
                    "Check the cable and board power, then use :connect.",
                )
            self._transport_failure(error, generation)

    def _submit(
        self, data: bytes, kind: str, completion: asyncio.Future[bool] | None = None
    ) -> CommandResult:
        if self._outside_macro():
            return self._error("Macro is active; UART submissions are locked.")
        if self.closed:
            return self._error("Session is closed.")
        if self.memory_active or self._memory_owned:
            return self._error("Memory access owns the device; UART submissions are locked.")
        if self.state != "CONNECTED" or self._stop_io:
            return self._error("Not connected. Use :connect; input was not transmitted.")
        if self.sending and (kind != "direct" or self._send_kind != "direct"):
            return self._error("Busy sending; payload editing and submissions are locked.")
        if self._queued_bytes + len(data) > MAX_PAYLOAD + 1:
            return self._error("Transmit queue is full; input was not transmitted.")
        if (
            kind == "direct"
            and completion is None
            and self._queue
            and self._queue[-1].kind == "direct"
            and self._queue[-1].completion is None
            and len(self._queue[-1].data) + len(data) <= 256
        ):
            previous = self._queue.pop()
            self._queue.append(_Submission(previous.data + data, kind))
        else:
            self._queue.append(_Submission(data, kind, completion))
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
        self,
        submission: _Submission,
        accepted: int,
        uncertain: bool,
        error: Exception | None,
        *,
        queued: bool = False,
    ) -> None:
        requested = len(submission.data)
        if submission.completion is not None and not submission.completion.done():
            submission.completion.set_result(
                error is None and not uncertain and accepted == requested
            )
        self._log("send_result", requested=requested, accepted=accepted, uncertain=uncertain)
        if queued and submission.kind == "direct":
            return  # Queued direct cancellations retain their aggregate diagnostic.
        if submission.kind == "buffer" and (error is None or accepted or uncertain):
            self.buffer = ""
            self.cursor = 0
        if error is None:
            self._changed()
            return
        self.last_error = (
            f"Send stopped: accepted {accepted}/{requested}, uncertain={uncertain}: {error}"
        )
        if accepted or uncertain:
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
        if self.memory_active:
            progress = "memory access active"
        elif self._memory_owned:
            progress = "memory release unconfirmed"
        if self.macro_active:
            progress = "macro active; " + progress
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
        if not parsed.name:
            return CommandResult()
        try:
            invocation = command_invocation(parsed)
        except ValueError as error:
            prefix = (
                "Memory preflight failed: "
                if parsed.name in {"memeset", "memget"}
                else "Log command failed: "
                if parsed.name == "log"
                else ""
            )
            return self._error(prefix + str(error))
        result = await self._dispatch(invocation)
        if result.ok and history_allowed(parsed):
            self.history.append(line.strip().removeprefix(":").lstrip())
            del self.history[:-100]
        self._changed()
        return result

    async def _dispatch(self, invocation: CommandInvocation) -> CommandResult:
        name, args = invocation.name, invocation.args
        if self.closed:
            return self._error("Session is closed.")
        if self._outside_macro() and name not in {"status", "info", "help", "disconnect", "quit"}:
            return self._error("Macro is active; commands are locked.")
        result = CommandResult()
        if self.memory_active and name not in {"status", "info", "help", "disconnect", "quit"}:
            return self._error("Memory access is active; commands are locked.")
        if name == "macro":
            return await self._execute_macro(args)
        if name in {"memeset", "memget"}:
            result = await self._execute_memory(name, *args)
        elif name in {"direct", "buffer"}:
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
            self._notice("\n".join(self._info_lines()))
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
                "  :mset / :memset <instance> <file>\n"
                "                       Write a .mif/.hex file into a memory instance.\n"
                "  :mget / :memget <instance> <file>\n"
                "                       Read a memory instance into a new .mif/.hex file.\n"
                "  :log start <path>    Create a new JSONL log; quote paths with spaces.\n"
                "  :log stop            Flush and close the log.\n"
                "  :macro list          List explicitly loaded macro names.\n"
                "  :macro show NAME     Show a macro definition and parameters.\n"
                "  :macro run NAME [ARG ...]\n"
                "                       Run validated steps sequentially, without retries.\n"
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
                "  Ctrl+C cancels a macro or memory access; otherwise quits outside the child shell.\n"
                "  Macro cancellation waits active work and cleanup; completed effects remain.\n"
                "  Load macros once at startup with --macro-file PATH; no automatic execution.\n"
                "  Keys and paste during a macro are discarded, except Ctrl+C cancellation.\n"
                "\n"
                "Status and shell\n"
                "  Indicators: connection, mode, pending bytes, macro/memory/send progress, view/log.\n"
                "  Shell requires :d first; return from the shell to resume editing.\n"
                "  Memory access retains pending bytes and restores only an originally connected UART.\n"
                f"  Selected shell: {self.shell or 'not selected'}."
            )
        elif name == "!":
            if self._memory_owned:
                return self._error(
                    "Shell requires confirmed memory release; use :disconnect first."
                )
            if self.state != "DISCONNECTED" or self._owns_transport:
                return self._error(f"Shell requires DISCONNECTED (now {self.state}); use :d first.")
            result = CommandResult(shell_requested=True, shell_command=args[0] if args else None)
        elif name == "hex":
            if self.buffer:
                return self._error("HEX requires an empty pending text buffer.")
            completion = (
                asyncio.get_running_loop().create_future()
                if asyncio.current_task() is self._macro_task
                else None
            )
            result = self._submit(invocation.payload, "hex", completion)
            if result.ok and completion is not None:
                delivered = await asyncio.shield(completion)
                # The receipt proves delivery; idle only joins sender/failure cleanup.
                await self.wait_idle()
                result = CommandResult(ok=delivered)
        elif name == "view":
            self.view = args[0]
        elif name == "log":
            try:
                action = args[0]
                path = args[1] if len(args) == 2 else None
                if self.logger is None:
                    return self._error("Logging is unavailable.")
                if action == "start":
                    await self._start_log(path)
                else:
                    result = await self._stop_log()
            except (OSError, ValueError) as error:
                return self._error(f"Log command failed: {error}")
        self._changed()
        return result

    async def _execute_macro(self, args: tuple[str, ...]) -> CommandResult:
        action = args[0]
        if action == "list":
            self._notice(
                "Macros: " + ", ".join(self.macros.names)
                if self.macros.names
                else "No macros loaded; use --macro-file PATH."
            )
            return CommandResult()
        definition = self.macros.get(args[1])
        if definition is None:
            return self._error("Macro not found; select definitions with --macro-file PATH.")
        if action == "show":
            parameters = ", ".join(definition.parameters) or "none"
            lines = [f"Macro {definition.name}; parameters: {parameters}"]
            for index, step in enumerate(definition.steps, 1):
                shown = [
                    f"{{param={arg.name}}}" if isinstance(arg, ParameterReference) else repr(arg)
                    for arg in step.args
                ]
                lines.append(f"  {index}. {step.command} {', '.join(shown)}")
            self._notice("\n".join(lines))
            return CommandResult()
        if (
            self.macro_active
            or self._disconnect_requests
            or self.memory_active
            or self.sending
            or self.context == "SHELL"
        ):
            return self._error("Macro cannot start while another operation is active.")
        if (
            self.state not in {"CONNECTED", "DISCONNECTED"}
            or self._memory_owned
            or (self._owns_transport != (self.state == "CONNECTED"))
        ):
            return self._error("Macro requires confirmed CONNECTED or DISCONNECTED ownership.")
        try:
            invocations = definition.bind(args[2:])
        except ValueError as error:
            return self._error(str(error))
        self._macro_cancel_requested = False
        task = asyncio.create_task(
            self._run_macro(definition.name, invocations, self._transport_failures)
        )
        self._macro_task = task
        self._changed()
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if self._macro_task is task:
                self.cancel_macro()
            await self._join_macro(task)
            raise
        finally:
            self._changed()

    async def _run_macro(
        self, name: str, invocations: tuple[CommandInvocation, ...], failures: int
    ) -> CommandResult:
        index = 1
        command = invocations[0].name
        try:
            for index, invocation in enumerate(invocations, 1):
                command = invocation.name
                await asyncio.sleep(0)
                if self.closed or self._macro_cancel_requested:
                    return self._error(
                        f"Macro {name} stopped at step {index} ({command}): cancelled."
                    )
                if self._transport_failures != failures:
                    await self.wait_idle()
                    return self._error(
                        f"Macro {name} stopped at step {index} ({command}): transport failure."
                    )
                self._notice(f"Macro {name}: step {index}/{len(invocations)} ({command}).")
                result = await self._dispatch(invocation)
                await asyncio.sleep(0)
                if self._transport_failures != failures:
                    await self.wait_idle()
                    return self._error(
                        f"Macro {name} stopped at step {index} ({command}): transport failure."
                    )
                if not result.ok or self.closed or self._macro_cancel_requested:
                    reason = (
                        "cancelled"
                        if self.closed or self._macro_cancel_requested
                        else "command failed: " + self.last_error
                    )
                    return self._error(
                        f"Macro {name} stopped at step {index} ({command}): {reason}."
                    )
            self._notice(f"Macro {name}: completed.")
            return CommandResult()
        except Exception as error:
            return self._error(
                f"Macro {name} stopped at step {index} ({command}): unexpected failure: {error}"
            )
        finally:
            asyncio.get_running_loop().call_soon(self._changed)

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
        if self.macro_active:
            if name == "ctrl-c":
                self.cancel_macro()
                return CommandResult()
            return self._error("Macro is active; input was not applied.")
        if self.context == "SHELL":
            return CommandResult()
        if self.memory_active:
            if name == "ctrl-c":
                self.cancel_memory()
            return self._error("Memory access is active; input was not applied.")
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
            completed, candidates = complete_command(prefix, self.macros.names)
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
            if not name.isprintable():
                return self._error("Only printable characters are accepted in commands.")
            return self._insert_command(name)
        self._changed()
        return CommandResult()

    def _validate_paste(self, text: str) -> str | None:
        # Simulate colon transitions before applying any portion of the paste.
        context = self.context
        command_length = len(self.command)
        buffer_length = len(self.buffer)
        direct_bytes = 0
        for character in text:
            if context == "COMMAND":
                if character != "\t" and not character.isprintable():
                    return (
                        "Paste rejected: use single-line printable characters/Tab "
                        "in commands without CR/LF."
                    )
                if character == ":" and command_length == 0:
                    context = "TRANSMIT"
                else:
                    command_length += 1
                    continue
            elif character == ":":
                context = "COMMAND"
                command_length = 0
                continue
            if character != "\t" and not " " <= character <= "~":
                return "Paste rejected: use single-line printable ASCII/Tab without CR/LF."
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
        if self.macro_active:
            return self._error("Macro is active; paste was not applied.")
        if self.memory_active:
            return self._error("Memory access is active; paste was not applied.")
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
