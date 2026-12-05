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
from test_macos_engine import Clock, FakeFtdi

from juart.backends import _macos_atlantic as atlantic
from juart.backends import _macos_jtag as jtag
from juart.backends import _macos_usbblaster as usb
from juart.backends._macos_worker import (
    CONTROL_LIMIT,
    LINE_LIMIT,
    OUTPUT_LIMIT,
    WINDOW,
    NativeEngine,
    Worker,
    cable_id,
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


def test_incomplete_scan_not_suppressed_when_another_device_matches(native, monkeypatch):
    def scan(chain, device, *, strict):
        assert strict
        if device == 2:
            raise atlantic.ProtocolError(-9, "unreadable hub")
        return native.records[1]

    monkeypatch.setattr(atlantic, "_device_nodes", scan)
    with pytest.raises(TransportError, match="Incomplete UART scan"):
        native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)


def test_unsupported_atlantic_version_is_not_silently_skipped(native):
    native.records[2] = [replace(native.node, device_nr=2, version=2)]
    with pytest.raises(TransportError, match="Unsupported Atlantic"):
        native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)


@pytest.mark.parametrize("node_type", [0x01, 0x7F, 0xFF])
def test_unclassified_record_rejects_even_explicit_visible_uart(native, node_type):
    native.records[1].append(replace(native.node, address=2, idcode=(node_type << 11) | 0x06E))
    with pytest.raises(TransportError, match="Unclassified SLD node"):
        native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)


@pytest.mark.parametrize("node_type", [0x00, 0x03, 0x04, 0x08, 0x84])
def test_documented_terminal_leaf_does_not_hide_visible_uart(native, node_type):
    native.records[1].append(replace(native.node, address=2, idcode=(node_type << 11) | 0x06E))
    _, actual, _ = native.engine.open(Target(CABLE, 1, 7), time.monotonic() + 1)
    assert actual == Target(CABLE, 1, 7)


def test_stale_identity_and_duplicate_full_tuples_fail(native):
    with pytest.raises(TransportError):
        native.engine.open(Target(CABLE.replace(":1:2:", ":1:3:"), 1, 7), time.monotonic() + 1)
    native.descriptors.append(native.descriptors[0])
    with pytest.raises(TransportError, match="Duplicate physical"):
        native.engine.enumerate(time.monotonic() + 1)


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
    cable = usb.UsbBlaster()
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
                "id": 1,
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
    (terminal,) = state.frames()
    assert terminal["event"] == "terminal" and not terminal["ok"]
    assert terminal["accepted"] == 0 and terminal["uncertain"]
    assert terminal["error"]["code"] == "native"
    assert "timed out" in terminal["error"]["message"]
    assert state.worker.active is None
    assert state.worker.closing and not state.cable._opened
    state.fake.ftdi_usb_close.assert_called_once()
    state.fake.ftdi_free.assert_called_once()
    assert all(1 <= timeout <= 100 for _, _, timeout in state.fake.io_calls)


def test_partial_acceptance_keeps_original_deadline_for_next_batch(exchange_clock):
    state = exchange_clock
    state.write(b"ab", 0.2)

    assert state.worker._exchange()
    assert state.clock.now == pytest.approx(0.12)
    assert state.worker.active["accepted"] == 1
    assert state.worker.active["deadline"] == 0.2
    assert not state.worker.closing and state.cable._opened

    state.worker._exchange()

    assert state.deadlines == [0.2, 0.2]
    assert state.cable._deadline == 0.2
    assert state.worker.link.calls == [(b"a", 0), (b"b", 0)]
    assert state.worker.link.completed < 6
    assert all(1 <= timeout <= 100 for _, _, timeout in state.fake.io_calls)
    progress, terminal = state.frames()
    assert progress["event"] == "accepted" and progress["accepted"] == 1
    assert terminal["event"] == "terminal" and not terminal["ok"]
    assert terminal["accepted"] == 1 and terminal["uncertain"]
    assert "timed out" in terminal["error"]["message"]
    assert state.worker.active is None
    assert state.worker.closing and not state.cable._opened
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
