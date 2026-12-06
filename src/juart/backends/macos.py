"""Bounded macOS client for the dedicated first-party Atlantic worker."""

import asyncio
import json
import math
import os
import platform
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from juart._memory_owner import HardwareLease

from ._macos_worker import (
    _HEX,
    CONTROL_LIMIT,
    LINE_LIMIT,
    PARENT_ENV,
    TX_LIMIT,
    VERSION,
    WINDOW,
    decode_frame,
    parse_cable,
    validate_target,
)
from .base import Target, TransportError

# The worker refuses a request whose timeout is longer than this many seconds.
REQUEST_TIMEOUT_LIMIT = 3.0


def availability() -> dict[str, Any]:
    """File-only preflight; no CDLL loads, enumeration or cable access."""
    if platform.system() != "Darwin":
        return {"available": False, "detail": "macos requires native macOS Python.", "root": None}
    try:
        from ._macos_usbblaster import library_paths

        paths = library_paths()
    except OSError as exc:
        return {"available": False, "detail": str(exc), "root": None}
    return {
        "available": True,
        "detail": "libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.",
        "root": None,
        "libraries": list(paths),
    }


def _validate_info(info, actual):
    if not isinstance(info, dict) or set(info) != {
        "tx_fifo_size",
        "rx_fifo_size",
        "chain_idcodes",
        "node",
    }:
        raise ValueError("invalid cached native metadata")
    for key in ("tx_fifo_size", "rx_fifo_size"):
        size = info[key]
        if type(size) is not int or not 1 <= size <= 32768 or size & (size - 1):
            raise ValueError("invalid native FIFO size")
    chain = info["chain_idcodes"]
    if (
        not isinstance(chain, list)
        or not 1 <= len(chain) <= 16
        or any(
            not isinstance(value, str) or len(value) != 8 or not _HEX.fullmatch(value)
            for value in chain
        )
        or actual.device > len(chain)
    ):
        raise ValueError("invalid cached chain")
    node = info["node"]
    fields = {
        "device_nr",
        "instance_nr",
        "address",
        "vir_width",
        "total_vir_width",
        "version",
        "idcode",
    }
    if (
        not isinstance(node, dict)
        or set(node) != fields
        or any(type(value) is not int for value in node.values())
        or node["device_nr"] != actual.device
        or node["instance_nr"] != actual.instance
        or not 1 <= node["address"] <= 255
        or not 1 <= node["vir_width"] < node["total_vir_width"] <= 64
        or node["address"].bit_length() > node["total_vir_width"] - node["vir_width"]
        or node["version"] != 1
        or node["idcode"] != 0x4006E
    ):
        raise ValueError("invalid cached selected node")


def _timeout(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout must be finite and positive")
    return value


async def _wait_uncancelled(future):
    """Wait for ``future`` without cancelling it when the caller is cancelled.

    Unlike asyncio.shield this creates no outer future, so CPython 3.14.0-3.14.8
    do not report a later failure of ``future`` as unhandled after the caller was
    cancelled; the owner still retrieves that outcome itself.
    """
    await asyncio.wait((future,))
    return future.result()


class _WorkerStopped(Exception):
    """The worker stopped by itself; ``error`` is what later callers raise.

    ``reported`` is true for a fault record, which the worker sends as its last
    frame before closing the cable; false when its output just ended.
    """

    def __init__(self, error, *, reported):
        super().__init__(str(error))
        self.error, self.reported = error, reported


def _failure_of(operation, exc):
    """A fresh error for ``exc``: it carries no write's accepted/uncertain state."""
    code = (
        "cancelled"
        if isinstance(exc, asyncio.CancelledError)
        else "timeout"
        if isinstance(exc, TimeoutError)
        else exc.code
        if isinstance(exc, TransportError)
        else "worker"
    )
    return TransportError(str(exc) or f"macOS {operation} {code}.", code=code)


@dataclass
class _Pending:
    operation: str
    future: asyncio.Future
    length: int = 0
    accepted: int = 0
    submitted: bool = False
    terminal: bool = False
    proven_unsent: bool = False


class MacOSTransport:
    def __init__(self, *, operation_timeout: float = 3.0, connect_timeout: float | None = None):
        # connect_timeout bounds worker start and open together, and cable discovery.
        # operation_timeout caps a read or write and is the default for connect_timeout.
        self.operation_timeout = min(_timeout(operation_timeout), REQUEST_TIMEOUT_LIMIT)
        if connect_timeout is None:
            connect_timeout = self.operation_timeout
        elif _timeout(connect_timeout) > REQUEST_TIMEOUT_LIMIT:
            raise ValueError(
                f"connect_timeout must be at most {REQUEST_TIMEOUT_LIMIT:g} seconds on macOS"
            )
        self.connect_timeout = connect_timeout
        self._admission = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._condition = asyncio.Condition()
        self._lifecycle = asyncio.Lock()
        self._process = None
        self._worker_spawn = None
        self._lease = None
        self._receiver = None
        self._credit_task = None
        self._stop_task = None
        self._connecting = None
        self._pending = {}
        self._epoch = uuid.uuid4().hex
        self._lifecycle_generation = 0
        self._request_id = 0
        self._rx_sequence = 0
        self._ring = bytearray()
        self._entitlement = 0
        self._credit_pending = 0
        # First cause of this connection's failure; readers and later writes raise it.
        self._failure = None
        # The frame stream is unusable: stop without the cooperative close.
        self._broken = False
        self._connected = False
        self._selected = None
        self._native_info = {}
        self._closing = False
        self._high_water = {"ring": 0, "pending": 0}

    def info(self) -> dict[str, Any]:
        return {
            "driver": "macos",
            "connected": self._connected,
            **asdict(self._selected or Target()),
            **self._native_info,
            "worker_pid": self._process.pid if self._process is not None else None,
            "lease_owned": self._lease is not None,
            "epoch": self._epoch,
            "rx_buffered": len(self._ring),
            "rx_credit": self._entitlement,
            "high_water": dict(self._high_water),
        }

    def _remaining(self, deadline):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    async def _spawn(self, deadline):
        # Override this method only in test harnesses; no runtime fake switch.
        state = availability()
        if not state["available"]:
            raise TransportError(state["detail"], code="library")
        self._lease = HardwareLease()
        self._lease.acquire()
        env = os.environ.copy()
        env[PARENT_ENV] = str(os.getpid())
        argv, kwargs = self._lease.launch_worker(env, module="juart.backends._macos_worker")
        self._worker_spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=LINE_LIMIT,
                **kwargs,
            )
        )
        async with asyncio.timeout(self._remaining(deadline)):
            await _wait_uncancelled(self._worker_spawn)
        self._adopt_spawn()

    def _adopt_spawn(self):
        task = self._worker_spawn
        if task is None or not task.done():
            return
        failed = task.cancelled() or task.exception() is not None
        if not failed:
            self._process = task.result()
        if self._lease is not None:
            try:
                self._lease.spawned(None if failed else self._process)
            except OSError as exc:
                raise TransportError(
                    "Cannot release child launch handles; retry disconnect.", code="release"
                ) from exc
        self._worker_spawn = None
        if self._process is not None and self._receiver is None:
            self._process.stdin.transport.set_write_buffer_limits(high=LINE_LIMIT, low=4096)
            self._receiver = asyncio.create_task(self._receive())

    def _next_id(self):
        self._request_id += 1
        if self._request_id >= 2**53:
            raise TransportError("Worker request ID exhausted; reconnect.", code="worker")
        return self._request_id

    async def _send(self, operation, deadline, *, pending=None, **fields):
        async with asyncio.timeout(self._remaining(deadline)):
            async with self._send_lock:
                if self._failure is not None and operation != "close":
                    raise self._failure
                if self._process is None or self._process.stdin is None:
                    raise TransportError("macOS worker is closed.", code="closed")
                if "timeout" in fields:
                    fields["timeout"] = min(fields["timeout"], self._remaining(deadline))
                request_id = self._next_id()
                frame = {
                    "v": VERSION,
                    "epoch": self._epoch,
                    "id": request_id,
                    "op": operation,
                    **fields,
                }
                data = (json.dumps(frame, separators=(",", ":")) + "\n").encode()
                if len(data) > LINE_LIMIT:
                    raise ValueError("command exceeds wire line bound")
                if pending is not None:
                    if len(self._pending) >= CONTROL_LIMIT:
                        raise TransportError("Worker control bound exceeded.", code="worker")
                    self._pending[request_id] = pending
                    self._high_water["pending"] = max(
                        self._high_water["pending"], len(self._pending)
                    )
                    # Once handed to the pipe, submission may have occurred;
                    # queued bytes themselves are never acceptance evidence.
                    pending.submitted = True
                self._process.stdin.write(data)
                await self._process.stdin.drain()
                return request_id

    async def _request(self, operation, deadline, *, length=0, pending=None, **fields):
        if pending is None:
            pending = _Pending(operation, asyncio.get_running_loop().create_future(), length)
        request_id = None
        try:
            if operation not in {"close"}:
                fields["timeout"] = min(REQUEST_TIMEOUT_LIMIT, self._remaining(deadline))
            request_id = await self._send(operation, deadline, pending=pending, **fields)
            async with asyncio.timeout(self._remaining(deadline)):
                result = await _wait_uncancelled(pending.future)
            return result
        except BaseException as exc:
            if self._failure is None and not isinstance(exc, asyncio.CancelledError):
                # Recorded before stopping, so a reader or later write woken by
                # the stop raises this cause, not "transport is closed".
                self._failure = _failure_of(operation, exc)
            # Keep the receiver and Pending alive through stop: buffered valid
            # progress can still increase the observed prefix before reap.
            try:
                await self._stop()
            except TransportError as release:
                release.accepted = pending.accepted
                release.uncertain = (
                    pending.submitted
                    and pending.accepted < pending.length
                    and not pending.proven_unsent
                )
                raise release from exc
            except asyncio.CancelledError as cancellation:
                if operation != "write":
                    raise
                # Stop has completed its bounded evidence drain before
                # propagating cancellation. Preserve the newest prefix even
                # when the caller's deadline interrupted error cleanup.
                exc = cancellation
            if isinstance(exc, asyncio.CancelledError) and operation != "write":
                raise
            failure = _failure_of(operation, exc)
            if failure.code == "cancelled" and self._failure is not None:
                # Cancelled while a failure was being cleaned up: report that cause.
                failure = TransportError(str(self._failure), code="cancelled")
            raise TransportError(
                str(failure),
                code=failure.code,
                accepted=pending.accepted,
                uncertain=(
                    operation == "write"
                    and pending.submitted
                    and pending.accepted < pending.length
                    and not pending.proven_unsent
                ),
            ) from exc
        finally:
            if request_id is not None and pending.terminal:
                self._pending.pop(request_id, None)
            if pending.future.done() and not pending.future.cancelled():
                pending.future.exception()  # Consume failures when caller cancellation won.

    def _dispatch(self, frame):
        if (
            not isinstance(frame, dict)
            or type(frame.get("v")) is not int
            or frame.get("v") != VERSION
            or frame.get("epoch") != self._epoch
            or type(frame.get("id")) is not int
        ):
            raise ValueError("wrong worker version, epoch or request ID")
        event = frame.get("event")
        base = {"v", "epoch", "id", "event"}
        if event == "fault":
            error = frame.get("error")
            if (
                set(frame) != base | {"error"}
                or frame["id"] != 0
                or not isinstance(error, dict)
                or set(error) != {"code", "message"}
                or not isinstance(error["code"], str)
                or not isinstance(error["message"], str)
            ):
                raise ValueError("invalid fault schema")
            raise _WorkerStopped(
                TransportError(error["message"], code=error["code"]), reported=True
            )
        if event == "rx":
            if set(frame) != base | {"sequence", "data"} or frame["id"] != 0:
                raise ValueError("invalid RX schema")
            sequence, data = frame["sequence"], frame["data"]
            if (
                type(sequence) is not int
                or sequence != self._rx_sequence + 1
                or not isinstance(data, str)
                or not 0 < len(data) <= 512
                or not _HEX.fullmatch(data)
            ):
                raise ValueError("invalid RX sequence/hex")
            decoded = bytes.fromhex(data)
            if len(decoded) > self._entitlement or len(self._ring) + len(decoded) > WINDOW:
                raise ValueError("RX exceeded granted credit")
            self._rx_sequence = sequence
            self._entitlement -= len(decoded)
            self._ring.extend(decoded)
            self._high_water["ring"] = max(self._high_water["ring"], len(self._ring))
            return
        pending = self._pending.get(frame["id"])
        if pending is None or pending.terminal:
            raise ValueError("unknown request or duplicate terminal")
        count = frame.get("accepted")
        if type(count) is not int or not 0 <= count <= pending.length:
            raise ValueError("invalid accepted count")
        if event == "accepted":
            if (
                set(frame) != base | {"accepted"}
                or pending.operation != "write"
                or not pending.accepted < count <= pending.length
            ):
                raise ValueError("invalid/nonmonotonic/duplicate progress")
            pending.accepted = count
            return
        if event != "terminal" or set(frame) != base | {
            "ok",
            "result",
            "error",
            "accepted",
            "uncertain",
        }:
            raise ValueError("invalid terminal schema")
        if (
            count != pending.accepted
            or type(frame["ok"]) is not bool
            or type(frame["uncertain"]) is not bool
        ):
            raise ValueError("terminal disagrees with observed prefix")
        if pending.operation != "write" and (count or frame["uncertain"]):
            raise ValueError("non-write acceptance")
        if frame["ok"]:
            if frame["error"] is not None or frame["uncertain"]:
                raise ValueError("invalid successful terminal")
            if pending.operation == "write" and (
                type(frame["result"]) is not int or frame["result"] != count
            ):
                raise ValueError("invalid terminal write result")
        else:
            error = frame["error"]
            if (
                not isinstance(error, dict)
                or set(error) != {"code", "message"}
                or not isinstance(error["code"], str)
                or not isinstance(error["message"], str)
                or frame["result"] is not None
            ):
                raise ValueError("invalid terminal error")
        pending.terminal = True
        pending.proven_unsent = not frame["uncertain"]
        if frame["ok"]:
            pending.future.set_result(frame["result"])
        else:
            pending.future.set_exception(
                TransportError(
                    frame["error"]["message"],
                    code=frame["error"]["code"],
                    accepted=count,
                    uncertain=frame["uncertain"],
                )
            )

    async def _ended(self):
        """Describe an unexpected end of worker output, with the exit status if known."""
        status = None
        try:
            # Output ends just before the process does; do not wait on a hung one.
            status = await asyncio.wait_for(self._process.wait(), 0.25)
        except (TimeoutError, OSError):
            pass
        detail = (
            ""
            if type(status) is not int
            else f" (killed by signal {-status})"
            if status < 0
            else f" (exit status {status})"
        )
        return TransportError(f"macOS worker ended unexpectedly{detail}.", code="worker")

    async def _receive(self):
        try:
            while True:
                line = await self._process.stdout.readline()
                if not line:
                    if not self._closing:
                        raise _WorkerStopped(await self._ended(), reported=False)
                    break
                if len(line) > LINE_LIMIT or not line.endswith(b"\n"):
                    raise ValueError("oversized or unterminated worker frame")
                frame = decode_frame(line)
                self._dispatch(frame)
                async with self._condition:
                    self._condition.notify_all()
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, _WorkerStopped):
                failure = exc.error
            else:
                failure = TransportError(f"macOS worker protocol failed: {exc}", code="worker")
            if not (isinstance(exc, _WorkerStopped) and exc.reported):
                self._broken = True
            if self._failure is None:
                self._failure = failure
            for pending in self._pending.values():
                if not pending.future.done():
                    pending.future.set_exception(self._failure)
            # Do not await stop from the receiver itself (it must drain/reap).
            if not self._closing and (self._stop_task is None or self._stop_task.done()):
                self._stop_task = asyncio.create_task(self._stop_impl())
        finally:
            async with self._condition:
                self._condition.notify_all()

    async def _credit(self):
        try:
            while self._credit_pending and not self._closing:
                count = self._credit_pending
                self._credit_pending = 0
                # Grant before writing: RX can arrive immediately after drain.
                self._entitlement += count
                if self._entitlement + len(self._ring) > WINDOW:
                    raise ValueError("client credit accounting exceeded window")
                deadline = asyncio.get_running_loop().time() + self.operation_timeout
                await self._send("credit", deadline, count=count)
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            if self._failure is None:
                # A lost grant leaves the two credit windows out of step.
                self._broken = True
                # A worker that stopped also ends the frame stream, and its fault
                # record or exit status says more than the failed pipe write.
                if self._receiver is not None:
                    await asyncio.wait((self._receiver,), timeout=0.25)
            if self._failure is None:
                self._failure = TransportError(f"Cannot send RX credit: {exc}", code="worker")
            await self._stop()

    def _return_credit(self, count):
        self._credit_pending += count
        if self._credit_task is None or self._credit_task.done():
            self._credit_task = asyncio.create_task(self._credit())

    async def _start(self, deadline):
        if self._lease is not None or self._process is not None or self._worker_spawn is not None:
            raise TransportError(
                "Previous worker release is unresolved; retry disconnect.", code="release"
            )
        self._epoch = uuid.uuid4().hex
        self._request_id = self._rx_sequence = self._entitlement = self._credit_pending = 0
        self._ring.clear()
        self._pending.clear()
        self._failure = None
        self._broken = False
        self._closing = False
        self._receiver = None
        await self._spawn(deadline)

    async def connect(self, target: Target) -> None:
        validate_target(asdict(target))
        generation = self._lifecycle_generation
        deadline = asyncio.get_running_loop().time() + self.connect_timeout
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                async with self._lifecycle:
                    if generation != self._lifecycle_generation:
                        raise TransportError("Connection invalidated by disconnect.", code="closed")
                    self._connecting = asyncio.current_task()
                    try:
                        await self._start(deadline)
                        result = await self._request("connect", deadline, target=asdict(target))
                        if not isinstance(result, dict) or set(result) != {"target", "info"}:
                            raise ValueError("invalid connection info")
                        actual = validate_target(result["target"])
                        if (
                            actual.cable is None
                            or actual.device is None
                            or actual.instance is None
                            or any(
                                value is not None and value != getattr(actual, key)
                                for key, value in asdict(target).items()
                            )
                        ):
                            raise TransportError(
                                "Worker selected a different Target.", code="target_mismatch"
                            )
                        _validate_info(result["info"], actual)
                        self._selected, self._native_info = actual, result["info"]
                        self._connected = True
                        self._return_credit(WINDOW)
                    except BaseException as exc:
                        await self._stop()
                        if isinstance(exc, (ValueError, TypeError, KeyError)):
                            raise TransportError(
                                f"Invalid macOS connection response: {exc}", code="worker"
                            ) from exc
                        if isinstance(exc, TimeoutError):
                            raise
                        if isinstance(exc, OSError):
                            raise TransportError(
                                f"Cannot start macOS worker: {exc}", code="library"
                            ) from exc
                        raise
                    finally:
                        self._connecting = None
        except TimeoutError as exc:
            raise TransportError(
                "macOS connection timed out; worker containment completed.", code="timeout"
            ) from exc

    async def discover(self):
        deadline = asyncio.get_running_loop().time() + self.connect_timeout
        try:
            await self._start(deadline)
            result = await self._request("discover", deadline)
            if not isinstance(result, list) or any(not isinstance(item, str) for item in result):
                raise TransportError("Invalid cable discovery result.", code="worker")
            for item in result:
                parse_cable(item)
            if len(set(result)) != len(result):
                raise TransportError("Duplicate discovered cable identities.", code="target")
            return result
        except TimeoutError as exc:
            raise TransportError(
                "macOS discovery timed out; worker containment required.", code="timeout"
            ) from exc
        except OSError as exc:
            raise TransportError(
                f"Cannot start macOS discovery worker: {exc}", code="library"
            ) from exc
        finally:
            await self._stop()

    async def read(self, max_bytes: int, timeout: float) -> bytes:
        if type(max_bytes) is not int or not 1 <= max_bytes <= 1048576:
            raise ValueError("max_bytes must be between 1 and 1048576")
        deadline = asyncio.get_running_loop().time() + min(
            _timeout(timeout), self.operation_timeout
        )
        # Admission and condition cancellation are local: no write is disturbed.
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                async with self._read_lock:
                    async with self._condition:
                        while not self._ring:
                            if self._failure is not None:
                                raise self._failure
                            if not self._connected:
                                raise TransportError("macOS transport is closed.", code="closed")
                            await self._condition.wait()
                        count = min(max_bytes, len(self._ring))
                        result = bytes(self._ring[:count])
                        del self._ring[:count]
                        self._return_credit(count)
                        return result
        except TimeoutError:
            return b""

    async def write(self, data: bytes, timeout: float) -> int:
        deadline = asyncio.get_running_loop().time() + min(
            _timeout(timeout), self.operation_timeout
        )
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        if not data:
            return 0
        acquired = False
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                await self._admission.acquire()
                acquired = True
        except TimeoutError as exc:
            raise TransportError(
                "Write admission timed out; bytes not submitted.", code="timeout"
            ) from exc
        try:
            if not self._connected:
                raise self._failure or TransportError("macOS transport is closed.", code="closed")
            chunk = data[:TX_LIMIT]
            return await self._request("write", deadline, length=len(chunk), data=chunk.hex())
        finally:
            if acquired:
                self._admission.release()

    async def _stop(self):
        if self._stop_task is None or self._stop_task.done():
            self._stop_task = asyncio.create_task(self._stop_impl())
        task = self._stop_task
        cancellation = None
        while not task.done():
            try:
                await _wait_uncancelled(task)
            except asyncio.CancelledError as exc:
                # Repeated caller cancellation must not interrupt evidence
                # drain or hide a retained release failure from this task.
                cancellation = exc
        task.result()
        if cancellation is not None:
            raise cancellation

    async def _stop_impl(self):
        self._closing = True
        self._connected = False
        deadline = asyncio.get_running_loop().time() + 3.0
        credit_task = self._credit_task
        if credit_task is not None and not credit_task.done():
            credit_task.cancel()
            # A failed credit task may itself be awaiting this stop task;
            # cancellation breaks that wait without discarding stop ownership.
        self._credit_task = None
        try:
            task = self._worker_spawn
            if task is not None:
                try:
                    await asyncio.wait_for(
                        _wait_uncancelled(task), min(1.0, self._remaining(deadline))
                    )
                except BaseException as exc:
                    if not task.done():
                        raise TransportError(
                            "Cannot confirm late worker creation; retry disconnect.", code="release"
                        ) from exc
                self._adopt_spawn()
            process = self._process
            if process is not None:
                # Close bypasses TX admission. Leave the permanent receiver
                # running until EOF/reap to retain valid buffered evidence.
                # A worker that reported a fault is closing its cable already
                # and gets the same grace.
                if process.returncode is None and not self._broken:
                    try:
                        grace = min(deadline, asyncio.get_running_loop().time() + 0.25)
                        close_pending = _Pending(
                            "close", asyncio.get_running_loop().create_future()
                        )
                        await self._send("close", grace, pending=close_pending)
                        async with asyncio.timeout(self._remaining(grace)):
                            await _wait_uncancelled(asyncio.ensure_future(process.wait()))
                    except (Exception, asyncio.CancelledError):
                        pass
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    except OSError as exc:
                        raise TransportError(
                            "Cannot kill retained macOS worker; retry disconnect.", code="release"
                        ) from exc
                try:
                    await asyncio.wait_for(process.wait(), min(1.0, self._remaining(deadline)))
                except (TimeoutError, OSError) as exc:
                    raise TransportError(
                        "Cannot confirm macOS worker reap; retry disconnect.", code="release"
                    ) from exc
                receiver = self._receiver
                if receiver is not None and receiver is not asyncio.current_task():
                    try:
                        await asyncio.wait_for(
                            _wait_uncancelled(receiver), min(0.5, self._remaining(deadline))
                        )
                    except TimeoutError:
                        receiver.cancel()
                        await asyncio.gather(receiver, return_exceptions=True)
                # Only confirmed reap permits forgetting the actual child.
                if process.stdin is not None:
                    process.stdin.close()
                self._process = None
            if self._lease is not None:
                try:
                    self._lease.close()
                except OSError as exc:
                    raise TransportError(
                        "Cannot release macOS lease; retry disconnect.", code="release"
                    ) from exc
                self._lease = None
        except TimeoutError as exc:
            raise TransportError(
                "macOS containment deadline expired; retained worker/lease require disconnect retry.",
                code="release",
            ) from exc
        finally:
            if self._process is None and self._worker_spawn is None:
                error = self._failure or TransportError("macOS worker closed.", code="closed")
                for pending in self._pending.values():
                    if not pending.future.done():
                        pending.future.set_exception(error)
                    if not pending.future.cancelled():
                        pending.future.exception()
            async with self._condition:
                self._condition.notify_all()

    async def close(self) -> None:
        self._lifecycle_generation += 1
        connecting = self._connecting
        if connecting is not None and connecting is not asyncio.current_task():
            connecting.cancel()
        await self._stop()
        if connecting is not None and connecting is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.gather(connecting, return_exceptions=True), 1.0)
            except TimeoutError as exc:
                raise TransportError(
                    "Connection task release unresolved; retry disconnect.", code="release"
                ) from exc


async def list_cables(*, timeout: float | None = None) -> list[str]:
    owner = MacOSTransport(connect_timeout=timeout)
    return await owner.discover()
