"""Opt-in structured logging with bounded memory and isolated filesystem I/O."""

import asyncio
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path

_WORKER_PATH = Path(__file__).with_name("_log_worker.py")
# Terminal signals (Ctrl+C during a `:!` child, hangup when the window closes)
# go to the foreground process group. The worker must outlive them to record
# the final events, so it starts outside that group. Its lifetime stays bound
# to this process through the stdin pipe: end-of-file ends the worker.
_WORKER_ISOLATION = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    if sys.platform == "win32"
    else {"start_new_session": True}
)
_EVENT_FIELDS = {
    "state": {"state", "code"},
    "tx": {"data"},
    "rx": {"data"},
    "send_result": {"requested", "accepted", "uncertain"},
}


class JsonLogger:
    """A session-scoped sequence counter and an explicitly enabled JSONL sink.

    ``emit`` never waits for a pipe or filesystem. Outstanding records, including
    records already in the child pipe but not acknowledged, count toward the
    queue bound. Only the worker touches the selected path.
    """

    def __init__(
        self,
        *,
        on_error: Callable[[str], None] | None = None,
        max_queue: int = 256,
        shutdown_timeout: float = 2.0,
    ):
        if isinstance(max_queue, bool) or not isinstance(max_queue, int) or max_queue < 1:
            raise ValueError("max_queue must be a positive integer")
        if not math.isfinite(shutdown_timeout) or shutdown_timeout <= 0:
            raise ValueError("shutdown_timeout must be finite and positive")
        self.active = False
        self.last_written = 0
        self.error: str | None = None
        self._on_error = on_error
        self._max_queue = max_queue
        self._timeout = shutdown_timeout
        self._sequence = 0
        self._pending: set[int] = set()
        self._dropped = 0
        self._process = None
        self._queue = None
        self._writer = None
        self._reader = None
        self._cleanup = None
        self._lock = asyncio.Lock()
        self._closed_ack = False
        self._result = {"last_written": 0, "unwritten": 0, "error": None}

    def _fail(self, message: str) -> None:
        self.active = False
        if self.error is None:
            self.error = message
        elif message not in self.error:
            self.error += "; " + message
        if self._on_error is not None:
            try:
                self._on_error(f"{message}; last_written={self.last_written}")
            except Exception:
                # Diagnostics must not make communication unavailable either.
                pass
        if self._process is not None and (self._cleanup is None or self._cleanup.done()):
            self._cleanup = asyncio.create_task(self._cleanup_process(self._process))

    async def _cleanup_process(self, process) -> None:
        async with self._lock:
            if self._process is process:
                await self._stop_locked()

    async def start(self, path: str | Path) -> None:
        """Exclusively create a new log, or raise without disturbing an active log."""
        async with self._lock:
            if self.active:
                raise ValueError("logging is already active")
            if self._process is not None:
                await self._stop_locked()
            if not isinstance(path, (str, Path)) or not str(path) or "\x00" in str(path):
                self.error = None
                self._fail("log startup failed: invalid path")
                self._result = {
                    "last_written": self.last_written,
                    "unwritten": 0,
                    "error": self.error,
                }
                raise ValueError("log path must be a nonempty path without NUL characters")
            self.error = None
            self._pending.clear()
            self._dropped = 0
            self._closed_ack = False
            self._cleanup = None
            self._queue = asyncio.Queue(maxsize=self._max_queue)
            try:
                async with asyncio.timeout(self._timeout):
                    self._process = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-u",
                        str(_WORKER_PATH),
                        str(path),
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        **_WORKER_ISOLATION,
                    )
                    line = await self._process.stdout.readline()
                    if not line:
                        raise OSError("log worker exited before opening the file")
                    reply = json.loads(line)
                    if reply.get("kind") == "startup_error":
                        if reply.get("invalid"):
                            raise ValueError(reply["message"])
                        if reply.get("errno") is None:
                            raise OSError(reply["message"])
                        raise OSError(reply["errno"], reply["message"], str(path))
                    if reply.get("kind") != "ready":
                        raise OSError("invalid log worker startup acknowledgement")
            except (OSError, ValueError, TimeoutError) as exc:
                message = (
                    "log startup timed out"
                    if isinstance(exc, TimeoutError)
                    else f"log startup failed: {exc}"
                )
                self._fail(message)
                await self._dispose()
                self._result = {
                    "last_written": self.last_written,
                    "unwritten": 0,
                    "error": self.error,
                }
                if isinstance(exc, TimeoutError):
                    raise OSError("log startup timed out") from exc
                raise
            except BaseException:
                await self._dispose()
                raise
            self.active = True
            self._writer = asyncio.create_task(self._write_records())
            self._reader = asyncio.create_task(self._read_acks())

    def _record(self, event_type: str, fields: dict) -> dict:
        if event_type not in _EVENT_FIELDS:
            raise ValueError("unsupported log event")
        allowed = _EVENT_FIELDS[event_type] | {"driver", "target"}
        if fields.keys() - allowed:
            raise ValueError("unsupported log fields")
        result = {}
        for key, value in fields.items():
            if key == "target":
                if is_dataclass(value) and not isinstance(value, type):
                    value = asdict(value)
                if not isinstance(value, dict) or value.keys() - {"cable", "device", "instance"}:
                    raise ValueError("invalid log target")
                value = dict(value)
                if value.get("cable") is not None and not isinstance(value["cable"], str):
                    raise ValueError("invalid target cable")
                for name in ("device", "instance"):
                    if value.get(name) is not None and (
                        type(value[name]) is not int or value[name] < 0
                    ):
                        raise ValueError("invalid target index")
            elif key in {"driver", "state", "code"}:
                if not isinstance(value, str):
                    raise ValueError(f"invalid log {key}")
                if (
                    key in {"state", "code"}
                    and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}", value) is None
                ):
                    raise ValueError(f"log {key} must be a structured identifier")
            elif key == "data":
                if (
                    not isinstance(value, str)
                    or len(value) % 2
                    or any(ch not in "0123456789abcdefABCDEF" for ch in value)
                ):
                    raise ValueError("log data must be hex byte pairs")
                value = value.lower()
            elif key in {"requested", "accepted"}:
                if type(value) is not int or value < 0:
                    raise ValueError("log counts must be nonnegative integers")
            elif key == "uncertain" and not isinstance(value, bool):
                raise ValueError("log uncertainty must be boolean")
            result[key] = value
        if "accepted" in result and "requested" in result:
            if result["accepted"] > result["requested"]:
                raise ValueError("accepted count exceeds requested count")
        return result

    def emit(self, event_type: str, **fields) -> None:
        """Accept only structured events; never block or expose caller exceptions."""
        if not self.active:
            return
        try:
            record = self._record(event_type, fields)
        except (ValueError, TypeError) as exc:
            self._fail(f"invalid log record: {exc}")
            return
        self._sequence += 1
        if len(self._pending) >= self._max_queue:
            self._dropped += 1
            self._fail("log queue overflow")
            return
        record.update(
            timestamp=datetime.now(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z"),
            sequence=self._sequence,
            event=event_type,
        )
        self._pending.add(self._sequence)
        self._queue.put_nowait(record)

    async def _write_records(self) -> None:
        try:
            while True:
                record = await self._queue.get()
                message = (
                    {"kind": "stop"} if record is None else {"kind": "record", "record": record}
                )
                self._process.stdin.write(
                    (json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
                )
                await self._process.stdin.drain()
                if record is None:
                    return
        except (OSError, ValueError, RuntimeError) as exc:
            self._fail(f"log pipe write failed: {exc}")

    async def _read_acks(self) -> None:
        try:
            while line := await self._process.stdout.readline():
                message = json.loads(line)
                kind = message.get("kind")
                if kind == "written":
                    sequence = message.get("sequence")
                    if sequence not in self._pending:
                        raise ValueError("invalid log sequence acknowledgement")
                    self._pending.remove(sequence)
                    self.last_written = sequence
                elif kind == "closed":
                    self._closed_ack = True
                elif kind == "error":
                    self._fail(f"log write failed: {message.get('message', 'worker error')}")
                else:
                    raise ValueError("invalid log worker acknowledgement")
            if not self._closed_ack and self.error is None:
                self._fail("log worker exited without closing the file")
        except (OSError, ValueError, TypeError) as exc:
            self._fail(f"log acknowledgement failed: {exc}")

    async def _dispose(self) -> None:
        process = self._process
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        tasks = [task for task in (self._writer, self._reader) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), timeout=0.5)
            except TimeoutError:
                self._fail("log worker could not be reaped before deadline")
        self._process = None
        self._writer = None
        self._reader = None
        self._queue = None

    async def _stop_locked(self) -> dict:
        self.active = False
        if self._process is None:
            return dict(self._result)
        try:
            async with asyncio.timeout(self._timeout):
                await self._queue.put(None)
                await self._writer
                await self._process.wait()
                await self._reader
                if not self._closed_ack and self.error is None:
                    self._fail("log worker did not acknowledge file close")
        except TimeoutError:
            self._fail("log shutdown timed out")
        finally:
            await self._dispose()
            self._result = {
                "last_written": self.last_written,
                "unwritten": len(self._pending) + self._dropped,
                "error": self.error,
            }
        if self._result["unwritten"] and self._on_error is not None:
            try:
                self._on_error(
                    f"log stopped; last_written={self.last_written}; "
                    f"unwritten={self._result['unwritten']}"
                )
            except Exception:
                pass
        return dict(self._result)

    async def stop(self) -> dict:
        """Flush and close within a deadline, killing/reaping a stalled worker."""
        async with self._lock:
            return await self._stop_locked()
