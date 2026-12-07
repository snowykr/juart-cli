"""Protocol, discovery and storage oracles for the actual dedicated scheduler."""

import asyncio
import collections
import json
import os
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_macos import CABLE, FinitePeer, WorkerHarness
from test_macos_engine import FIRST, Clock, FakeChain, FakeFtdi, node_record

from juart.backends import _macos_atlantic as atlantic
from juart.backends import _macos_jtag as jtag
from juart.backends import _macos_usbblaster as usb
from juart.backends import _macos_worker as worker_module
from juart.backends._macos_worker import (
    CONTROL_LIMIT,
    CONTROL_RESERVE,
    LINE_LIMIT,
    MESSAGE_LIMIT,
    OUTPUT_LIMIT,
    WINDOW,
    NativeEngine,
    Worker,
    cable_id,
    error_fields,
    parse_cable,
    validate_target,
)
from juart.backends.base import Target, TransportError


@pytest.mark.parametrize("serial", ["", "abc", "日本語: /", "é"])
def test_canonical_identity_round_trip(serial):
    descriptor = SimpleNamespace(pid=0x6001, bus=1, address=127, serial=serial)
    assert parse_cable(cable_id(descriptor)) == (0x6001, 1, 127, serial)


@pytest.mark.parametrize(
    "value",
    [
        "USB-Blaster",
        "usbblaster:6001:01:2:-",
        "usbblaster:600A:1:2:-",
        "usbblaster:6001:1:02:-",
        "usbblaster:6001:1:2:FF",
        "usbblaster:6001:1:2:ff",
        "usbblaster:6001:1:2:",
        "usbblaster:6001:1:2:20 20",
        "usbblaster:6001:1:0:-",
        "usbblaster:6010:1:2:-",
        "usbblaster:6001:256:2:-",
        "usbblaster:6001:1:128:-",
    ],
)
def test_noncanonical_and_unsupported_identity_rejected(value):
    with pytest.raises(TransportError):
        parse_cable(value)


@pytest.mark.parametrize(
    "target",
    [
        Target(device=0),
        Target(device=True),
        Target(instance=-1),
        Target(instance=True),
        Target(instance=256),
    ],
)
def test_target_values_strict(target):
    with pytest.raises(TransportError):
        validate_target(vars(target))


@pytest.fixture
def native(monkeypatch):
    descriptors = [SimpleNamespace(pid=0x6001, bus=1, address=2, serial="fake")]
    transport = SimpleNamespace(
        descriptor=descriptors[0], close=lambda: None, set_deadline=lambda deadline: None
    )
    chain = SimpleNamespace(devices=[0x02B050DD, 0x02B050DD])
    node = atlantic.Node(1, 7, 1, 5, 7, 1, atlantic.ATLANTIC_IDCODE)
    records = {1: [node], 2: []}
    monkeypatch.setattr(usb, "enumerate_cables", lambda **kwargs: descriptors)
    monkeypatch.setattr(
        usb, "UsbBlaster", SimpleNamespace(_PIDS=(0x6001, 0x6002, 0x6003), __call__=None)
    )

    class Cable:
        _PIDS = (0x6001, 0x6002, 0x6003)

        def __new__(cls, **kwargs):
            return transport

    monkeypatch.setattr(usb, "UsbBlaster", Cable)
    monkeypatch.setattr(jtag, "JtagChain", lambda cable: chain)
    monkeypatch.setattr(atlantic, "_device_nodes", lambda chain, device, *, strict: records[device])

    class Link:
        tx_fifo_size = rx_fifo_size = 64

        def __init__(self, chain, node):
            self.node = node

        def setup(self):
            pass

    monkeypatch.setattr(atlantic, "AtlanticLink", Link)
    return SimpleNamespace(
        engine=NativeEngine(), records=records, node=node, descriptors=descriptors, chain=chain
    )


def test_explicit_target_is_still_discovered_and_validated(native):
    _, actual, _ = native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)
    assert actual == Target(CABLE, 1, 7)
    with pytest.raises(TransportError):
        native.engine.open(Target(CABLE, 1, 0), time.monotonic() + 1)


def test_runtime_zero_and_noncontiguous_id_are_not_hub_addresses(native):
    native.records[1] = [
        replace(native.node, instance_nr=0, address=2),
        replace(native.node, instance_nr=99, address=3),
    ]
    _, actual, _ = native.engine.open(Target(CABLE, 1, 0), time.monotonic() + 1)
    assert actual.instance == 0
    with pytest.raises(TransportError):
        native.engine.open(Target(CABLE, 1, 3), time.monotonic() + 1)
    with pytest.raises(TransportError):
        native.engine.open(Target(), time.monotonic() + 1)


def test_duplicate_runtime_ids_fail_even_with_explicit_selection(native):
    native.records[1].append(replace(native.node, address=2))
    with pytest.raises(TransportError, match="Duplicate runtime"):
        native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)


def test_unreadable_hub_on_another_device_fails_only_the_whole_chain_scan(native, monkeypatch):
    scanned = []

    def scan(chain, device, *, strict):
        assert strict
        scanned.append(device)
        if device == 2:
            raise atlantic.ProtocolError(-9, "unreadable hub")
        return native.records[1]

    monkeypatch.setattr(atlantic, "_device_nodes", scan)
    # Without --device the unreadable hub could hide a second UART.
    with pytest.raises(TransportError, match="Incomplete UART scan at device 2.*--device"):
        native.engine.open(Target(CABLE, None, 7), time.monotonic() + 1)
    scanned.clear()
    _, actual, _ = native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)
    assert actual == Target(CABLE, 1, 7)
    assert scanned == [1]


def test_unsupported_atlantic_version_is_not_silently_skipped(native):
    native.records[2] = [replace(native.node, device_nr=2, version=2)]
    with pytest.raises(TransportError, match="Unsupported Atlantic"):
        native.engine.open(Target(CABLE, None, 7), time.monotonic() + 1)
    native.records[1].append(replace(native.node, instance_nr=8, address=2, version=2))
    with pytest.raises(TransportError, match="Unsupported Atlantic"):
        native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)


@pytest.mark.parametrize(
    "idcode",
    [(node_type << 11) | 0x06E for node_type in (0x00, 0x01, 0x03, 0x04, 0x08, 0x7F, 0x84, 0xFF)]
    + [(0x22 << 11) | 0x046, (0x80 << 11) | 0x06F],
)
def test_other_sld_nodes_do_not_hide_or_block_the_uart(native, idcode):
    native.records[1].append(replace(native.node, address=2, idcode=idcode))
    for target in (Target(CABLE, 1, 7), Target()):
        _, actual, _ = native.engine.open(target, time.monotonic() + 1)
        assert actual == Target(CABLE, 1, 7)


def test_explicit_device_outside_the_chain_is_rejected_before_any_scan(native, monkeypatch):
    monkeypatch.setattr(atlantic, "_device_nodes", lambda *args, **kwargs: pytest.fail("scanned"))
    with pytest.raises(TransportError, match="--device 3 is outside the JTAG chain of 2"):
        native.engine.open(Target(CABLE, 3, 7), time.monotonic() + 1)


# Published SLD node records: Nios II debug module, In-System Sources and
# Probes, and Nios V debug module.
NIOS2_DEBUG = 0x11104600
SOURCES_PROBES = 0x00486E00
NIOSV_DEBUG = 0x08986E00
BLANK_HUBS = [0, 0xFFFFFFFF]


class SldSimulator:
    """Real SLD scan and Atlantic setup over queued wire vectors."""

    def __init__(self, monkeypatch, devices=1):
        descriptor = SimpleNamespace(pid=0x6001, bus=1, address=2, serial="fake")
        transport = SimpleNamespace(
            descriptor=descriptor, close=lambda: None, set_deadline=lambda deadline: None
        )

        class Cable:
            _PIDS = (0x6001, 0x6002, 0x6003)

            def __new__(cls, **kwargs):
                return transport

        self.chain = FakeChain([0x02B050DD] * devices)
        monkeypatch.setattr(usb, "enumerate_cables", lambda **kwargs: [descriptor])
        monkeypatch.setattr(usb, "UsbBlaster", Cable)
        monkeypatch.setattr(jtag, "JtagChain", lambda cable: self.chain)
        self.engine = NativeEngine()

    def hub(self, device, records):
        self.chain.hub(records, device=device)

    def raw_hub(self, device, word):
        self.chain.expect(device, 64, 0)
        self.chain.word(device, word)

    def link(self, device, address, records, delay=3):
        # Setup scans for the UART at this hub address among ``records`` nodes.
        total = 5 + records.bit_length()
        select = address << 5
        self.chain.expect(device, total, select)
        self.chain.expect(device, 128, 9, 1 << delay)
        self.chain.expect(device, total, select | 1)
        self.chain.expect(device, 8 + delay - 1, 0, 0x44 << (delay - 1))
        self.chain.expect(device, total, select)

    def open(self, target=Target()):
        _, actual, info = self.engine.open(target, time.monotonic() + 1)
        assert not self.chain.pending
        return actual, info


@pytest.mark.parametrize("target", [Target(), Target(CABLE, 1, 3)])
def test_uart_next_to_nios2_debug_node_connects(monkeypatch, target):
    simulator = SldSimulator(monkeypatch)
    simulator.hub(1, [NIOS2_DEBUG, node_record(instance=3)])
    simulator.link(1, 2, 2)
    actual, info = simulator.open(target)
    assert actual == Target(CABLE, 1, 3)
    assert info["node"]["address"] == 2 and info["tx_fifo_size"] == 16


@pytest.mark.parametrize("target", [Target(), Target(CABLE, 1, 0)])
def test_uart_next_to_sources_probes_and_niosv_debug_nodes_connects(monkeypatch, target):
    simulator = SldSimulator(monkeypatch)
    simulator.hub(1, [node_record(), SOURCES_PROBES, NIOSV_DEBUG])
    simulator.link(1, 1, 3)
    actual, info = simulator.open(target)
    assert actual == Target(CABLE, 1, 0)
    assert info["node"]["address"] == 1


def test_explicit_device_scans_only_that_device(monkeypatch):
    # Device 2 queues no vectors: any scan of it fails as an unexpected DR scan.
    simulator = SldSimulator(monkeypatch, devices=2)
    simulator.hub(1, [node_record(instance=5)])
    simulator.link(1, 1, 1)
    actual, _ = simulator.open(Target(CABLE, 1, None))
    assert actual == Target(CABLE, 1, 5)
    assert all(call[1] == 1 for call in simulator.chain.calls)


@pytest.mark.parametrize("blank", BLANK_HUBS)
def test_device_without_sld_hub_contributes_no_candidates(monkeypatch, blank):
    simulator = SldSimulator(monkeypatch, devices=2)
    simulator.hub(1, [node_record(instance=5)])
    simulator.raw_hub(2, blank)
    simulator.link(1, 1, 1)
    actual, _ = simulator.open(Target())
    assert actual == Target(CABLE, 1, 5)


@pytest.mark.parametrize(
    "word",
    [
        (1 << 27) | (0x6F << 8) | 5,  # not an Altera hub
        (2 << 27) | (0x6E << 8) | 5,  # unsupported hub version
        (1 << 27) | (0x6E << 8),  # zero instruction width
    ],
)
@pytest.mark.parametrize("explicit", [False, True])
def test_corrupt_hub_word_on_a_scanned_device_stays_fatal(monkeypatch, word, explicit):
    simulator = SldSimulator(monkeypatch, devices=2)
    if not explicit:
        simulator.hub(1, [node_record(instance=5)])
    simulator.raw_hub(2, word)
    with pytest.raises(TransportError, match="Incomplete UART scan at device 2") as error:
        simulator.open(Target(CABLE, 2, None) if explicit else Target())
    assert error.value.code == "target"
    assert ("--device" in str(error.value)) is not explicit


@pytest.mark.parametrize(
    "failure,code",
    [
        (usb.CableError(-4, "Cannot read cable: device disconnected", "connection"), "connection"),
        (atlantic.ProtocolError(-5, "Invalid 64-bit JTAG scan response"), "connection"),
        (
            jtag.JtagError("USB-Blaster returned an incomplete scan response", "connection"),
            "connection",
        ),
    ],
)
@pytest.mark.parametrize("explicit", [False, True])
def test_transport_failure_during_a_scan_stays_fatal_with_its_own_code(
    monkeypatch, failure, code, explicit
):
    simulator = SldSimulator(monkeypatch, devices=2)
    if not explicit:
        simulator.hub(1, [node_record(instance=5)])
    simulator.chain.expect(2, 64, 0, failure)
    with pytest.raises(type(failure)) as error:
        simulator.open(Target(CABLE, 2, None) if explicit else Target())
    assert error.value is failure
    assert error_fields(error.value) == {"code": code, "message": failure.args[-1]}


@pytest.mark.parametrize("blank", BLANK_HUBS)
def test_explicit_device_without_sld_hub_has_no_uart(monkeypatch, blank):
    simulator = SldSimulator(monkeypatch, devices=2)
    simulator.raw_hub(2, blank)
    with pytest.raises(TransportError) as error:
        simulator.open(Target(CABLE, 2, None))
    assert error.value.code == "target"
    assert "Incomplete" not in str(error.value)


def test_auto_selection_still_refuses_two_uarts(monkeypatch):
    simulator = SldSimulator(monkeypatch, devices=2)
    simulator.hub(1, [node_record(instance=0), NIOS2_DEBUG])
    simulator.hub(2, [node_record(instance=0)])
    with pytest.raises(TransportError) as error:
        simulator.open(Target())
    assert error.value.code == "target"
    simulator = SldSimulator(monkeypatch)
    simulator.hub(1, [node_record(instance=0), node_record(instance=1)])
    with pytest.raises(TransportError) as error:
        simulator.open(Target())
    assert error.value.code == "target"


def test_cable_selection_messages_name_the_cause_and_the_candidates(native):
    usb.UsbBlaster.__new__ = lambda cls, **kwargs: pytest.fail("opened a cable")
    first = native.descriptors[0]
    stale = CABLE.replace(":1:2:", ":1:3:")
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(stale, 1, 7), time.monotonic() + 1)
    assert str(error.value) == (
        f"Cable {stale} is not connected; run --list-cables and select a current ID."
    )
    native.descriptors.append(SimpleNamespace(pid=0x6002, bus=1, address=3, serial=""))
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(), time.monotonic() + 1)
    assert str(error.value) == (
        f"Several JTAG cables found: {CABLE}, usbblaster:6002:1:3:-. Select one with --cable."
    )
    native.descriptors[:] = []
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(), time.monotonic() + 1)
    assert str(error.value) == "No JTAG cable found."
    assert error.value.code == "target"
    native.descriptors[:] = [first]
    with pytest.raises(pytest.fail.Exception, match="opened a cable"):
        native.engine.open(Target(), time.monotonic() + 1)


@pytest.mark.parametrize("pid", [0x6010, 0x6810])
def test_usb_blaster_ii_is_reported_as_detected_but_unsupported(native, pid):
    native.descriptors[:] = [SimpleNamespace(pid=pid, bus=1, address=4, serial="II")]
    assert native.engine.enumerate(time.monotonic() + 1) == []
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(), time.monotonic() + 1)
    assert str(error.value) == (
        "No JTAG cable found. A USB-Blaster II was detected; "
        "the macOS driver supports USB-Blaster (I) only."
    )


def test_uart_selection_messages_name_the_cause_and_the_candidates(native):
    native.records[2] = [replace(native.node, device_nr=2, instance_nr=0)]
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(), time.monotonic() + 1)
    assert str(error.value) == (
        "Several JTAG UARTs found: device 1 instance 7, device 2 instance 0. "
        "Select one with --device and --instance."
    )
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(CABLE, 2, 7), time.monotonic() + 1)
    assert str(error.value) == (
        f"No JTAG UART with --instance 7 on {CABLE}; found: device 2 instance 0. "
        "Select one with --device and --instance."
    )
    native.records[1] = native.records[2] = []
    question = "is the FPGA programmed with a design that contains a JTAG UART?"
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(), time.monotonic() + 1)
    assert str(error.value) == f"No JTAG UART found on {CABLE}; {question}"
    with pytest.raises(TransportError) as error:
        native.engine.open(Target(CABLE, 2, None), time.monotonic() + 1)
    assert str(error.value) == f"No JTAG UART found on {CABLE} device 2; {question}"
    assert error.value.code == "target"


def test_stale_identity_and_duplicate_full_tuples_fail(native):
    with pytest.raises(TransportError):
        native.engine.open(Target(CABLE.replace(":1:2:", ":1:3:"), 1, 7), time.monotonic() + 1)
    native.descriptors.append(native.descriptors[0])
    with pytest.raises(TransportError, match="Duplicate physical"):
        native.engine.enumerate(time.monotonic() + 1)


@pytest.mark.parametrize(
    "failure,code",
    [
        (usb.CableError(-6, "Cannot open cable: unable to claim usb device"), "contention"),
        (usb.CableError(-6, "USB-Blaster cable is already in use: USB-Blaster"), "contention"),
        (usb.CableError(-4, "Selected USB-Blaster disappeared before open"), "driver"),
        (usb.CableError(-3, "No matching USB-Blaster I cable"), "driver"),
        (usb.CableError(-4, "Cannot read cable: usb bulk read failed", "connection"), "connection"),
        (usb.CableError(-4, "Cannot load /x/libftdi1.dylib: no such file", "library"), "library"),
        (usb.CableError(-4, "USB-Blaster operation timed out", "timeout"), "timeout"),
        (usb.CableError(-99, "unrecognized"), "native"),
        (
            atlantic.ProtocolError(-5, "Atlantic response is missing its framing marker"),
            "connection",
        ),
        (atlantic.ProtocolError(-8, "Atlantic node device/instance is out of range"), "target"),
        (atlantic.ProtocolError(-9, "Unsupported Atlantic node identifier/version"), "target"),
        (jtag.JtagError("Unsupported non-Intel/Altera TAP IDCODE 0x12345679"), "target"),
        (jtag.JtagError("No JTAG device answered", "connection"), "connection"),
        (
            TransportError("Cable identity changed during open.", code="target_mismatch"),
            "target_mismatch",
        ),
        (OSError("plain"), "native"),
        (ValueError("invalid native exchange result"), "native"),
    ],
)
def test_engine_failures_map_to_the_shared_error_codes(failure, code):
    assert error_fields(failure) == {"code": code, "message": failure.args[-1]}
    assert "Errno" not in str(failure)


def test_error_message_is_never_empty_and_bounded_after_json_escaping():
    assert error_fields(RuntimeError()) == {"code": "native", "message": "RuntimeError"}
    assert error_fields(OSError("x" * 5000))["message"] == "x" * 1024
    for text in ("日" * 5000, '"' * 5000, "\x00" * 5000):
        message = error_fields(OSError(text))["message"]
        assert message and text.startswith(message)
        assert len(json.dumps(message)) <= MESSAGE_LIMIT


class RawScheduler:
    """Unconsumed finite output pipe for storage and parser negative controls."""

    def __init__(self, peer=None):
        if os.name != "posix":
            pytest.skip("Mac worker requires POSIX selectable pipes")
        self.peer = peer or FinitePeer()
        self.child_input, self.input = os.pipe()
        self.output, self.child_output = os.pipe()
        os.set_blocking(self.output, False)
        self.worker = Worker(
            self.child_input,
            self.child_output,
            engine_factory=lambda: self.peer,
            poll_interval=0.0001,
        )
        self.error = None
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        try:
            self.worker.run()
        except Exception as exc:
            self.error = exc
        finally:
            os.close(self.child_input)
            os.close(self.child_output)
            self.done.set()

    def send(self, request_id, operation, **fields):
        self.raw(
            (
                json.dumps({"v": 1, "epoch": "a" * 32, "id": request_id, "op": operation, **fields})
                + "\n"
            ).encode()
        )

    def raw(self, data):
        os.write(self.input, data)

    async def __aenter__(self):
        self.thread.start()
        return self

    async def __aexit__(self, *args):
        self.peer.unblock()
        os.close(self.input)
        async with asyncio.timeout(2):
            while not self.done.is_set():
                try:
                    os.read(self.output, 32768)
                except BlockingIOError:
                    pass
                await asyncio.sleep(0.001)
        os.close(self.output)
        await asyncio.to_thread(self.thread.join, 1)


@pytest.mark.parametrize("mode", ["suffix", "zero", "zero_rx", "idle_rx"])
def test_run_admits_suffixes_immediately_but_paces_zero_progress_and_idle_rx(monkeypatch, mode):
    clock = Clock()
    commands = collections.deque()
    frames = []
    operations = {}
    payload = b"abcdefg"
    offset = 0

    def send(operation, **fields):
        request_id = len(operations) + 1
        operations[request_id] = operation
        commands.append(
            (
                json.dumps({"v": 1, "epoch": "a" * 32, "id": request_id, "op": operation, **fields})
                + "\n"
            ).encode()
        )

    class Peer(FinitePeer):
        tx_fifo_size = 4

        def __init__(self):
            super().__init__(writable=True)
            self.calls = []
            self.native_bytes = bytearray()

        def exchange(self, data, read_capacity):
            self.calls.append((clock.now, data, read_capacity))
            count = min(2, len(data)) if mode == "suffix" else 0
            received = b"R" if mode in {"zero_rx", "idle_rx"} and read_capacity else b""
            self.native_bytes.extend(data[:count])
            if mode == "idle_rx" and len(self.calls) == 3:
                send("close")
            return count, received

    class Selector:
        def __init__(self):
            self.registered = {}
            self.turns = 0

        def register(self, fd, event):
            self.registered[fd] = event

        def unregister(self, fd):
            del self.registered[fd]

        def select(self, timeout):
            self.turns += 1
            assert self.turns < 100, "scheduler busy-spun without advancing its polling clock"
            if commands and 101 in self.registered:
                return [(SimpleNamespace(fd=101), worker_module.selectors.EVENT_READ)]
            if 102 in self.registered:
                return [(SimpleNamespace(fd=102), worker_module.selectors.EVENT_WRITE)]
            clock.now += timeout
            return []

        def close(self):
            pass

    def write(fd, data):
        nonlocal offset
        assert fd == 102
        frame = json.loads(data)
        frames.append(frame)
        if frame["event"] == "terminal" and operations[frame["id"]] == "write":
            if mode == "suffix":
                assert frame["ok"] and frame["result"] > 0
                offset += frame["result"]
                if offset < len(payload):
                    send("write", data=payload[offset:].hex(), timeout=1)
                else:
                    send("close")
            else:
                assert frame["error"]["code"] == "timeout"
                assert frame["accepted"] == 0 and not frame["uncertain"]
                send("close")
        return len(data)

    peer = Peer()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(worker_module.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(os, "set_blocking", lambda fd, blocking: None)
    monkeypatch.setattr(os, "read", lambda fd, maximum: commands.popleft())
    monkeypatch.setattr(os, "write", write)
    worker = Worker(101, 102, engine_factory=lambda: peer, poll_interval=0.01)
    send("connect", target=vars(Target()), timeout=1)
    send("credit", count=3)
    if mode != "idle_rx":
        send("write", data=payload.hex(), timeout=1 if mode == "suffix" else 0.025)

    worker.run()

    if mode == "suffix":
        assert offset == len(payload) and bytes(peer.native_bytes) == payload
        assert [data for _, data, _ in peer.calls] == [
            payload[start : start + peer.tx_fifo_size] for start in (0, 2, 4, 6)
        ]
        assert [when for when, _, _ in peer.calls] == [0] * 4
    else:
        assert [when for when, _, _ in peer.calls] == pytest.approx([0, 0.01, 0.02])
        assert not peer.native_bytes
        assert sum(frame["event"] == "rx" for frame in frames) == (
            3 if mode in {"zero_rx", "idle_rx"} else 0
        )
    assert peer.closed and worker.closing


async def test_actual_scheduler_output_backpressure_is_bounded_and_stops_native_entry():
    peer = FinitePeer(capacity=WINDOW)
    peer.fifo = collections.deque(b"x" * WINDOW)
    async with RawScheduler(peer) as raw:
        raw.send(1, "connect", target=vars(Target()), timeout=1)
        raw.send(2, "credit", count=WINDOW)
        async with asyncio.timeout(2):
            # Match the scheduler's actual reservation barrier: with at most
            # one encoded byte of room, no decoded RX byte can be requested.
            # A looser threshold races the final legal exchange on Linux.
            while raw.worker.output_size < OUTPUT_LIMIT - 4096 - 257:
                await asyncio.sleep(0.001)
        snapshot = peer.received
        await asyncio.sleep(0.02)
        assert peer.received == snapshot
        assert raw.worker.output_size <= OUTPUT_LIMIT
        assert raw.worker.high_water["rx"] <= 256
        assert raw.worker.credit + peer.received == WINDOW


@pytest.mark.parametrize(
    "data",
    [b"x" * LINE_LIMIT, b"{}\n", b"stdout native noise\n", b'{"v":true}\n', b'{"v":1,"v":1}\n'],
)
async def test_actual_scheduler_rejects_malformed_or_unterminated_input(data):
    async with RawScheduler() as raw:
        # Chunked writes avoid relying on the OS pipe having a 16-KiB capacity.
        for offset in range(0, len(data), 4096):
            raw.raw(data[offset : offset + 4096])
            await asyncio.sleep(0)
        assert await asyncio.to_thread(raw.done.wait, 1)
        assert raw.error is not None
        assert raw.worker.high_water["assembly"] <= LINE_LIMIT


async def test_credit_overgrant_is_fatal_in_real_scheduler():
    async with RawScheduler() as raw:
        raw.send(1, "connect", target=vars(Target()), timeout=1)
        raw.send(2, "credit", count=WINDOW)
        raw.send(3, "credit", count=1)
        assert await asyncio.to_thread(raw.done.wait, 1)
        assert isinstance(raw.error, ValueError)


async def test_control_flood_is_processed_in_bounded_turns():
    async with RawScheduler() as raw:
        raw.send(1, "connect", target=vars(Target()), timeout=1)
        for request_id in range(2, 102):
            raw.send(request_id, "credit", count=0)
            await asyncio.sleep(0)
        async with asyncio.timeout(1):
            while raw.worker.last_id != 101:
                await asyncio.sleep(0.001)
        assert raw.worker.high_water["controls"] <= CONTROL_LIMIT
        assert raw.worker.high_water["assembly"] <= LINE_LIMIT


async def test_only_operations_the_client_sends_are_accepted():
    # A write stays active between exchanges; the client stops one with "close".
    peer = FinitePeer(capacity=0)
    async with RawScheduler(peer) as raw:
        raw.send(1, "connect", target=vars(Target()), timeout=1)
        raw.send(2, "write", data="00", timeout=1)
        async with asyncio.timeout(1):
            while raw.worker.active is None:
                await asyncio.sleep(0.001)
        raw.send(3, "cancel", request=2)
        assert await asyncio.to_thread(raw.done.wait, 1)
        assert isinstance(raw.error, ValueError) and "invalid command schema" in str(raw.error)


async def test_duplicate_command_id_rejected():
    async with RawScheduler() as raw:
        raw.send(1, "connect", target=vars(Target()), timeout=1)
        raw.send(1, "credit", count=0)
        assert await asyncio.to_thread(raw.done.wait, 1)
        assert isinstance(raw.error, ValueError)


@pytest.mark.parametrize(
    "fault",
    [
        "bool",
        "backwards",
        "duplicate",
        "wrong_id",
        "wrong_epoch",
        "disagree",
        "malformed_json",
        "oversized",
        "unterminated",
        "stdout_noise",
        "bad_hex",
        "excess_rx",
        "unknown_event",
        "duplicate_json_field",
    ],
)
async def test_protocol_failures_keep_only_valid_observed_prefix(fault):
    class FaultWorker(Worker):
        def _terminal(self, request_id, **fields):
            if self.active is None:
                return super()._terminal(request_id, **fields)
            frame = {
                "v": 1,
                "epoch": self.epoch,
                "id": request_id,
                "event": "terminal",
                "ok": False,
                "result": None,
                "error": {"code": "native", "message": "injected"},
                "accepted": 3,
                "uncertain": True,
            }
            if fault in {"bool", "backwards", "duplicate"}:
                frame = {
                    "v": 1,
                    "epoch": self.epoch,
                    "id": request_id,
                    "event": "accepted",
                    "accepted": {"bool": True, "backwards": 1, "duplicate": 3}[fault],
                }
            elif fault == "wrong_id":
                frame["id"] += 100
            elif fault == "wrong_epoch":
                frame["epoch"] = "b" * 32
            elif fault == "disagree":
                frame["accepted"] = 4
            elif fault in {"bad_hex", "excess_rx"}:
                frame = {
                    "v": 1,
                    "epoch": self.epoch,
                    "id": 0,
                    "event": "rx",
                    "sequence": 1,
                    "data": "x0" if fault == "bad_hex" else "00" * 257,
                }
            elif fault == "unknown_event":
                frame["event"] = "unrecognized"
            data = (json.dumps(frame) + "\n").encode()
            if fault == "malformed_json":
                data = b"{bad json}\n"
            elif fault == "oversized":
                data = b"x" * (LINE_LIMIT + 1) + b"\n"
            elif fault == "unterminated":
                data = b"x" * LINE_LIMIT
            elif fault == "stdout_noise":
                data = b"native diagnostic on protocol stdout\n"
            elif fault == "duplicate_json_field":
                data = b'{"v":1,"v":1}\n'
            # Deliberate fault injection bypasses the production output checks.
            self.output.append(data)
            self.output_size += len(data)
            self.closing = True

    peer = FinitePeer(writable=True, fail_after=3)
    async with WorkerHarness(peer, worker_factory=FaultWorker) as harness:
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"abcdef", 1)
        assert error.value.accepted == 3
        assert error.value.uncertain
        assert peer.accepted == 3
        assert harness.transport._process is None


async def test_duplicate_terminal_is_fatal_not_second_success():
    class DuplicateWorker(Worker):
        def _terminal(self, request_id, **fields):
            super()._terminal(request_id, **fields)
            if self.active is not None:
                super()._terminal(request_id, **fields)

    async with WorkerHarness(FinitePeer(writable=True), worker_factory=DuplicateWorker) as harness:
        try:
            await harness.transport.write(b"x", 1)
        except TransportError as error:
            assert error.accepted == 1 and not error.uncertain
        async with asyncio.timeout(1):
            while harness.transport._failure is None:
                await asyncio.sleep(0)
        assert "duplicate" in str(harness.transport._failure)
        await harness.transport.close()


@pytest.fixture
def exchange_clock(monkeypatch):
    """Real worker/engine/USB deadlines with only native functions replaced."""
    clock = Clock()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    cable = usb.UsbBlaster(_resolved=FIRST)
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.02)
    fake.read_plan = [b"r"] * 6
    engine = NativeEngine()
    engine.transport = cable
    deadlines = []
    set_deadline = engine.set_deadline

    def record_deadline(deadline):
        deadlines.append(deadline)
        set_deadline(deadline)

    monkeypatch.setattr(engine, "set_deadline", record_deadline)

    class CompositeLink:
        tx_fifo_size = rx_fifo_size = 1

        def __init__(self):
            self.calls = []
            self.completed = 0

        def exchange(self, tx, read_capacity):
            self.calls.append((tx, read_capacity))
            # Model a composed Atlantic operation, not a deadline-blind peer:
            # every constituent exchange enforces the real USB deadline.
            for _ in range(3):
                assert cable.exchange(b"x", 1) == b"r"
                self.completed += 1
            return len(tx), b"R" if read_capacity else b""

    worker = Worker(0, 1)
    worker.engine = engine
    worker.link = CompositeLink()
    worker.epoch = "a" * 32

    def write(data, timeout):
        worker._command(
            {
                "v": 1,
                "epoch": worker.epoch,
                "id": worker.last_id + 1,
                "op": "write",
                "data": data.hex(),
                "timeout": timeout,
            }
        )

    def frames():
        return [json.loads(frame) for frame in worker.output]

    try:
        yield SimpleNamespace(
            worker=worker,
            cable=cable,
            fake=fake,
            clock=clock,
            deadlines=deadlines,
            write=write,
            frames=frames,
        )
    finally:
        engine.close()


def test_composed_exchange_can_exceed_native_field_timeout(exchange_clock):
    state = exchange_clock
    state.write(b"a", 0.5)

    assert state.worker._exchange()

    assert state.clock.now == pytest.approx(0.12)
    assert state.deadlines == [0.5]
    assert state.cable._deadline == 0.5
    assert state.worker.link.completed == 3
    assert state.worker.link.calls == [(b"a", 0)]
    progress, terminal = state.frames()
    assert progress["event"] == "accepted" and progress["accepted"] == 1
    assert terminal["event"] == "terminal" and terminal["ok"]
    assert terminal["result"] == terminal["accepted"] == 1
    assert not terminal["uncertain"]
    assert state.worker.active is None
    assert not state.worker.closing and state.cable._opened
    assert [kind for kind, _, _ in state.fake.io_calls] == ["write", "read"] * 3
    assert all(size == 1 for _, size, _ in state.fake.io_calls)
    assert all(1 <= timeout <= 100 for _, _, timeout in state.fake.io_calls)


def test_short_request_deadline_still_fail_closes_composed_exchange(exchange_clock):
    state = exchange_clock
    state.write(b"a", 0.09)

    state.worker._exchange()

    assert state.deadlines == [0.09]
    assert state.cable._deadline == 0.09
    assert state.clock.now == pytest.approx(0.10)
    assert state.worker.link.completed == 2
    terminal, fault = state.frames()
    assert terminal["event"] == "terminal" and not terminal["ok"]
    assert terminal["accepted"] == 0 and terminal["uncertain"]
    assert terminal["error"] == {"code": "timeout", "message": "USB-Blaster operation timed out"}
    assert fault == {
        "v": 1,
        "epoch": state.worker.epoch,
        "id": 0,
        "event": "fault",
        "error": terminal["error"],
    }
    assert state.worker.active is None
    assert state.worker.closing and not state.cable._opened
    state.fake.ftdi_usb_close.assert_called_once()
    state.fake.ftdi_free.assert_called_once()
    assert all(1 <= timeout <= 100 for _, _, timeout in state.fake.io_calls)


def test_partial_acceptance_finishes_after_progress_and_rx(exchange_clock):
    state = exchange_clock
    state.worker.credit = 1
    state.write(b"ab", 0.2)

    assert state.worker._exchange()

    assert state.clock.now == pytest.approx(0.12)
    assert state.deadlines == [0.2]
    assert state.worker.link.calls == [(b"a", 1)]
    progress, rx, terminal = state.frames()
    assert progress["event"] == "accepted" and progress["accepted"] == 1
    assert rx["event"] == "rx" and rx["data"] == b"R".hex()
    assert state.worker.credit == 0 and state.worker.sequence == 1
    assert terminal["event"] == "terminal" and terminal["ok"]
    assert terminal["result"] == terminal["accepted"] == 1
    assert not terminal["uncertain"] and terminal["id"] == progress["id"]
    assert state.worker.active is None
    assert not state.worker._exchange()  # No implicit retry of the pending suffix.
    assert state.worker.link.calls == [(b"a", 1)]
    assert not state.worker.closing and state.cable._opened


def test_slow_steady_progress_uses_a_new_deadline_for_each_suffix_request(exchange_clock):
    state = exchange_clock
    state.fake.read_plan = [b"r"] * 9
    payload = b"abc"
    accepted = 0
    while accepted < len(payload):
        state.write(payload[accepted:], 0.2)
        assert state.worker._exchange()
        assert state.worker.active is None
        terminal = state.frames()[-1]
        assert terminal["ok"] and not terminal["uncertain"]
        accepted += terminal["result"]

    assert accepted == len(payload)
    assert state.clock.now == pytest.approx(0.36)
    assert state.deadlines == pytest.approx([0.2, 0.32, 0.44])
    assert state.worker.link.calls == [(b"a", 0), (b"b", 0), (b"c", 0)]
    assert [frame["accepted"] for frame in state.frames()] == [1] * 6
    assert not state.worker.closing and state.cable._opened


@pytest.mark.parametrize("receive", [False, True])
def test_zero_acceptance_keeps_deadline_even_with_rx(exchange_clock, receive):
    state = exchange_clock
    calls = []

    def stalled(tx, read_capacity):
        calls.append((tx, read_capacity))
        state.clock.now += 0.08
        return 0, b"R" if receive else b""

    state.worker.link.exchange = stalled
    state.worker.credit = 3 if receive else 0
    state.write(b"ab", 0.2)
    for _ in range(3):
        assert bool(state.worker._exchange()) is receive
        assert state.worker.active["deadline"] == 0.2
        assert state.worker.active["accepted"] == 0
    state.worker._exchange()

    assert state.deadlines == [0.2] * 3
    assert calls == [(b"a", 1 if receive else 0)] * 3
    frames = state.frames()
    expected_events = ["rx"] * (3 if receive else 0) + ["terminal"]
    assert [frame["event"] for frame in frames] == expected_events
    terminal = frames[-1]
    assert not terminal["ok"] and terminal["error"]["code"] == "timeout"
    assert terminal["accepted"] == 0 and not terminal["uncertain"]
    assert state.worker.credit == 0
    assert state.worker.active is None and not state.worker.closing


def test_failure_on_suffix_does_not_replay_an_accepted_request(exchange_clock):
    state = exchange_clock
    state.write(b"ab", 0.2)
    assert state.worker._exchange()
    state.fake.read_plan = [-1]
    state.write(b"b", 0.2)

    state.worker._exchange()

    assert state.worker.link.calls == [(b"a", 0), (b"b", 0)]
    progress, completed, failed, fault = state.frames()
    assert progress["accepted"] == completed["result"] == 1
    assert completed["ok"] and not completed["uncertain"]
    assert failed["id"] != completed["id"]
    assert failed["accepted"] == 0 and failed["uncertain"] and not failed["ok"]
    assert failed["error"] == fault["error"]
    assert state.worker.active is None and state.worker.closing
    state.fake.ftdi_usb_close.assert_called_once()
    state.fake.ftdi_free.assert_called_once()


def test_idle_rx_gets_fresh_finite_operation_deadline(exchange_clock):
    state = exchange_clock
    state.clock.now = 7.0
    state.worker.credit = 2

    for sequence in (1, 2):
        started = state.clock.now
        assert state.worker._exchange()
        assert state.clock.now - started == pytest.approx(0.12)
        assert started < state.deadlines[-1] <= started + 3.0
        assert state.cable._deadline == state.deadlines[-1]
        assert state.worker.credit == 2 - sequence

    assert state.deadlines == pytest.approx([10.0, 10.12])
    assert state.worker.link.completed == 6
    assert state.worker.link.calls == [(b"", 1), (b"", 1)]
    frames = state.frames()
    assert [frame["event"] for frame in frames] == ["rx", "rx"]
    assert [frame["sequence"] for frame in frames] == [1, 2]
    assert all(frame["id"] == 0 and frame["data"] == b"R".hex() for frame in frames)
    assert state.worker.active is None
    assert not state.worker.closing and state.cable._opened
    assert all(size == 1 for kind, size, _ in state.fake.io_calls if kind == "read")
    assert all(1 <= timeout <= 100 for _, _, timeout in state.fake.io_calls)


def test_idle_native_failure_emits_a_fault_record_and_fail_closes(exchange_clock):
    state = exchange_clock
    state.worker.credit = 1
    state.fake.read_plan = [-1]

    state.worker._exchange()

    assert state.frames() == [
        {
            "v": 1,
            "epoch": state.worker.epoch,
            "id": 0,
            "event": "fault",
            "error": {"code": "connection", "message": "Cannot read cable: device disconnected"},
        }
    ]
    assert state.worker.closing and not state.cable._opened
    state.fake.ftdi_usb_close.assert_called_once()


def test_terminal_and_fault_records_fit_the_control_reserve(exchange_clock):
    state = exchange_clock
    state.write(b"a", 0.5)

    def fail(tx, read_capacity):
        raise OSError("é" * 5000)

    state.worker.link.exchange = fail
    # The largest backlog with which the scheduler still enters native code.
    state.worker.output_size = OUTPUT_LIMIT - CONTROL_RESERVE

    state.worker._exchange()

    terminal, fault = state.frames()
    assert terminal["event"] == "terminal" and fault["event"] == "fault"
    assert terminal["error"] == fault["error"] and terminal["error"]["code"] == "native"
    assert state.worker.output_size <= OUTPUT_LIMIT
    assert all(len(frame) <= LINE_LIMIT for frame in state.worker.output)


def test_expired_write_does_not_enter_engine_or_native_exchange(exchange_clock):
    state = exchange_clock
    state.write(b"a", 0.5)
    state.clock.now = 0.5

    state.worker._exchange()

    assert not state.deadlines
    assert not state.worker.link.calls
    assert not state.fake.io_calls
    (terminal,) = state.frames()
    assert terminal["event"] == "terminal" and not terminal["ok"]
    assert terminal["error"]["code"] == "timeout"
    assert terminal["accepted"] == 0 and not terminal["uncertain"]
    assert state.worker.active is None
    assert not state.worker.closing and state.cable._opened


def _recorded(fake):
    write = fake.ftdi_write_data

    def recorded(ctx, buffer, size):
        fake.events.append(("write", bytes(buffer[:size])))
        return write(ctx, buffer, size)

    fake.ftdi_write_data = recorded
    return len(fake.events)


def _close_command(worker, request_id=1):
    worker._command({"v": 1, "epoch": worker.epoch, "id": request_id, "op": "close"})


def _closed_terminal(state, request_id=1):
    return {
        "v": 1,
        "epoch": state.worker.epoch,
        "id": request_id,
        "event": "terminal",
        "ok": True,
        "result": None,
        "error": None,
        "accepted": 0,
        "uncertain": False,
    }


def test_cooperative_close_releases_the_outputs_then_closes_the_cable(exchange_clock):
    state = exchange_clock
    before = _recorded(state.fake)
    # The last exchange's deadline has passed by the time the session disconnects.
    state.cable.set_deadline(state.clock.now + 1)
    state.clock.now += 30
    _close_command(state.worker)
    assert bytes(state.fake.writes) == b"\x0c"
    assert state.fake.events[before:] == [("write", b"\x0c"), "close", "free"]
    assert state.frames() == [_closed_terminal(state)]
    assert state.worker.closing and state.worker.engine.transport is None
    # run() closes the engine again on its way out: nothing further is sent.
    state.worker.engine.close()
    assert state.fake.events[before:] == [("write", b"\x0c"), "close", "free"]


def test_end_of_input_releases_the_outputs_like_a_close_request(exchange_clock):
    state = exchange_clock
    before = _recorded(state.fake)
    state.worker.engine.close()  # what run() does once the parent's pipe ends
    assert state.fake.events[before:] == [("write", b"\x0c"), "close", "free"]


@pytest.mark.parametrize("plan", [[-1], [0] * 1000])
def test_close_completes_when_the_final_write_fails_or_stalls(exchange_clock, plan):
    state = exchange_clock
    before = _recorded(state.fake)
    state.fake.write_plan = list(plan)
    started = state.clock.now
    _close_command(state.worker)
    # Best effort: the request still ends with a successful terminal record.
    assert state.frames() == [_closed_terminal(state)]
    assert not state.fake.writes and not state.cable._opened
    assert [event for event in state.fake.events[before:] if isinstance(event, str)] == [
        "close",
        "free",
    ]
    state.fake.ftdi_usb_close.assert_called_once()
    assert state.clock.now - started <= jtag.RELEASE_TIMEOUT + 0.03


def test_failed_link_is_closed_without_a_release_write(exchange_clock):
    state = exchange_clock
    state.worker.credit = 1
    state.fake.read_plan = [-1]
    before = _recorded(state.fake)
    state.worker._exchange()
    assert state.worker.closing and not state.cable._opened
    # The abnormal stop is as before: the failed read is the last transfer, the
    # device is closed at once, and no byte follows.
    assert state.fake.io_calls[-1][0] == "read"
    events = state.fake.events[before:]
    assert events[-2:] == ["close", "free"] and b"\x0c" not in bytes(state.fake.writes)
    assert all(event[0] == "write" for event in events[:-2])
    state.worker.engine.close()  # the scheduler's exit after the fault record
    assert state.fake.events[before:] == events and state.fake.io_calls[-1][0] == "read"
    state.fake.ftdi_usb_close.assert_called_once()
    assert [frame["event"] for frame in state.frames()] == ["fault"]


def test_discovery_only_engine_never_opens_or_writes_a_cable(monkeypatch):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    engine = NativeEngine()
    assert engine.enumerate(time.monotonic() + 1) == [FIRST]
    engine.close()
    assert engine.transport is None
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_usb_close.assert_not_called()
    assert not fake.writes and not fake.io_calls


def test_failed_chain_scan_still_releases_the_outputs_of_the_open_cable(monkeypatch):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)

    def unanswered(cable):
        raise jtag.JtagError("No JTAG device answered (TDO stuck high)", "connection")

    monkeypatch.setattr(jtag, "JtagChain", unanswered)
    engine = NativeEngine()
    with pytest.raises(jtag.JtagError, match="No JTAG device answered"):
        engine.open(Target(), time.monotonic() + 1)
    before = _recorded(fake)
    engine.close()
    # The cable itself works: it stops driving a board that did not answer.
    assert fake.events[before:] == [("write", b"\x0c"), "close", "free"]
