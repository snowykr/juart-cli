"""Actual Session/client/scheduler progression with explicit model-only barriers."""

import asyncio
import os
import time
from types import SimpleNamespace

import pytest
from test_macos import (
    FAULT_KINDS,
    SESSION_FAULT_CASES,
    BoundaryHarness,
    FinitePeer,
    WorkerHarness,
    boundary_observed_prefix,
    boundary_request_offsets,
    healthy_submissions,
    tagged_payload,
    wait_event,
)

from juart.backends import _macos_atlantic as atlantic
from juart.backends.base import Target, TransportError
from juart.session import Session

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Mac worker requires POSIX selectable pipes"
)


async def test_connect_retries_after_cable_and_uart_become_available():
    class HotplugPeer(FinitePeer):
        error = "No JTAG cable found."

        def open(self, target, deadline):
            if self.error:
                raise TransportError(self.error, code="target")
            return super().open(target, deadline)

    peer = HotplugPeer()
    harness = WorkerHarness(peer)
    session = Session(harness.transport, concurrent_io=True)
    try:
        await session.connect()  # Same entry point as terminal startup.
        assert session.state == "DISCONNECTED"
        assert session.target == Target()
        assert session.last_error == "Connection failed: No JTAG cable found."

        peer.error = "No JTAG UART found."
        assert not (await session.execute(":connect")).ok
        assert session.state == "DISCONNECTED"
        assert session.target == Target()
        assert session.last_error == "Connection failed: No JTAG UART found."

        peer.error = ""
        assert (await session.execute(":connect")).ok
        assert session.state == "CONNECTED"
        assert session.target.cable is not None
        assert (session.target.device, session.target.instance) == (1, 7)
        assert session.last_error == ""
    finally:
        await session.shutdown()
        await harness.__aexit__(None, None, None)


class GatedSession(Session):
    """Test-only gate outside the production Session read/write lock."""

    def __init__(self, *args, rx_gate, **kwargs):
        super().__init__(*args, **kwargs)
        self.rx_gate = rx_gate

    async def _receive(self, generation):
        await self.rx_gate.wait()
        await super()._receive(generation)


@pytest.mark.parametrize("concurrent,drain", [(True, True), (False, True), (True, False)])
async def test_actual_session_full_ring_pending_tx_and_negative_controls(concurrent, drain):
    harness = WorkerHarness()
    gate = asyncio.Event()
    received = bytearray()
    notices = []
    session = GatedSession(
        harness.transport,
        concurrent_io=concurrent,
        rx_gate=gate,
        on_rx=received.extend,
        notify=notices.append,
    )
    expected = bytes(range(256)) * 256
    started = time.monotonic()
    try:
        async with asyncio.timeout(30):
            await session.connect()
            assert session.state == "CONNECTED"
            # Actual Session performs every <=256-byte transport write.
            for offset in range(0, len(expected), 4096):
                assert session._submit(expected[offset : offset + 4096], "buffer").ok
                await session.wait_idle()
                assert session.state == "CONNECTED", session.last_error
            await harness.wait_full()
            assert len(harness.transport._ring) == 65536
            assert harness.transport._entitlement == 0
            assert session._submit(b"X" * 64, "buffer").ok
            await session.wait_idle()
            assert session._submit(b"tail", "buffer").ok
            await wait_event(harness.peer.blocked)
            witnessed = time.monotonic()
            assert session.sending and not received
            assert session._io_lock.locked()
            if drain:
                gate.set()
                assert time.monotonic() - witnessed < 0.25
            await session.wait_idle()
            if concurrent and drain:
                expected += b"X" * 64 + b"tail"
                async with asyncio.timeout(3):
                    while len(received) < len(expected):
                        await asyncio.sleep(0.001)
                assert received == expected
                assert session.state == "CONNECTED"
                assert any(
                    tx and credit == 0 and accepted == 0
                    for tx, credit, accepted, _ in harness.peer.trace
                )
                # Repeated healthy partial calls through Session, not a huge RPC.
                payload = bytes(range(256)) * 4096
                for offset in range(0, len(payload), 4096):
                    assert session._submit(payload[offset : offset + 4096], "buffer").ok
                    await session.wait_idle()
                    assert session.state == "CONNECTED", session.last_error
                expected += payload
                async with asyncio.timeout(3):
                    while len(received) < len(expected):
                        await asyncio.sleep(0.001)
                assert received == expected
            else:
                # Both the old serialized schedule and no-consumer control fail
                # the same liveness oracle; neither is credited as a duplex pass.
                assert session.state == "DISCONNECTED"
                assert not session._owns_transport
                assert not received
                assert harness.peer.accepted == 65536 + 64
                assert any("accepted 0/4" in notice for notice in notices)
            assert harness.worker.high_water["output"] <= 32768
            assert harness.transport._high_water["ring"] == 65536
            assert time.monotonic() - started < 30
    finally:
        gate.set()
        await session.shutdown()
        await harness.__aexit__(None, None, None)


async def test_actual_session_partial_counts_preserve_rx_and_never_replay_prefixes():
    class ScriptedPeer(FinitePeer):
        tx_fifo_size = 256

        def __init__(self):
            super().__init__(capacity=256)
            self.counts = iter([1, 7, 2, 19, 3])
            self.offers = []
            self.native_bytes = bytearray()
            self.fifo.extend(b"RX")

        def exchange(self, data, read_capacity):
            offered = data
            if data:
                self.offers.append(data)
                data = data[: next(self.counts)]
            count, received = super().exchange(data, read_capacity)
            self.native_bytes.extend(offered[:count])
            return count, received

    peer = ScriptedPeer()
    harness = WorkerHarness(peer)
    received = bytearray()
    records = []
    logger = SimpleNamespace(emit=lambda event, **fields: records.append((event, fields)))
    session = Session(harness.transport, concurrent_io=True, logger=logger, on_rx=received.extend)
    payload = tagged_payload("suffixes", 32)
    try:
        await session.connect()
        assert session._submit(payload, "direct").ok
        await session.wait_idle()
        async with asyncio.timeout(2):
            while len(received) < len(payload) + 2:
                await asyncio.sleep(0.001)

        assert session.state == "CONNECTED" and session.send_accepted == len(payload)
        assert peer.offers == [payload[offset:] for offset in (0, 1, 8, 10, 29)]
        assert bytes(peer.native_bytes) == payload
        assert received == b"RX" + payload
        assert (
            b"".join(bytes.fromhex(fields["data"]) for event, fields in records if event == "tx")
            == payload
        )
        assert [
            (fields["requested"], fields["accepted"], fields["uncertain"])
            for event, fields in records
            if event == "send_result"
        ] == [(len(payload), len(payload), False)]
    finally:
        await session.shutdown()
        await harness.__aexit__(None, None, None)


async def exercise_session_boundary(boundary, prefix, kind, *, replay=False):
    harness = BoundaryHarness(boundary, prefix, replay=replay)
    gate = asyncio.Event()
    records, notices = [], []
    logger = SimpleNamespace(emit=lambda event, **fields: records.append((event, fields)))
    session = GatedSession(
        harness.transport,
        concurrent_io=True,
        rx_gate=gate,
        logger=logger,
        notify=notices.append,
        write_timeout=0.5 if kind == "timeout" else 3,
    )
    # Session permits at most 4096 payload bytes plus its final direct byte.
    # At prefix 4096 BEFORE native, the final one-byte RPC is submitted but
    # unknown; the separately queued tag is still unambiguously known unsent.
    payload = tagged_payload("old-session", 4097)
    queued = tagged_payload("queued-never-submit", 43)
    fresh = tagged_payload("new-session", 97)
    try:
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        old_epoch = harness.transport.info()["epoch"]
        old_generation = session._generation
        assert session._submit(payload, "direct").ok
        await wait_event(harness.barrier.reached)
        returns_at_barrier = harness.peer.native_returns
        assert session._submit(queued, "direct").ok
        await harness.fault(kind)
        async with asyncio.timeout(5):
            await session.wait_idle()
        observed = boundary_observed_prefix(boundary, prefix)
        offsets = boundary_request_offsets(boundary, prefix)
        chunks = [payload[offset : offset + 256] for offset in offsets]
        prior = offsets[-1]
        uncertain = observed - prior < len(chunks[-1])
        assert session.state == "DISCONNECTED"
        assert not session._owns_transport and not session.sending and not session._queue
        assert session.send_accepted == observed
        assert harness.peer.native_returns == returns_at_barrier
        harness.model.assert_epoch(
            old_epoch, chunks=chunks, accepted=payload[:prefix], observed=observed
        )
        expected_tx = [payload[start:end].hex() for start, end in zip(offsets, offsets[1:])]
        if observed > prior:
            expected_tx.append(payload[prior:observed].hex())
        assert [fields["data"] for event, fields in records if event == "tx"] == expected_tx
        assert [
            (fields["requested"], fields["accepted"], fields["uncertain"])
            for event, fields in records
            if event == "send_result"
        ] == [(len(payload), observed, uncertain), (len(queued), 0, False)]
        assert any(
            f"accepted {observed}/{len(payload)}, uncertain={uncertain}" in notice
            for notice in notices
        )
        # Offers may overlap only in their unaccepted suffixes. Exact native
        # bytes and per-request observations above prove no accepted replay;
        # the queued tag has not been submitted at all.
        assert all(len(chunk) <= 256 for chunk in chunks)
        assert b"".join(bytes.fromhex(data) for data in expected_tx) == payload[:observed]
        await harness.next_peer()
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        assert session._generation > old_generation
        new_epoch = harness.transport.info()["epoch"]
        assert new_epoch != old_epoch
        before_fresh = len(records)
        assert session._submit(fresh, "direct").ok
        async with asyncio.timeout(3):
            await session.wait_idle()
        assert session.state == "CONNECTED", session.last_error
        assert (
            b"".join(
                bytes.fromhex(fields["data"])
                for event, fields in records[before_fresh:]
                if event == "tx"
            )
            == fresh
        )
        assert [
            (fields["requested"], fields["accepted"], fields["uncertain"])
            for event, fields in records[before_fresh:]
            if event == "send_result"
        ] == [(len(fresh), len(fresh), False)]
        harness.model.assert_epoch(
            old_epoch, chunks=chunks, accepted=payload[:prefix], observed=observed
        )
        return harness.model, new_epoch, fresh
    finally:
        harness.barrier.crashed.set()
        gate.set()
        await session.shutdown()
        await harness.__aexit__(None, None, None)


@pytest.mark.parametrize("kind", FAULT_KINDS)
@pytest.mark.parametrize("boundary,prefix", SESSION_FAULT_CASES)
async def test_actual_session_boundary_fault_matrix(boundary, prefix, kind):
    model, epoch, fresh = await exercise_session_boundary(boundary, prefix, kind)
    model.assert_epoch(
        epoch, chunks=healthy_submissions(fresh, 256), accepted=fresh, observed=len(fresh)
    )


@pytest.mark.parametrize("replay", [False, True], ids=["fixed", "deliberately-replaying"])
@pytest.mark.parametrize("kind", FAULT_KINDS)
async def test_actual_session_model_oracle_rejects_replaying_client(replay, kind):
    model, epoch, fresh = await exercise_session_boundary("after_return", 65, kind, replay=replay)
    if replay:
        with pytest.raises(AssertionError, match="model TX provenance"):
            model.assert_epoch(
                epoch, chunks=healthy_submissions(fresh, 256), accepted=fresh, observed=len(fresh)
            )
        # Session's logs alone cannot detect a client-side reconnect replay;
        # the independent native model observes the actual old-tag bytes.
        failed_offset = boundary_request_offsets("after_return", 65)[-1]
        assert model.accepted_bytes(epoch) == (
            tagged_payload("old-session", 4097)[failed_offset : failed_offset + 256] + fresh
        )
        assert model.observed_count(epoch) == 256 + len(fresh)
    else:
        model.assert_epoch(
            epoch, chunks=healthy_submissions(fresh, 256), accepted=fresh, observed=len(fresh)
        )


async def test_actual_session_disconnect_settles_pending_write_without_replay():
    harness = WorkerHarness()
    gate = asyncio.Event()
    session = GatedSession(harness.transport, concurrent_io=True, rx_gate=gate)
    try:
        await session.connect()
        await harness.prefill()
        assert await harness.transport.write(b"X" * 64, 1) == 64
        assert session._submit(b"pending", "direct").ok
        await wait_event(harness.peer.blocked)
        before = harness.peer.accepted
        await asyncio.wait_for(session.disconnect(), 4)
        assert session.state == "DISCONNECTED"
        assert not session._owns_transport and not session.sending
        assert harness.peer.accepted == before
        assert not session._queue
        assert harness.process.returncode is not None
    finally:
        gate.set()
        await session.shutdown()
        await harness.__aexit__(None, None, None)


@pytest.mark.parametrize("concurrent", [True, False])
async def test_session_reports_the_cause_and_code_of_an_idle_native_failure(concurrent):
    harness = WorkerHarness()
    notices, records = [], []
    logger = SimpleNamespace(emit=lambda event, **fields: records.append((event, fields)))
    session = Session(
        harness.transport, concurrent_io=concurrent, notify=notices.append, logger=logger
    )
    try:
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        await wait_event(harness.peer.entered)
        harness.peer.fault = atlantic.ProtocolError(
            -5, "Atlantic response is missing its framing marker"
        )
        async with asyncio.timeout(3):
            while session.state != "DISCONNECTED":
                await asyncio.sleep(0.001)
        assert notices.count("Transport failed: Atlantic response is missing its framing marker")
        assert not any("worker" in notice or "closed" in notice for notice in notices)
        states = [fields["code"] for event, fields in records if event == "state"]
        assert "connection" in states
        assert not session._owns_transport
        assert harness.peer.closed and harness.transport._process is None
    finally:
        await session.shutdown()
        await harness.__aexit__(None, None, None)
