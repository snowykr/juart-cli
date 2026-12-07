"""Direct client + actual scheduler over finite OS pipes; never native USB.

WorkerHarness is reusable by Session tests. Its only injection is the protected
_spawn override in PipeTransport; production has no fake selection flag.
"""

import asyncio
import collections
import gc
import json
import os
import select
import threading
import time
from types import SimpleNamespace

import pytest

from juart.backends import _macos_atlantic as atlantic
from juart.backends import _macos_jtag as jtag
from juart.backends import _macos_usbblaster as usb
from juart.backends import macos
from juart.backends._macos_worker import WINDOW, Worker
from juart.backends.base import Target, TransportError
from juart.session import Session

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Mac worker requires POSIX selectable pipes"
)

CABLE = "usbblaster:6001:1:2:66616b65"
SELECTED = Target(CABLE, 1, 7)


class FinitePeer:
    """Finite echo FIFO, with bounded model-only trace and explicit witnesses."""

    tx_fifo_size = 64
    rx_fifo_size = 64

    def __init__(self, capacity=64, *, writable=False, fail_after=None):
        self.capacity = capacity
        self.writable = writable
        self.fifo = collections.deque()
        self.trace = collections.deque(maxlen=4096)
        self.accepted = 0
        self.received = 0
        self.fail_after = fail_after
        self.blocked = threading.Event()
        self.entered = threading.Event()
        self.before_native = None
        self.after_native = None
        self.releases = []
        self.closed = False
        self.fault = None
        self.deadlines = collections.deque(maxlen=256)

    def enumerate(self, deadline):
        return [SimpleNamespace(pid=0x6001, bus=1, address=2, serial="fake")]

    def open(self, target, deadline):
        if any(
            value is not None and value != getattr(SELECTED, key)
            for key, value in vars(target).items()
        ):
            raise TransportError("No matching current fake Target.", code="target")
        return (
            self,
            SELECTED,
            {
                "tx_fifo_size": self.tx_fifo_size,
                "rx_fifo_size": self.rx_fifo_size,
                "chain_idcodes": ["02b050dd"],
                "node": {
                    "device_nr": 1,
                    "instance_nr": 7,
                    "address": 1,
                    "vir_width": 5,
                    "total_vir_width": 7,
                    "version": 1,
                    "idcode": 0x4006E,
                },
            },
        )

    def set_deadline(self, deadline):
        self.deadlines.append(deadline)

    def exchange(self, data, read_capacity):
        self.entered.set()
        if self.before_native is not None:
            self.before_native.wait(5)
        if self.fault is not None:
            raise self.fault
        if data and self.fail_after is not None and self.accepted >= self.fail_after:
            raise OSError("injected invalid native response")
        received = bytes(self.fifo.popleft() for _ in range(min(read_capacity, len(self.fifo))))
        count = min(len(data), len(data) if self.writable else self.capacity - len(self.fifo))
        if self.fail_after is not None:
            count = min(count, self.fail_after - self.accepted)
        if not self.writable:
            self.fifo.extend(data[:count])
        self.accepted += count
        self.received += len(received)
        self.trace.append((len(data), read_capacity, count, len(received)))
        if data and not count:
            self.blocked.set()
        if self.after_native is not None:
            self.after_native.wait(5)
        return count, received

    def close(self):
        self.closed = True

    def unblock(self):
        for gate in (self.before_native, self.after_native, *self.releases):
            if gate is not None:
                gate.set()


class ModelCrash(BaseException):
    """Abrupt model process death; production worker exception handlers cannot catch it."""


class ThreadProcess:
    """Wait/reap oracle for a scheduler thread, not a fake protocol responder."""

    def __init__(self, stdin, stdout, peer, done):
        self.stdin, self.stdout, self.peer, self.done = stdin, stdout, peer, done
        self.pid = 12345
        self.returncode = None
        self.kill_error = None
        self.wait_error = False
        self.killed = False

    def kill(self):
        if self.kill_error is not None:
            raise self.kill_error
        self.killed = True
        self.peer.unblock()
        self.stdin.close()

    async def wait(self):
        if self.wait_error:
            await asyncio.Future()
        await self.done.wait()
        return self.returncode


class PipeTransport(macos.MacOSTransport):
    def __init__(self, harness, **kwargs):
        super().__init__(**kwargs)
        self.harness = harness

    async def _spawn(self, deadline):
        if os.name != "posix":
            pytest.skip("Mac worker requires POSIX selectable pipes")
        harness = self.harness
        loop = asyncio.get_running_loop()
        child_input, parent_output = os.pipe()
        parent_input, child_output = os.pipe()
        reader = asyncio.StreamReader(limit=16384)
        read_protocol = asyncio.StreamReaderProtocol(reader)
        read_transport, _ = await loop.connect_read_pipe(
            lambda: read_protocol, os.fdopen(parent_input, "rb", buffering=0)
        )
        write_protocol = asyncio.streams.FlowControlMixin(loop=loop)
        write_transport, _ = await loop.connect_write_pipe(
            lambda: write_protocol, os.fdopen(parent_output, "wb", buffering=0)
        )
        writer = asyncio.StreamWriter(write_transport, write_protocol, None, loop)
        writer.transport.set_write_buffer_limits(high=16384, low=4096)
        done = asyncio.Event()
        process = harness.process_factory(writer, reader, harness.peer, done)
        harness.process = process
        harness.read_transport = read_transport
        worker = harness.worker_factory(
            child_input, child_output, engine_factory=lambda: harness.peer, poll_interval=0.0001
        )
        harness.worker = worker

        def run():
            try:
                worker.run()
            except (Exception, ModelCrash) as exc:
                harness.worker_error = exc
            finally:
                os.close(child_input)
                os.close(child_output)
                process.returncode = -9 if process.killed else 0
                loop.call_soon_threadsafe(done.set)

        harness.thread = threading.Thread(target=run, daemon=True)
        harness.thread.start()
        self._process = process
        self._receiver = asyncio.create_task(self._receive())


class WorkerHarness:
    process_factory = ThreadProcess

    def __init__(self, peer=None, *, worker_factory=Worker, **options):
        self.peer = peer or FinitePeer()
        self.worker_factory = worker_factory
        self.worker_error = None
        self.worker = self.process = self.thread = self.read_transport = None
        self.transport = PipeTransport(self, **options)

    async def __aenter__(self):
        await self.transport.connect(Target())
        return self

    async def __aexit__(self, *args):
        self.peer.unblock()
        if self.process is not None:
            self.process.kill_error = None
            self.process.wait_error = False
        await self.transport.close()
        if self.read_transport is not None:
            self.read_transport.close()
        if self.thread is not None:
            await asyncio.to_thread(self.thread.join, 1)
            assert not self.thread.is_alive()

    async def wait_full(self):
        async with asyncio.timeout(3):
            while len(self.transport._ring) != WINDOW or self.transport._entitlement != 0:
                await asyncio.sleep(0.001)

    async def prefill(self):
        # Exactly one ring, no consumer. Each confirmed healthy suffix is new
        # submission, never automatic retry across an uncertain operation.
        payload = bytes(range(256)) * (WINDOW // 256)
        offset = 0
        while offset < len(payload):
            offset += await self.transport.write(payload[offset : offset + 4096], 3)
        await self.wait_full()
        return payload


# These are fake-engine/model observations, never FPGA telemetry. Each boundary
# holds the real scheduler thread until a simulated SIGKILL unwinds it. In
# particular, killing BEFORE native must not release the call into an ACK.
FAULT_BARRIERS = ("before_native", "after_return", "after_flush", "before_terminal")
FAULT_PREFIXES = (0, 1, 3, 63, 64, 65, 256, 4096)
FAULT_KINDS = ("kill", "cancel", "timeout")
DIRECT_FAULT_CASES = [
    pytest.param(boundary, prefix, id=f"{boundary}-{prefix}")
    for boundary in FAULT_BARRIERS
    for prefix in FAULT_PREFIXES
    # Zero has no progress record to flush.
    if not (boundary == "after_flush" and prefix == 0)
]
SESSION_FAULT_CASES = [
    pytest.param(boundary, prefix, id=f"{boundary}-{prefix}")
    for boundary in FAULT_BARRIERS
    for prefix in FAULT_PREFIXES
    if not (boundary == "after_flush" and prefix == 0)
]


def tagged_payload(tag, length):
    """Position-bearing, printable model stream, including no hardware 0x04."""
    stream = b"".join(f"<{tag}:{index:04x}>".encode() for index in range(length))
    return stream[:length]


class CrashBarrier:
    def __init__(self, boundary, prefix):
        self.boundary, self.prefix = boundary, prefix
        self.reached = threading.Event()
        self.crashed = threading.Event()

    def hold(self):
        self.reached.set()
        if not self.crashed.wait(10):
            raise AssertionError("fault did not terminate the held model process")
        raise ModelCrash(f"model SIGKILL at {self.boundary}/{self.prefix}")


class ModelProvenance:
    """Independent native byte counters/tags and validated client evidence."""

    def __init__(self):
        self.submissions = []
        self.native = []
        self.observed = {}

    def accepted_bytes(self, epoch):
        return b"".join(data for owner, data in self.native if owner == epoch)

    def submitted_chunks(self, epoch):
        return [data for owner, _, data in self.submissions if owner == epoch]

    def observed_count(self, epoch):
        return sum(count for (owner, _), count in self.observed.items() if owner == epoch)

    def assert_epoch(self, epoch, *, chunks, accepted, observed):
        # All fixed/replaying cases use this exact oracle, including the
        # position-bearing stream rather than merely matching byte counts.
        assert self.submitted_chunks(epoch) == chunks, "model TX provenance: submissions/replay"
        assert self.accepted_bytes(epoch) == accepted, "model TX provenance: native bytes/replay"
        assert self.observed_count(epoch) == observed, "model TX provenance: received prefix"


class BoundaryPeer(FinitePeer):
    def __init__(self, model, barrier=None):
        super().__init__(writable=True)
        self.model, self.barrier = model, barrier
        self.epoch = None
        self.native_calls = self.native_returns = 0

    def exchange(self, data, read_capacity):
        barrier = self.barrier
        if data and barrier is not None:
            if barrier.boundary == "before_native" and self.accepted == barrier.prefix:
                barrier.hold()
            if barrier.boundary == "before_terminal" and self.accepted == barrier.prefix:
                # Zero acceptance has no successful terminal. Force the error
                # path so this boundary also exercises an unaccepted request.
                raise OSError("model invalid response after the chosen prefix")
        offered = data
        if data and barrier is not None and self.accepted <= barrier.prefix:
            # Return an exact partial prefix, including zero. The production
            # scheduler still offers its normal <=64-byte native TX slot.
            data = data[: max(0, barrier.prefix - self.accepted)]
        self.native_calls += 1
        count, received = super().exchange(data, read_capacity)
        self.native_returns += 1
        if offered:
            self.model.native.append((self.epoch, offered[:count]))
        if (
            offered
            and barrier is not None
            and barrier.boundary == "after_return"
            and self.accepted == barrier.prefix
        ):
            # The fake native function has returned, but Worker._exchange has
            # not received its result or enqueued any current-call progress.
            barrier.hold()
        return count, received

    def unblock(self):
        if self.barrier is not None:
            self.barrier.crashed.set()


class BoundaryWorker(Worker):
    def __init__(self, *args, model, peer, **kwargs):
        super().__init__(*args, **kwargs)
        self.model, self.peer = model, peer

    def _command(self, command):
        super()._command(command)
        if command["op"] == "write":
            self.model.submissions.append(
                (self.epoch, command["id"], bytes.fromhex(command["data"]))
            )

    def _flush_progress(self):
        # Flush actual framed bytes to the OS pipe, not just an output-queue
        # witness. The permanent production receiver validates/drains them.
        while self.output:
            assert select.select([], [self.output_fd], [], 1)[1], "model flush stalled"
            count = os.write(self.output_fd, self.output[0])
            self.output_size -= count
            self.output[0] = self.output[0][count:]
            if not self.output[0]:
                self.output.popleft()

    def _emit(self, request_id, event, **fields):
        super()._emit(request_id, event, **fields)
        if event == "accepted":
            self._flush_progress()
            barrier = self.peer.barrier
            if (
                barrier is not None
                and barrier.boundary == "after_flush"
                and self.peer.accepted == barrier.prefix
            ):
                barrier.hold()

    def _terminal(self, request_id, **fields):
        barrier = self.peer.barrier
        if (
            self.active is not None
            and barrier is not None
            and barrier.boundary == "before_terminal"
            and self.peer.accepted == barrier.prefix
        ):
            self._flush_progress()
            barrier.hold()
        super()._terminal(request_id, **fields)


class CrashThreadProcess(ThreadProcess):
    def kill(self):
        if self.kill_error is not None:
            raise self.kill_error
        self.killed = True
        self.peer.unblock()  # Raises ModelCrash at the barrier; never returns from it.
        self.stdin.close()


class BoundaryTransport(PipeTransport):
    def __init__(self, harness, *, replay=False):
        super().__init__(harness)
        self.replay = replay
        self.failed_chunk = None
        self.writing = None

    async def _spawn(self, deadline):
        self.harness.peer.epoch = self._epoch
        await super()._spawn(deadline)

    def _dispatch(self, frame):
        super()._dispatch(frame)
        if frame["event"] == "accepted":
            self.harness.model.observed[(self._epoch, frame["id"])] = frame["accepted"]

    async def write(self, data, timeout):
        self.writing = asyncio.current_task()
        try:
            return await super().write(data, timeout)
        except TransportError:
            self.failed_chunk = data[:4096]
            raise

    async def connect(self, target):
        await super().connect(target)
        if self.replay and self.failed_chunk is not None:
            # Deliberately broken CLIENT, not an oracle-side fabricated byte.
            # A fresh scheduler/native peer actually consumes the old tag.
            data, self.failed_chunk = self.failed_chunk, None
            offset = 0
            while offset < len(data):
                offset += await super().write(data[offset:], 1)


class BoundaryHarness(WorkerHarness):
    process_factory = CrashThreadProcess

    def __init__(self, boundary, prefix, *, replay=False):
        self.model = ModelProvenance()
        self.barrier = CrashBarrier(boundary, prefix)
        super().__init__(BoundaryPeer(self.model, self.barrier), worker_factory=self.make_worker)
        self.transport = BoundaryTransport(self, replay=replay)

    def make_worker(self, *args, **kwargs):
        return BoundaryWorker(*args, model=self.model, peer=self.peer, **kwargs)

    async def fault(self, kind):
        await wait_event(self.barrier.reached)
        if kind == "kill":
            self.process.kill()
        elif kind == "cancel":
            assert self.transport.writing is not None and not self.transport.writing.done()
            self.transport.writing.cancel()
        else:
            assert kind == "timeout"  # Let the real request/Session deadline expire.

    async def next_peer(self):
        # A new process/engine is not a reset of our provenance observations.
        # Keep both epochs, while replacing only the fake native instance.
        assert self.process.returncode == -9
        assert isinstance(self.worker_error, ModelCrash)
        assert self.transport._process is None
        await asyncio.to_thread(self.thread.join, 1)
        assert not self.thread.is_alive()
        self.read_transport.close()
        self.peer = BoundaryPeer(self.model)
        self.worker_error = None


def boundary_request_offsets(boundary, prefix):
    # This peer accepts one FIFO slot per request. The width is a property of
    # this model, not the transport's partial-write contract.
    offsets = list(range(0, prefix, FinitePeer.tx_fifo_size)) or [0]
    if boundary == "before_native" and prefix:
        offsets.append(prefix)
    return offsets


def healthy_submissions(payload, limit=4096):
    return [
        payload[offset : offset + limit]
        for offset in range(0, len(payload), FinitePeer.tx_fifo_size)
    ]


def boundary_observed_prefix(boundary, prefix):
    if boundary == "after_return" and prefix:
        # The current native result has not reached the scheduler.
        return boundary_request_offsets(boundary, prefix)[-1]
    return prefix


async def write_all(transport, payload, timeout):
    offset = 0
    while offset < len(payload):
        count = await transport.write(payload[offset:], timeout)
        assert 0 < count <= len(payload) - offset
        offset += count


async def wait_event(event, timeout=1):
    assert await asyncio.to_thread(event.wait, timeout), "model barrier was not reached"


async def exercise_direct_boundary(boundary, prefix, kind, *, replay=False):
    payload = tagged_payload("old-client", 4353)
    fresh = tagged_payload("new-client", 97)
    async with BoundaryHarness(boundary, prefix, replay=replay) as harness:
        client = harness.transport
        old_epoch = client.info()["epoch"]
        completed = 0

        async def submit_suffixes():
            nonlocal completed
            while completed < len(payload):
                completed += await client.write(
                    payload[completed:], 0.5 if kind == "timeout" else 3
                )

        writing = asyncio.create_task(submit_suffixes())
        try:
            await wait_event(harness.barrier.reached)
            returns_at_barrier = harness.peer.native_returns
            await harness.fault(kind)
            with pytest.raises(TransportError) as error:
                await asyncio.wait_for(writing, 4)
            observed = boundary_observed_prefix(boundary, prefix)
            offsets = boundary_request_offsets(boundary, prefix)
            chunks = [payload[offset : offset + 4096] for offset in offsets]
            assert completed == offsets[-1]
            assert error.value.accepted + completed == observed
            assert error.value.uncertain is (observed - completed < len(chunks[-1]))
            assert (
                error.value.code
                == {"kill": "worker", "cancel": "cancelled", "timeout": "timeout"}[kind]
            )
            # Killing a held native call cannot let it return or enqueue a
            # final ACK. This catches the ordinary ThreadProcess.unblock bug.
            assert harness.peer.native_returns == returns_at_barrier
            harness.model.assert_epoch(
                old_epoch, chunks=chunks, accepted=payload[:prefix], observed=observed
            )
            await harness.next_peer()
            await client.connect(Target())
            new_epoch = client.info()["epoch"]
            assert new_epoch != old_epoch
            await write_all(client, fresh, 1)
            # Retain the first epoch as well: replacing a fake peer must not
            # erase unexplained pre-fault bytes from the no-replay oracle.
            harness.model.assert_epoch(
                old_epoch, chunks=chunks, accepted=payload[:prefix], observed=observed
            )
            return harness.model, new_epoch, fresh
        finally:
            harness.barrier.crashed.set()
            if not writing.done():
                writing.cancel()
                await asyncio.gather(writing, return_exceptions=True)


@pytest.mark.parametrize("kind", FAULT_KINDS)
@pytest.mark.parametrize("boundary,prefix", DIRECT_FAULT_CASES)
async def test_boundary_fault_matrix_real_client_scheduler(boundary, prefix, kind):
    model, epoch, fresh = await exercise_direct_boundary(boundary, prefix, kind)
    model.assert_epoch(
        epoch, chunks=healthy_submissions(fresh), accepted=fresh, observed=len(fresh)
    )


@pytest.mark.parametrize("replay", [False, True], ids=["fixed", "deliberately-replaying"])
@pytest.mark.parametrize("kind", FAULT_KINDS)
async def test_boundary_model_oracle_rejects_replaying_client(replay, kind):
    # A 65-byte native prefix leaves 64 acknowledged and one unknown byte.
    # Both clients traverse the same real scheduler and the same oracle; the
    # broken one really resubmits its failed old-tag chunk after reconnect.
    model, epoch, fresh = await exercise_direct_boundary("after_return", 65, kind, replay=replay)
    if replay:
        with pytest.raises(AssertionError, match="model TX provenance"):
            model.assert_epoch(
                epoch, chunks=healthy_submissions(fresh), accepted=fresh, observed=len(fresh)
            )
        failed_offset = boundary_request_offsets("after_return", 65)[-1]
        assert model.accepted_bytes(epoch) == (
            tagged_payload("old-client", 4353)[failed_offset : failed_offset + 4096] + fresh
        )
        assert model.observed_count(epoch) == 4096 + len(fresh)
    else:
        model.assert_epoch(
            epoch, chunks=healthy_submissions(fresh), accepted=fresh, observed=len(fresh)
        )


async def test_duplex_full_ring_pending_write_resumes_on_actual_consumption():
    async with WorkerHarness() as harness:
        expected = await harness.prefill()
        assert harness.transport.info()["rx_buffered"] == WINDOW
        # Fill the finite peer while host credit is zero, then block fresh TX.
        assert await harness.transport.write(b"x" * 64, 1) == 64
        pending = asyncio.create_task(harness.transport.write(b"tail", 2))
        await wait_event(harness.peer.blocked)
        assert not pending.done()
        first = await harness.transport.read(4096, 1)
        assert first == expected[:4096]
        assert await pending == 4
        received = bytearray(first)
        total = WINDOW + 64 + 4
        async with asyncio.timeout(5):
            while len(received) < total:
                received.extend(await harness.transport.read(4096, 1))
        assert received == expected + b"x" * 64 + b"tail"
        assert any(
            tx and credit == 0 and accepted == 0 for tx, credit, accepted, _ in harness.peer.trace
        )
        assert harness.worker.high_water["output"] <= 32768
        assert harness.transport._high_water["ring"] == WINDOW


async def test_zero_credit_is_not_a_global_tx_gate():
    async with WorkerHarness() as harness:
        await harness.prefill()
        harness.peer.writable = True
        assert await harness.transport.write(b"writable", 1) == 8
        assert any(
            tx and credit == 0 and accepted for tx, credit, accepted, _ in harness.peer.trace
        )


async def test_no_drain_control_has_finite_timeout_and_no_replay():
    harness = WorkerHarness(operation_timeout=0.2)
    async with harness:
        # Prefill has its own per-request budget and does not need an RX reader.
        await harness.prefill()
        assert await harness.transport.write(b"x" * 64, 1) == 64
        before = harness.peer.accepted
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"blocked", 0.1)
        assert error.value.code == "timeout"
        assert error.value.accepted == 0
        assert harness.peer.accepted == before
        assert harness.transport._process is None


async def test_cancel_read_is_local_while_write_is_pending():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer) as harness:
        writing = asyncio.create_task(harness.transport.write(b"pending", 2))
        await wait_event(peer.blocked)
        reading = asyncio.create_task(harness.transport.read(1, 1))
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert harness.transport.info()["connected"]
        assert not writing.done()
        peer.capacity = 64
        assert await writing == 7
        assert await harness.transport.read(7, 1) == b"pending"


async def test_idle_rx_gets_fresh_native_deadline_after_previous_write():
    async with WorkerHarness() as harness:
        assert await harness.transport.write(b"a", 1) == 1
        assert await harness.transport.read(1, 1) == b"a"
        old = harness.peer.deadlines[-1]
        await asyncio.sleep(0.02)
        assert harness.peer.deadlines[-1] > old
        assert await harness.transport.read(1, 0.01) == b""
        assert harness.transport.info()["connected"]


async def test_cancel_before_admission_does_not_interrupt_submitted_write():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer) as harness:
        first = asyncio.create_task(harness.transport.write(b"first", 2))
        await wait_event(peer.blocked)
        second = asyncio.create_task(harness.transport.write(b"never", 1))
        await asyncio.sleep(0)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert not first.done()
        peer.capacity = 64
        assert await first == 5
        assert await harness.transport.read(20, 1) == b"first"
        assert peer.accepted == 5


async def test_admission_timeout_is_known_unsent_and_does_not_kill_owner():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer) as harness:
        first = asyncio.create_task(harness.transport.write(b"first", 2))
        await wait_event(peer.blocked)
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"never", 0.01)
        assert not error.value.uncertain and error.value.accepted == 0
        assert not first.done() and harness.transport.info()["connected"]
        peer.capacity = 64
        assert await first == 5


async def test_submitted_cancellation_settles_observed_prefix():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer) as harness:
        writing = asyncio.create_task(harness.transport.write(b"pending", 2))
        await wait_event(peer.blocked)
        writing.cancel()
        with pytest.raises(TransportError) as error:
            await writing
        assert error.value.code == "cancelled" and error.value.accepted == 0
        # Cooperative close between exchanges proves the suffix unsent.
        assert not error.value.uncertain
        assert harness.transport._process is None


@pytest.mark.parametrize("prefix", [0, 1, 3, 63, 64, 65, 256])
async def test_native_failure_retains_exact_received_prefix(prefix):
    peer = FinitePeer(writable=True, fail_after=prefix)
    async with WorkerHarness(peer) as harness:
        payload = tagged_payload("failure", 5000)
        completed = 0
        with pytest.raises(TransportError) as error:
            while completed < len(payload):
                completed += await harness.transport.write(payload[completed:], 2)
        assert completed == prefix
        assert error.value.accepted == 0 and error.value.uncertain
        assert peer.accepted == prefix
        assert harness.transport._process is None


IDLE_FAULTS = [
    pytest.param(
        lambda: atlantic.ProtocolError(-5, "Atlantic response is missing its framing marker"),
        "connection",
        id="fpga-stopped-answering",
    ),
    pytest.param(
        lambda: usb.CableError(-4, "Cannot read cable: device disconnected", "connection"),
        "connection",
        id="cable-unplugged",
    ),
    pytest.param(
        lambda: usb.CableError(-4, "USB-Blaster read timed out after 0/1 bytes", "timeout"),
        "timeout",
        id="cable-silent",
    ),
    pytest.param(
        lambda: jtag.JtagError("USB-Blaster returned an incomplete scan response", "connection"),
        "connection",
        id="short-scan",
    ),
    pytest.param(lambda: OSError("unclassified native failure"), "native", id="unclassified"),
]


@pytest.mark.parametrize("make_fault,code", IDLE_FAULTS)
async def test_idle_native_failure_reaches_the_reader_with_its_code_and_cause(make_fault, code):
    fault = make_fault()
    peer = FinitePeer()
    harness = WorkerHarness(peer)
    client = harness.transport
    async with harness:
        lease = RetainedLease()
        lease.fail = False
        client._lease = lease
        reading = asyncio.create_task(client.read(1, 2))
        await wait_event(peer.entered)
        peer.fault = fault
        with pytest.raises(TransportError) as error:
            await reading
        assert (error.value.code, str(error.value)) == (code, fault.args[-1])
        assert error.value.accepted == 0 and not error.value.uncertain
        # Fail closed without any caller action: the worker closed its cable,
        # was reaped, and only then was the lease released.
        await asyncio.wait_for(client._stop_task, 2)
        assert not client.info()["connected"]
        assert peer.closed and harness.process.returncode is not None
        assert client._process is None
        assert lease.closed and client._lease is None
        # Later callers get the same cause; nothing was submitted for the write.
        for call in (client.read(1, 1), client.write(b"late", 1)):
            with pytest.raises(TransportError) as later:
                await call
            assert (later.value.code, str(later.value)) == (code, fault.args[-1])
            assert later.value.accepted == 0 and not later.value.uncertain
        assert peer.accepted == 0


async def test_reconnect_after_idle_failure_starts_a_clean_connection():
    peer = FinitePeer()
    harness = WorkerHarness(peer)
    client = harness.transport
    async with harness:
        await wait_event(peer.entered)
        peer.fault = atlantic.ProtocolError(-5, "Atlantic response is missing its framing marker")
        with pytest.raises(TransportError):
            await client.read(1, 2)
        await asyncio.wait_for(client._stop_task, 2)
        await asyncio.to_thread(harness.thread.join, 1)
        harness.read_transport.close()
        peer.fault = None
        peer.closed = False
        await client.connect(Target())
        assert await client.write(b"again", 1) == 5
        assert await client.read(5, 1) == b"again"


async def test_buffered_rx_is_delivered_before_the_idle_failure():
    peer = FinitePeer()
    async with WorkerHarness(peer) as harness:
        client = harness.transport
        assert await client.write(b"kept", 1) == 4
        async with asyncio.timeout(2):
            while len(client._ring) != 4:
                await asyncio.sleep(0.001)
        peer.fault = usb.CableError(-4, "Cannot read cable: device disconnected", "connection")
        async with asyncio.timeout(2):
            while client._failure is None:
                await asyncio.sleep(0.001)
        assert await client.read(16, 1) == b"kept"
        with pytest.raises(TransportError, match="Cannot read cable: device disconnected"):
            await client.read(16, 1)


async def test_worker_end_without_a_fault_record_reports_how_it_ended():
    async with WorkerHarness() as harness:
        reading = asyncio.create_task(harness.transport.read(1, 2))
        await wait_event(harness.peer.entered)
        harness.process.kill()
        with pytest.raises(TransportError) as error:
            await reading
        assert error.value.code == "worker"
        assert str(error.value) == "macOS worker ended unexpectedly (killed by signal 9)."

    class CrashingWorker(Worker):
        def _exchange(self):
            raise RuntimeError("scheduler bug")

    async with WorkerHarness(worker_factory=CrashingWorker) as harness:
        with pytest.raises(TransportError) as error:
            await harness.transport.read(1, 2)
        assert error.value.code == "worker"
        # The thread model always reports status 0 for a worker that was not killed.
        assert str(error.value) == "macOS worker ended unexpectedly (exit status 0)."
        await asyncio.wait_for(harness.transport._stop_task, 2)
        assert harness.transport._process is None


async def test_worker_end_with_unknown_exit_status_is_still_reported():
    async with WorkerHarness() as harness:
        reading = asyncio.create_task(harness.transport.read(1, 2))
        await wait_event(harness.peer.entered)
        harness.process.wait_error = True
        harness.process.kill()
        with pytest.raises(TransportError) as error:
            await reading
        assert error.value.code == "worker"
        assert str(error.value) == "macOS worker ended unexpectedly."
        # The unconfirmed reap is retained for a disconnect retry, as before.
        with pytest.raises(TransportError) as release:
            await asyncio.wait_for(harness.transport._stop_task, 3)
        assert release.value.code == "release"
        assert harness.transport._process is harness.process


@pytest.mark.parametrize(
    "record",
    [
        {"id": 1, "error": {"code": "connection", "message": "m"}},
        {"id": 0, "error": {"code": 5, "message": "m"}},
        {"id": 0, "error": {"code": "connection", "message": None}},
        {"id": 0, "error": {"code": "connection"}},
        {"id": 0, "error": {"code": "connection", "message": "m", "extra": 1}},
        {"id": 0, "error": {"code": "connection", "message": "m"}, "accepted": 0},
        {"id": 0, "error": "connection"},
        {"id": 0},
    ],
)
async def test_malformed_fault_record_is_a_protocol_failure(record):
    class BadFaultWorker(Worker):
        def _emit(self, request_id, event, **fields):
            if event != "fault":
                return super()._emit(request_id, event, **fields)
            frame = {"v": 1, "epoch": self.epoch, "event": "fault", **record}
            data = (json.dumps(frame) + "\n").encode()
            self.output.append(data)
            self.output_size += len(data)

    peer = FinitePeer()
    async with WorkerHarness(peer, worker_factory=BadFaultWorker) as harness:
        await wait_event(peer.entered)
        peer.fault = OSError("cause that the malformed record fails to deliver")
        with pytest.raises(TransportError) as error:
            await harness.transport.read(1, 2)
        assert error.value.code == "worker"
        assert str(error.value) == "macOS worker protocol failed: invalid fault schema"
        await asyncio.wait_for(harness.transport._stop_task, 2)
        assert harness.transport._process is None


async def test_failed_write_cause_reaches_a_concurrent_reader_and_later_callers():
    cause = "injected invalid native response"
    peer = FinitePeer(writable=True, fail_after=3)
    async with WorkerHarness(peer) as harness:
        client = harness.transport
        reading = asyncio.create_task(client.read(1, 2))
        await wait_event(peer.entered)
        assert await client.write(b"abcdef", 1) == 3
        with pytest.raises(TransportError) as failed:
            await client.write(b"def", 1)
        assert (failed.value.code, str(failed.value)) == ("native", cause)
        assert failed.value.accepted == 0 and failed.value.uncertain
        for call in (reading, client.read(1, 1), client.write(b"late", 1)):
            with pytest.raises(TransportError) as seen:
                await call
            assert (seen.value.code, str(seen.value)) == ("native", cause)
            # The failed write's prefix belongs to that write only.
            assert seen.value.accepted == 0 and not seen.value.uncertain
        assert peer.accepted == 3


async def test_write_timeout_cause_reaches_a_concurrent_reader():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer) as harness:
        client = harness.transport
        reading = asyncio.create_task(client.read(1, 2))
        with pytest.raises(TransportError) as failed:
            await client.write(b"stalled", 0.05)
        assert failed.value.code == "timeout"
        with pytest.raises(TransportError) as seen:
            await reading
        assert (seen.value.code, str(seen.value)) == ("timeout", str(failed.value))
        assert not seen.value.uncertain


async def test_connect_failure_carries_the_engine_error_code_and_plain_message():
    class BusyPeer(FinitePeer):
        def open(self, target, deadline):
            raise usb.CableError(-6, "Cannot open cable: unable to claim usb device")

    harness = WorkerHarness(BusyPeer())
    try:
        with pytest.raises(TransportError) as error:
            await harness.transport.connect(Target())
        assert error.value.code == "contention"
        assert str(error.value) == "Cannot open cable: unable to claim usb device"
        assert harness.transport._process is None
    finally:
        await harness.transport.close()
        harness.read_transport.close()
        await asyncio.to_thread(harness.thread.join, 1)


class ReturnGapWorker(Worker):
    def _emit(self, request_id, event, **fields):
        if event == "accepted":
            raise OSError("crash after native return before acknowledgement")
        super()._emit(request_id, event, **fields)


class BlockedClosePeer(FinitePeer):
    def __init__(self):
        super().__init__(writable=True, fail_after=3)
        self.close_entered = threading.Event()
        self.close_gate = threading.Event()
        self.releases.append(self.close_gate)

    def close(self):
        self.close_entered.set()
        self.close_gate.wait(5)
        super().close()


@pytest.mark.parametrize("release_failure", [False, True])
async def test_caller_deadline_during_suffix_error_cleanup_does_not_replay_prefix(release_failure):
    peer = BlockedClosePeer()
    async with WorkerHarness(peer) as harness:
        assert await harness.transport.write(b"abcdef", 2) == 3
        writing = asyncio.create_task(harness.transport.write(b"def", 2))
        await wait_event(peer.close_entered)
        # Native close entry precedes parent pipe dispatch of the suffix error.
        async with asyncio.timeout(0.5):
            while harness.transport._failure is None:
                await asyncio.sleep(0)

        if release_failure:
            harness.process.kill_error = OSError("retained kill failure")
        with pytest.raises(TransportError) as error:
            await asyncio.wait_for(writing, 0.02)
        assert error.value.accepted == 0 and error.value.uncertain
        assert error.value.code == ("release" if release_failure else "cancelled")
        if not release_failure:
            # The caller's deadline does not replace the cause of the failure.
            assert str(error.value) == "injected invalid native response"
        assert peer.accepted == 3
        if release_failure:
            assert harness.transport._process is harness.process
        else:
            assert harness.transport._process is None


async def test_session_deadline_during_suffix_error_cleanup_keeps_completed_prefix():
    peer = BlockedClosePeer()
    records = []
    logger = SimpleNamespace(emit=lambda event, **fields: records.append((event, fields)))
    async with WorkerHarness(peer) as harness:
        session = Session(harness.transport, logger=logger, write_timeout=0.1, concurrent_io=True)
        delivery = asyncio.create_task(session._deliver(b"abcdef"))
        await wait_event(peer.close_entered)
        accepted, uncertain, error = await delivery
        assert accepted == 3 and uncertain
        assert isinstance(error, TransportError) and error.accepted == 0
        assert error.code == "cancelled"
        assert session.send_accepted == 3
        assert [(event, fields["data"]) for event, fields in records if event == "tx"] == [
            ("tx", "616263")
        ]
        assert peer.accepted == 3
        assert harness.transport._process is None


async def test_repeated_suffix_cleanup_cancellation_never_replays_completed_prefix():
    peer = BlockedClosePeer()
    async with WorkerHarness(peer) as harness:
        assert await harness.transport.write(b"abcdef", 2) == 3
        writing = asyncio.create_task(harness.transport.write(b"def", 2))
        await wait_event(peer.close_entered)
        writing.cancel()
        await asyncio.sleep(0)
        writing.cancel()
        with pytest.raises(TransportError) as error:
            await writing
        assert error.value.accepted == 0 and error.value.uncertain
        assert error.value.code == "cancelled"
        assert str(error.value) == "injected invalid native response"
        assert peer.accepted == 3
        assert harness.transport._process is None


async def test_queued_connect_cannot_spawn_after_close_invalidates_admission():
    harness = WorkerHarness()
    client = harness.transport
    await client._lifecycle.acquire()
    queued = asyncio.create_task(client.connect(Target()))
    await asyncio.sleep(0)
    try:
        await client.close()
    finally:
        client._lifecycle.release()
    with pytest.raises(TransportError) as error:
        await queued
    assert error.value.code == "closed"
    assert harness.process is None and harness.worker is None
    assert client._worker_spawn is None and client._lease is None


async def test_nonwrite_cancellation_during_cleanup_remains_cancellation():
    class FailedDiscoveryPeer(BlockedClosePeer):
        def enumerate(self, deadline):
            raise TransportError("injected discovery failure", code="target")

    harness = WorkerHarness(FailedDiscoveryPeer())
    discovering = asyncio.create_task(harness.transport.discover())
    try:
        await wait_event(harness.peer.close_entered)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(discovering, 0.02)
        assert harness.transport._process is None
    finally:
        harness.peer.unblock()
        await harness.transport.close()
        harness.read_transport.close()
        await asyncio.to_thread(harness.thread.join, 1)


async def test_native_return_before_ack_is_not_invented_acceptance():
    peer = FinitePeer(writable=True)
    async with WorkerHarness(peer, worker_factory=ReturnGapWorker) as harness:
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"not-evidence", 1)
        assert peer.accepted == 12
        assert error.value.accepted == 0 and error.value.uncertain


class TerminalGapWorker(Worker):
    def _terminal(self, request_id, **fields):
        if self.active is not None and fields.get("accepted") == len(self.active["data"]):
            # A test-only flush barrier proves that complete progress reached
            # the pipe before the missing terminal, not merely the output queue.
            import select

            while self.output:
                assert select.select([], [self.output_fd], [], 1)[1]
                count = os.write(self.output_fd, self.output[0])
                self.output_size -= count
                self.output[0] = self.output[0][count:]
                if not self.output[0]:
                    self.output.popleft()
            raise OSError("crash after full progress before terminal")
        super()._terminal(request_id, **fields)


async def test_full_submitted_ack_has_no_unknown_suffix_even_without_terminal():
    peer = FinitePeer(writable=True)
    async with WorkerHarness(peer, worker_factory=TerminalGapWorker) as harness:
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"z" * peer.tx_fifo_size, 2)
        assert error.value.accepted == peer.tx_fifo_size
        assert not error.value.uncertain
        assert peer.accepted == peer.tx_fifo_size


@pytest.mark.parametrize("accept_limit", [1, 3, 17, 65])
async def test_partial_write_returns_native_count_and_submits_only_suffixes(accept_limit):
    class PrefixPeer(FinitePeer):
        tx_fifo_size = 256

        def __init__(self):
            super().__init__(writable=True)
            self.offers = []
            self.native_bytes = bytearray()

        def exchange(self, data, read_capacity):
            if data:
                self.offers.append(data)
            count, received = super().exchange(data[:accept_limit], read_capacity)
            self.native_bytes.extend(data[:count])
            return count, received

    peer = PrefixPeer()
    async with WorkerHarness(peer) as harness:
        payload = tagged_payload("partial", 139)
        offset = 0
        while offset < len(payload):
            count = await harness.transport.write(payload[offset:], 1)
            assert count == min(accept_limit, len(payload) - offset)
            assert peer.offers[-1] == payload[offset:]
            offset += count
        assert bytes(peer.native_bytes) == payload
        assert peer.accepted == len(payload)
        assert harness.transport.info()["connected"]


async def test_large_write_returns_first_partial_count_and_empty_is_noop():
    async with WorkerHarness(FinitePeer(writable=True)) as harness:
        assert await harness.transport.write(b"", 1) == 0
        assert harness.peer.accepted == 0
        count = await harness.transport.write(b"z" * 5000, 2)
        assert count == harness.peer.tx_fifo_size
        assert harness.peer.accepted == count
        assert harness.worker.high_water["tx"] == 4096


@pytest.mark.parametrize("maximum", [0, -1, True, 1048577])
async def test_invalid_read_range(maximum):
    with pytest.raises(ValueError):
        await macos.MacOSTransport().read(maximum, 1)


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf")])
async def test_invalid_timeouts(timeout):
    client = macos.MacOSTransport()
    with pytest.raises(ValueError):
        await client.read(1, timeout)
    with pytest.raises(ValueError):
        await client.write(b"x", timeout)


async def test_actual_scheduler_one_mebibyte_partial_iteration():
    async with WorkerHarness() as harness:
        payload = bytes(range(256)) * 4096
        received = bytearray()

        async def consume():
            while len(received) < len(payload):
                received.extend(await harness.transport.read(4096, 2))

        async with asyncio.timeout(30):
            consumer = asyncio.create_task(consume())
            offset = 0
            while offset < len(payload):
                offset += await harness.transport.write(payload[offset : offset + 4096], 3)
            await consumer
        assert received == payload
        assert harness.peer.accepted == len(payload)
        assert harness.transport._high_water["ring"] <= WINDOW
        assert harness.worker.high_water["output"] <= 32768


async def test_unconfirmed_kill_retains_handle_and_reconnect_is_refused_until_retry():
    peer = FinitePeer()
    peer.before_native = threading.Event()
    async with WorkerHarness(peer) as harness:
        await wait_event(peer.entered)
        harness.process.kill_error = OSError("injected kill failure")
        with pytest.raises(TransportError) as error:
            await harness.transport.close()
        assert error.value.code == "release"
        assert harness.transport._process is harness.process
        with pytest.raises(TransportError) as reconnect:
            await harness.transport.connect(Target())
        assert reconnect.value.code == "release"
        harness.process.kill_error = None
        peer.unblock()
        await harness.transport.close()
        assert harness.process.returncode is not None
        assert harness.transport._process is None


class RetainedLease:
    def __init__(self):
        self.fail = True
        self.adopted = []
        self.closed = False

    def spawned(self, process):
        self.adopted.append(process)

    def close(self):
        if self.fail:
            raise OSError("lease release injected failure")
        self.closed = True


async def test_lease_release_failure_is_retained_and_retryable():
    async with WorkerHarness() as harness:
        lease = RetainedLease()
        harness.transport._lease = lease
        with pytest.raises(TransportError) as error:
            await harness.transport.close()
        assert error.value.code == "release"
        assert harness.transport._lease is lease
        lease.fail = False
        await harness.transport.close()
        assert lease.closed and harness.transport._lease is None


async def test_unresolved_late_spawn_is_retained_then_adopted_on_release_retry():
    harness = WorkerHarness()
    client = harness.transport
    lease = RetainedLease()
    lease.fail = False
    client._lease = lease
    gate = asyncio.Event()

    async def late_spawn():
        await gate.wait()
        await client._spawn(asyncio.get_running_loop().time() + 3)
        return harness.process

    client._worker_spawn = asyncio.create_task(late_spawn())
    with pytest.raises(TransportError) as error:
        await client.close()
    assert error.value.code == "release"
    assert client._worker_spawn is not None and client._lease is lease
    gate.set()
    await client.close()
    assert harness.process.returncode is not None
    assert lease.closed and lease.adopted == [harness.process]
    assert client._worker_spawn is None and client._process is None
    harness.read_transport.close()
    await asyncio.to_thread(harness.thread.join, 1)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tx_fifo_size", True),
        ("rx_fifo_size", 3),
        ("chain_idcodes", []),
        ("node", {"device_nr": 2}),
        ("connected", False),
    ],
)
async def test_cached_metadata_is_strictly_validated_before_connection(field, value):
    class BadMetadataPeer(FinitePeer):
        def open(self, target, deadline):
            link, actual, info = super().open(target, deadline)
            info[field] = value
            return link, actual, info

    harness = WorkerHarness(BadMetadataPeer())
    try:
        with pytest.raises(TransportError) as error:
            await harness.transport.connect(Target())
        assert error.value.code == "worker"
        assert harness.process.returncode is not None
        assert not harness.transport.info()["connected"]
    finally:
        await harness.transport.close()
        harness.read_transport.close()
        await asyncio.to_thread(harness.thread.join, 1)


async def test_availability_does_not_load_or_enumerate(monkeypatch):
    monkeypatch.setattr(macos.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(usb, "library_paths", lambda: ("/fake/ftdi", "/fake/usb"))

    def forbidden(*args, **kwargs):
        pytest.fail("availability must be file-only")

    monkeypatch.setattr(usb.ctypes, "CDLL", forbidden)
    monkeypatch.setattr(usb, "enumerate_cables", forbidden)
    assert macos.availability()["available"]

    def missing():
        raise usb.CableError(-4, "Missing native library /fake/ftdi", "library")

    monkeypatch.setattr(usb, "library_paths", missing)
    assert macos.availability() == {
        "available": False,
        "detail": "Missing native library /fake/ftdi",
        "root": None,
    }


async def test_worker_inherits_the_library_overrides_and_preflight_stays_file_only(monkeypatch):
    ftdi, libusb = "/custom/lib/libftdi1.dylib", "/custom/lib/libusb-1.0.dylib"
    files = {ftdi, libusb}
    monkeypatch.setenv("JUART_LIBFTDI", ftdi)
    monkeypatch.setenv("JUART_LIBUSB", libusb)
    monkeypatch.setattr(macos.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(usb.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(usb.os.path, "isfile", files.__contains__)
    monkeypatch.setattr(usb.ctypes, "CDLL", lambda *args: pytest.fail("loaded in the parent"))
    assert macos.availability()["libraries"] == [ftdi, libusb]
    launched = {}

    class Lease:
        def acquire(self):
            pass

        def launch_worker(self, env, *, module):
            launched.update(env=env, module=module)
            raise OSError("stop before any process is started")

    monkeypatch.setattr(macos, "HardwareLease", Lease)
    with pytest.raises(OSError, match="stop before any process"):
        await macos.MacOSTransport()._spawn(asyncio.get_running_loop().time() + 1)
    assert launched["module"] == "juart.backends._macos_worker"
    assert launched["env"]["JUART_LIBFTDI"] == ftdi
    assert launched["env"]["JUART_LIBUSB"] == libusb
    # The caller's environment plus the launcher PID, and nothing else.
    assert launched["env"] == {**os.environ, "JUART_WORKER_PARENT": str(os.getpid())}
    files.remove(libusb)
    assert macos.availability() == {
        "available": False,
        "detail": (
            f"Missing native library {libusb}; run brew install libftdi libusb with Homebrew "
            "matching the Python architecture (arm64), or set JUART_LIBFTDI and JUART_LIBUSB "
            "to the absolute paths of the two libraries"
        ),
        "root": None,
    }
    with pytest.raises(TransportError) as error:
        await macos.MacOSTransport()._spawn(asyncio.get_running_loop().time() + 1)
    assert error.value.code == "library"


async def test_worker_spawn_passes_the_lease_arguments_through(monkeypatch):
    monkeypatch.setattr(macos, "availability", lambda: {"available": True})
    spawned = {}

    class Lease:
        def acquire(self):
            pass

        def launch_worker(self, env, *, module):
            # The lease decides how its child starts (inherited lease, own session).
            return ["worker"], {"env": env, "start_new_session": True, "pass_fds": (7,)}

    async def spawn(*argv, **kwargs):
        spawned.update(argv=argv, **kwargs)
        raise OSError("stop before any process is started")

    monkeypatch.setattr(macos, "HardwareLease", Lease)
    monkeypatch.setattr(macos.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(OSError, match="stop before any process"):
        await macos.MacOSTransport()._spawn(asyncio.get_running_loop().time() + 1)
    assert spawned["argv"] == ("worker",)
    assert spawned["start_new_session"] is True and spawned["pass_fds"] == (7,)
    assert "preexec_fn" not in spawned and "creationflags" not in spawned


@pytest.mark.parametrize("operation", ["close", "cancel", "native_failure"])
async def test_shutdown_consumes_unawaited_control_future_errors(operation):
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    failures = []
    loop.set_exception_handler(lambda loop, context: failures.append(context))
    try:
        peer = FinitePeer(capacity=0, fail_after=0 if operation == "native_failure" else None)
        async with WorkerHarness(peer) as harness:
            if operation != "close":
                writing = asyncio.create_task(harness.transport.write(b"pending", 1))
                if operation == "cancel":
                    await wait_event(peer.blocked)
                    writing.cancel()
                with pytest.raises(TransportError):
                    await writing
                del writing
            await harness.transport.close()
        del harness
        gc.collect()
        await asyncio.sleep(0)
        gc.collect()
        assert failures == []
    finally:
        loop.set_exception_handler(previous_handler)


async def test_discovery_uses_scheduler_and_reaps():
    harness = WorkerHarness()
    assert await harness.transport.discover() == [CABLE]
    assert harness.process.returncode is not None
    assert harness.transport._process is None
    harness.read_transport.close()
    await asyncio.to_thread(harness.thread.join, 1)


class BudgetPeer(FinitePeer):
    """Records the time the worker itself allows each discovery and open."""

    def __init__(self):
        super().__init__()
        self.budgets = []

    def enumerate(self, deadline):
        self.budgets.append(deadline - time.monotonic())
        return super().enumerate(deadline)

    def open(self, target, deadline):
        self.budgets.append(deadline - time.monotonic())
        return super().open(target, deadline)


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf")])
def test_connect_timeout_must_be_finite_positive(timeout):
    with pytest.raises(ValueError):
        macos.MacOSTransport(connect_timeout=timeout)


def test_connect_timeout_above_the_worker_bound_is_refused():
    assert macos.MacOSTransport(connect_timeout=macos.REQUEST_TIMEOUT_LIMIT).connect_timeout == 60.0
    with pytest.raises(ValueError, match="at most 60 seconds"):
        macos.MacOSTransport(connect_timeout=60.001)


def test_connect_timeout_defaults_to_the_operation_timeout():
    assert macos.MacOSTransport().connect_timeout == 3.0
    assert macos.MacOSTransport(operation_timeout=0.2).connect_timeout == 0.2
    transport = macos.MacOSTransport(connect_timeout=1.5)
    assert (transport.connect_timeout, transport.operation_timeout) == (1.5, 3.0)


@pytest.mark.parametrize("accepted", [True, False])
def test_request_timeout_limit_is_the_bound_the_worker_enforces(accepted):
    worker = Worker(0, 1, engine_factory=FinitePeer)
    command = {
        "v": 1,
        "epoch": "a" * 32,
        "id": 1,
        "op": "discover",
        "timeout": macos.REQUEST_TIMEOUT_LIMIT + (0 if accepted else 0.001),
    }
    if accepted:
        worker._command(command)
        assert json.loads(worker.output[0])["ok"] is True
    else:
        with pytest.raises(ValueError, match="invalid operation timeout"):
            worker._command(command)


@pytest.mark.parametrize("options,low,high", [({}, 2.0, 3.0), ({"connect_timeout": 0.5}, 0, 0.5)])
async def test_worker_enforces_the_configured_connect_timeout(options, low, high):
    peer = BudgetPeer()
    harness = WorkerHarness(peer, **options)
    # The second round is what :connect does after a :disconnect.
    for _ in range(2):
        async with harness:
            assert harness.transport.info()["connected"]
    assert len(peer.budgets) == 2
    assert all(low < budget <= high for budget in peer.budgets)


@pytest.mark.parametrize("options,low,high", [({}, 2.0, 3.0), ({"connect_timeout": 0.5}, 0, 0.5)])
async def test_worker_enforces_the_configured_discovery_timeout(options, low, high):
    peer = BudgetPeer()
    harness = WorkerHarness(peer, **options)
    assert await harness.transport.discover() == [CABLE]
    harness.read_transport.close()
    await asyncio.to_thread(harness.thread.join, 1)
    (budget,) = peer.budgets
    assert low < budget <= high


async def test_connect_timeout_does_not_bound_a_write_or_a_read():
    peer = FinitePeer(capacity=0)
    async with WorkerHarness(peer, connect_timeout=0.25) as harness:
        loop = asyncio.get_running_loop()
        started = loop.time()
        assert await harness.transport.read(1, 0.4) == b""
        assert loop.time() - started >= 0.35
        started = loop.time()
        with pytest.raises(TransportError) as error:
            await harness.transport.write(b"stalled", 0.6)
        assert error.value.code == "timeout"
        assert loop.time() - started >= 0.5


async def test_list_cables_gives_discovery_the_configured_timeout(monkeypatch):
    seen = []

    async def discover(self):
        seen.append(self.connect_timeout)
        return [CABLE]

    monkeypatch.setattr(macos.MacOSTransport, "discover", discover)
    assert await macos.list_cables() == [CABLE]
    assert await macos.list_cables(timeout=1.5) == [CABLE]
    assert seen == [3.0, 1.5]
