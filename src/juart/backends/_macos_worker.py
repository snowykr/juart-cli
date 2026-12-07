"""Isolated, single-native-owner macOS Atlantic scheduler.

Only this process loads native libraries. Pipes and native USB buffers are finite
additional storage, not part of the explicit application queue bounds below.
Untimed enumeration/configuration/close calls require parent process containment.
While the parent lives, its timeout-and-kill path provides it; once the parent is
gone, a watcher thread ends this process (releasing the inherited hardware lease)
even when a native call never returns.
"""

import collections
import json
import math
import os
import re
import selectors
import sys
import threading
import time
from dataclasses import asdict

from .base import Target, TransportError

VERSION = 1
LINE_LIMIT = 16384
WINDOW = 65536
TX_LIMIT = 4096
OUTPUT_LIMIT = 32768
CONTROL_RESERVE = 4096
CONTROL_LIMIT = 16
# Longest timeout, in seconds, that a discover, connect or write request may carry.
REQUEST_TIMEOUT_LIMIT = 60.0
# Environment variable naming the PID that launched this worker.
PARENT_ENV = "JUART_WORKER_PARENT"
# After the parent dies, time left for the orderly EOF path and native close.
ORPHAN_GRACE = 5.0
ORPHANED_STATUS = 126
# Engine failures use the code names of _quartus_worker._ERRORS so one
# troubleshooting table serves both drivers. Keys are the engine's
# jtag_atlantic-style integers; an exception's own ``category`` wins where one
# integer covers several causes. -9 maps to "target": it marks an SLD hub or UART
# record this driver cannot use, while "library" here means the libftdi/libusb
# files.
_NATIVE_CODES = {
    -3: "driver",
    -4: "driver",
    -5: "connection",
    -6: "contention",
    -8: "target",
    -9: "target",
}
# Encoded bytes of one error message. A failed write queues a terminal and a
# fault record, and both must fit CONTROL_RESERVE.
MESSAGE_LIMIT = 1100
_HEX = re.compile(r"(?:[0-9a-f]{2})*\Z")
_CABLE = re.compile(r"usbblaster:([0-9a-f]{4}):([0-9]+):([0-9]+):(-|(?:[0-9a-f]{2})+)\Z")


def decode_frame(line):
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result

    return json.loads(line, object_pairs_hook=unique_fields)


def error_fields(exc):
    """Wire ``{"code", "message"}`` for a failure raised by the engine."""
    code = getattr(exc, "code", None)
    if not isinstance(code, str):
        code = getattr(exc, "category", None) or _NATIVE_CODES.get(
            code if type(code) is int else None, "native"
        )
    message = (str(exc) or type(exc).__name__)[:1024]
    # JSON escaping can expand a character up to sixfold.
    while len(json.dumps(message)) > MESSAGE_LIMIT:
        message = message[: len(message) // 2]
    return {"code": code, "message": message}


def cable_id(descriptor):
    serial = descriptor.serial.encode("utf-8").hex() or "-"
    return f"usbblaster:{descriptor.pid:04x}:{descriptor.bus}:{descriptor.address}:{serial}"


def parse_cable(value):
    match = _CABLE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise TransportError("Invalid canonical USB-Blaster cable ID.", code="target")
    pid, bus, address, serial = match.groups()
    try:
        decoded = "" if serial == "-" else bytes.fromhex(serial).decode("utf-8")
        values = int(pid, 16), int(bus), int(address), decoded
        canonical = f"usbblaster:{values[0]:04x}:{values[1]}:{values[2]}:{decoded.encode('utf-8').hex() or '-'}"
        if (
            canonical != value
            or values[0] not in (0x6001, 0x6002, 0x6003)
            or not 0 <= values[1] <= 255
            or not 1 <= values[2] <= 127
        ):
            raise ValueError("noncanonical identity")
        return values
    except (ValueError, UnicodeError) as exc:
        raise TransportError("Invalid canonical USB-Blaster cable ID.", code="target") from exc


def validate_target(value):
    if not isinstance(value, dict) or set(value) != {"cable", "device", "instance"}:
        raise TransportError("Invalid selected Target.", code="target")
    target = Target(**value)
    if target.cable is not None:
        parse_cable(target.cable)
    if target.device is not None and (type(target.device) is not int or target.device < 1):
        raise TransportError("Device must be positive (1 nearest TDO).", code="target")
    if target.instance is not None and (
        type(target.instance) is not int or not 0 <= target.instance <= 255
    ):
        raise TransportError("Instance must be a runtime ID in 0..255.", code="target")
    return target


class NativeEngine:
    """Lazy adapter over the fixed first-party engine, never a public pool."""

    def __init__(self):
        from . import _macos_atlantic as atlantic
        from . import _macos_jtag as jtag
        from . import _macos_usbblaster as usb

        self.usb, self.jtag, self.atlantic = usb, jtag, atlantic
        self.transport = None

    def _present(self, deadline):
        """Every enumerated cable, including the unsupported USB-Blaster II."""
        descriptors = self.usb.enumerate_cables(deadline=deadline)
        identities = [cable_id(item) for item in descriptors]
        if len(set(identities)) != len(identities):
            raise TransportError("Duplicate physical cable tuples in discovery.", code="target")
        return descriptors

    def enumerate(self, deadline):
        return [item for item in self._present(deadline) if item.pid in self.usb.UsbBlaster._PIDS]

    def _select_cable(self, target, deadline):
        present = self._present(deadline)
        cables = [item for item in present if item.pid in self.usb.UsbBlaster._PIDS]
        if target.cable is not None:
            for item in cables:
                if cable_id(item) == target.cable:
                    return item
            raise TransportError(
                f"Cable {target.cable} is not connected; "
                "run --list-cables and select a current ID.",
                code="target",
            )
        if not cables:
            message = "No JTAG cable found."
            if any(item.pid in self.usb._UNSUPPORTED_PIDS for item in present):
                message += (
                    " A USB-Blaster II was detected; the macOS driver supports "
                    "USB-Blaster (I) only."
                )
            raise TransportError(message, code="target")
        if len(cables) > 1:
            listing = ", ".join(cable_id(item) for item in cables)
            raise TransportError(
                f"Several JTAG cables found: {listing}. Select one with --cable.", code="target"
            )
        return cables[0]

    def open(self, target, deadline):
        selected = self._select_cable(target, deadline)
        self.transport = self.usb.UsbBlaster(_resolved=selected, deadline=deadline)
        chain = self.jtag.JtagChain(self.transport)
        count = len(chain.devices)
        if target.device is not None and target.device > count:
            raise TransportError(
                f"--device {target.device} is outside the JTAG chain of {count} device(s).",
                code="target",
            )
        # Only JTAG UART records are candidates. Every other SLD node (processor
        # debug modules, sources and probes, memory, Signal Tap, ...) is skipped,
        # as on the Quartus path.
        #
        # An explicit --device limits the scan to that device, so the rest of the
        # chain cannot fail the connection. Without it every device is scanned. A
        # device whose hub word is blank has no SLD hub (unconfigured FPGA, or a
        # design without SLD nodes) and holds no UART. Every other scan failure
        # stays fatal: an unreadable hub could hide a second UART, and the one
        # that was read would then be selected as if it were unique.
        scanned = range(1, count + 1) if target.device is None else (target.device,)
        found = []
        for device in scanned:
            if time.monotonic() >= deadline:
                raise TransportError("UART discovery timed out.", code="timeout")
            try:
                nodes = self.atlantic._device_nodes(chain, device, strict=True)
            except self.atlantic.NoHubError:
                continue
            except self.atlantic.ProtocolError as exc:
                if exc.code != -9:
                    raise
                # Only an unusable hub or record is a target problem; cable and
                # scan failures keep their own error code.
                hint = "" if target.device is not None else "; select --device to scan one device"
                raise TransportError(
                    f"Incomplete UART scan at device {device}: {exc}{hint}", code="target"
                ) from exc
            ids = set()
            for node in nodes:
                if node.idcode != self.atlantic.ATLANTIC_IDCODE:
                    continue
                if node.version != self.atlantic.ATLANTIC_VERSION:
                    raise TransportError(
                        "Unsupported Atlantic version; incomplete supported-target scan.",
                        code="target",
                    )
                if node.instance_nr in ids:
                    raise TransportError(
                        "Duplicate runtime IDs; hierarchical UART selection is unsupported.",
                        code="target",
                    )
                ids.add(node.instance_nr)
                found.append(node)
        cable = cable_id(self.transport.descriptor)
        listing = ", ".join(
            f"device {node.device_nr} instance {node.instance_nr}" for node in found
        )
        candidates = [
            node for node in found if target.instance is None or target.instance == node.instance_nr
        ]
        if not found:
            where = cable if target.device is None else f"{cable} device {target.device}"
            raise TransportError(
                f"No JTAG UART found on {where}; is the FPGA programmed with a design "
                "that contains a JTAG UART?",
                code="target",
            )
        if not candidates:
            raise TransportError(
                f"No JTAG UART with --instance {target.instance} on {cable}; found: {listing}. "
                "Select one with --device and --instance.",
                code="target",
            )
        if len(candidates) > 1:
            raise TransportError(
                f"Several JTAG UARTs found: {listing}. Select one with --device and --instance.",
                code="target",
            )
        node = candidates[0]
        link = self.atlantic.AtlanticLink(chain, node)
        link.setup()
        actual = Target(cable_id(self.transport.descriptor), node.device_nr, node.instance_nr)
        if target.cable is not None and actual.cable != target.cable:
            raise TransportError("Cable identity changed during open.", code="target_mismatch")
        return (
            link,
            actual,
            {
                "tx_fifo_size": link.tx_fifo_size,
                "rx_fifo_size": link.rx_fifo_size,
                "chain_idcodes": [f"{value:08x}" for value in chain.devices],
                "node": asdict(node),
            },
        )

    def set_deadline(self, deadline):
        if self.transport is not None:
            self.transport.set_deadline(deadline)

    def close(self):
        if self.transport is not None:
            # Not part of UsbBlaster.close(), which also ends a failed link. This
            # runs for a close request and when the worker reads end of input, also
            # when its parent is gone: the cable works then, and nothing else would
            # release its outputs. A killed worker and the orphan watcher's exit
            # never come here.
            self.jtag.release(self.transport)
            self.transport.close()
            self.transport = None


def _number(value, name, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"invalid {name}")
    return value


class Worker:
    """The production scheduler; engine_factory and FDs allow hardware-free tests."""

    def __init__(
        self,
        input_fd,
        output_fd,
        *,
        engine_factory=NativeEngine,
        poll_interval=0.01,
    ):
        if (
            isinstance(poll_interval, bool)
            or not math.isfinite(poll_interval)
            or not 0 < poll_interval <= 0.1
        ):
            raise ValueError("poll_interval must be finite in (0, 0.1]")
        self.input_fd, self.output_fd = input_fd, output_fd
        self.engine_factory = engine_factory
        self.poll_interval = poll_interval
        self.engine = self.link = None
        self.epoch = None
        self.last_id = 0
        self.sequence = 0
        self.credit = 0
        self.assembly = bytearray()
        self.output = collections.deque()
        self.output_size = 0
        self.active = None
        self.closing = False
        self.high_water = {"output": 0, "assembly": 0, "controls": 0, "tx": 0, "rx": 0}

    def _emit(self, request_id, event, **fields):
        data = (
            json.dumps(
                {"v": VERSION, "epoch": self.epoch, "id": request_id, "event": event, **fields},
                separators=(",", ":"),
            )
            + "\n"
        ).encode()
        if len(data) > LINE_LIMIT or self.output_size + len(data) > OUTPUT_LIMIT:
            raise ValueError("worker output bound exceeded")
        self.output.append(data)
        self.output_size += len(data)
        self.high_water["output"] = max(self.high_water["output"], self.output_size)

    def _terminal(self, request_id, *, result=None, error=None, accepted=0, uncertain=False):
        self._emit(
            request_id,
            "terminal",
            ok=error is None,
            result=result,
            error=error,
            accepted=accepted,
            uncertain=uncertain,
        )

    def _finish_write(self, error=None, uncertain=False):
        active = self.active
        if active is not None:
            self._terminal(
                active["id"],
                result=active["accepted"] if error is None else None,
                accepted=active["accepted"],
                error=error,
                uncertain=uncertain,
            )
            self.active = None

    def _command(self, command):
        if (
            not isinstance(command, dict)
            or command.get("v") != VERSION
            or type(command.get("v")) is not int
        ):
            raise ValueError("invalid protocol version")
        epoch = command.get("epoch")
        if not isinstance(epoch, str) or not re.fullmatch(r"[0-9a-f]{32}", epoch):
            raise ValueError("invalid epoch")
        if self.epoch is None:
            self.epoch = epoch
        if epoch != self.epoch:
            raise ValueError("wrong epoch")
        request_id = _number(command.get("id"), "request ID", 2**53 - 1)
        if request_id <= self.last_id:
            raise ValueError("duplicate or nonmonotonic request ID")
        self.last_id = request_id
        op = command.get("op")
        base = {"v", "epoch", "id", "op"}
        extras = {
            "discover": {"timeout"},
            "connect": {"timeout", "target"},
            "write": {"timeout", "data"},
            "credit": {"count"},
            "close": set(),
        }
        if op not in extras or set(command) != base | extras[op]:
            raise ValueError("invalid command schema")
        if op == "credit":
            count = _number(command["count"], "credit", WINDOW)
            if self.link is None or self.credit + count > WINDOW:
                raise ValueError("excess credit")
            self.credit += count
            return
        if op == "close":
            self._finish_write({"code": "closed", "message": "Worker closing between exchanges."})
            if self.engine is not None:
                self.engine.close()
            self._terminal(request_id)
            self.closing = True
            return
        timeout = command["timeout"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or not 0 < timeout <= REQUEST_TIMEOUT_LIMIT
        ):
            raise ValueError("invalid operation timeout")
        deadline = time.monotonic() + timeout
        if op == "write":
            if self.link is None or self.active is not None:
                raise ValueError("write without exclusive connected admission")
            data = command["data"]
            if (
                not isinstance(data, str)
                or len(data) > 2 * TX_LIMIT
                or not _HEX.fullmatch(data)
                or not data
            ):
                raise ValueError("invalid write data")
            self.active = {
                "id": request_id,
                "data": bytes.fromhex(data),
                "accepted": 0,
                "deadline": deadline,
            }
            self.high_water["tx"] = max(self.high_water["tx"], len(data) // 2)
            return
        if self.engine is not None:
            raise ValueError("duplicate discovery/connect")
        self.engine = self.engine_factory()
        try:
            if op == "discover":
                result = [cable_id(item) for item in self.engine.enumerate(deadline)]
                if len(set(result)) != len(result):
                    raise TransportError("Duplicate cable identities.", code="target")
                self._terminal(request_id, result=result)
            else:
                target = validate_target(command["target"])
                self.link, actual, info = self.engine.open(target, deadline)
                if time.monotonic() >= deadline:
                    raise TransportError("Connection timed out.", code="timeout")
                self._terminal(request_id, result={"target": asdict(actual), "info": info})
        except Exception as exc:
            self._terminal(request_id, error=error_fields(exc))
            self.closing = True

    def _exchange(self):
        active = self.active
        if active is not None and time.monotonic() >= active["deadline"]:
            self._finish_write(
                {"code": "timeout", "message": "Write deadline expired between exchanges."}
            )
            return
        # Reserve the maximum RX, progress and terminal records before entering
        # native code. RX blockage is not a global TX/slot-credit condition.
        if self.output_size > OUTPUT_LIMIT - CONTROL_RESERVE:
            return
        tx = (
            b""
            if active is None
            else active["data"][active["accepted"] :][: min(256, self.link.tx_fifo_size)]
        )
        # Hex RX plus a conservative complete JSON envelope must fit outside
        # the dedicated 4096-byte progress/control reserve. TX remains legal
        # with read_capacity=0, including when this output reservation is full.
        rx_room = max(0, (OUTPUT_LIMIT - CONTROL_RESERVE - self.output_size - 256) // 2)
        read_capacity = min(self.credit, self.link.rx_fifo_size, 256, rx_room)
        if not tx and not read_capacity:
            return
        # Native timeout fields and each USB exchange have their own caps.
        # The composed operation keeps the write's original request deadline;
        # unsolicited RX instead gets a fresh, finite operation budget.
        deadline = active["deadline"] if active is not None else time.monotonic() + 3.0
        self.engine.set_deadline(deadline)
        try:
            accepted, received = self.link.exchange(tx, read_capacity)
            if (
                type(accepted) is not int
                or not 0 <= accepted <= len(tx)
                or not isinstance(received, bytes)
                or len(received) > read_capacity
            ):
                raise ValueError("invalid native exchange result")
        except Exception as exc:
            error = error_fields(exc)
            self._finish_write(error, uncertain=True)
            # Always the last record. With no write in progress it is the only
            # one that tells the client why this worker stops.
            self._emit(0, "fault", error=error)
            self.closing = True
            return
        if accepted:
            active["accepted"] += accepted
            self._emit(active["id"], "accepted", accepted=active["accepted"])
        if received:
            self.credit -= len(received)
            self.sequence += 1
            self.high_water["rx"] = max(self.high_water["rx"], len(received))
            self._emit(0, "rx", sequence=self.sequence, data=received.hex())
        # Return progress promptly so the caller can renew its no-progress
        # deadline and submit only the unaccepted suffix. Keep acceptance and
        # RX ahead of the terminal record, including for partial writes.
        if accepted:
            self._finish_write()
        return bool(accepted or received)

    def run(self):
        selector = selectors.DefaultSelector()
        os.set_blocking(self.input_fd, False)
        os.set_blocking(self.output_fd, False)
        selector.register(self.input_fd, selectors.EVENT_READ)
        output_registered = False
        input_registered = True
        next_poll = time.monotonic()
        try:
            while True:
                if self.closing and not self.output:
                    return
                # At most 16 controls per turn; never build an unbounded queue.
                controls = 0
                while (
                    not self.closing
                    and b"\n" in self.assembly
                    and controls < CONTROL_LIMIT
                    and self.output_size <= OUTPUT_LIMIT - CONTROL_RESERVE
                ):
                    index = self.assembly.index(10) + 1
                    line = bytes(self.assembly[:index])
                    del self.assembly[:index]
                    command = decode_frame(line)
                    self._command(command)
                    if command["op"] == "write":
                        # A new request (including a confirmed suffix) need not
                        # wait for the idle RX or zero-progress polling timer.
                        next_poll = time.monotonic()
                    controls += 1
                self.high_water["controls"] = max(self.high_water["controls"], controls)
                if self.output and not output_registered:
                    selector.register(self.output_fd, selectors.EVENT_WRITE)
                    output_registered = True
                elif not self.output and output_registered:
                    selector.unregister(self.output_fd)
                    output_registered = False
                can_read = (
                    not self.closing
                    and len(self.assembly) < LINE_LIMIT
                    and self.output_size <= OUTPUT_LIMIT - CONTROL_RESERVE
                )
                if can_read and not input_registered:
                    selector.register(self.input_fd, selectors.EVENT_READ)
                    input_registered = True
                elif not can_read and input_registered:
                    selector.unregister(self.input_fd)
                    input_registered = False
                native_ready = (
                    self.link is not None
                    and not self.closing
                    and self.output_size <= OUTPUT_LIMIT - CONTROL_RESERVE
                )
                wait = max(0, next_poll - time.monotonic()) if native_ready else self.poll_interval
                events = selector.select(min(wait, self.poll_interval))
                for key, mask in events:
                    if key.fd == self.output_fd:
                        try:
                            count = os.write(self.output_fd, self.output[0])
                        except BlockingIOError:
                            continue
                        self.output_size -= count
                        self.output[0] = self.output[0][count:]
                        if not self.output[0]:
                            self.output.popleft()
                    elif not self.closing and self.output_size <= OUTPUT_LIMIT - CONTROL_RESERVE:
                        remaining = LINE_LIMIT - len(self.assembly)
                        if remaining == 0:
                            raise ValueError("unterminated or oversized command")
                        try:
                            data = os.read(self.input_fd, remaining)
                        except BlockingIOError:
                            continue
                        if not data:
                            return
                        self.assembly.extend(data)
                        self.high_water["assembly"] = max(
                            self.high_water["assembly"], len(self.assembly)
                        )
                        if len(self.assembly) == LINE_LIMIT and b"\n" not in self.assembly:
                            raise ValueError("unterminated command exceeds line bound")
                # Parse newly received controls before the next native entry.
                if b"\n" in self.assembly:
                    continue
                if self.link is not None and not self.closing and time.monotonic() >= next_poll:
                    self._exchange()
                    # Positive TX completes its request. Remaining active work
                    # made no TX progress; idle RX and stalled TX both stay paced.
                    next_poll = time.monotonic() + self.poll_interval
        finally:
            selector.close()
            if self.engine is not None:
                self.engine.close()


def _expected_parent():
    try:
        return int(os.environ[PARENT_ENV])
    except (KeyError, ValueError):
        return os.getppid()


def _watch_parent(parent, grace=ORPHAN_GRACE, interval=0.2):
    """End the process soon after its parent is gone, whatever the main thread does.

    A thread, not a signal handler, so it runs while the main thread is blocked in a
    native call. A parent that died before this check started is detected too, since
    the expected parent comes from the launcher rather than from getppid().
    """
    while os.getppid() == parent:
        time.sleep(interval)
    time.sleep(grace)
    os._exit(ORPHANED_STATUS)


def main():
    threading.Thread(target=_watch_parent, args=(_expected_parent(),), daemon=True).start()
    # Reserve a protocol-only descriptor before any native code can print.
    output = os.dup(sys.stdout.fileno())
    os.set_inheritable(output, False)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    try:
        Worker(sys.stdin.fileno(), output).run()
    except (OSError, ValueError, TypeError, KeyError):
        return 1
    finally:
        os.close(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
