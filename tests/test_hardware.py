"""Physical echo acceptance. Opt in explicitly; never programs or resets hardware.

JUART_RUN_HARDWARE=1
JUART_HARDWARE_ROOT=<Quartus installation>
JUART_HARDWARE_CABLE=<exact cable name>
The connected FPGA must already contain a JTAG UART byte-echo (loopback) design.
"""

import asyncio
import json
import os

import pytest

from juart.backends.base import Target
from juart.backends.quartus import QuartusTransport
from juart.logging import JsonLogger
from juart.session import Session

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(
        os.environ.get("JUART_RUN_HARDWARE") != "1",
        reason="physical FPGA tests require explicit JUART_RUN_HARDWARE=1 opt-in",
    ),
]


@pytest.fixture
async def board():
    root = os.environ["JUART_HARDWARE_ROOT"]
    cable = os.environ["JUART_HARDWARE_CABLE"]
    target = Target(
        cable,
        int(os.environ.get("JUART_HARDWARE_DEVICE", "1")),
        int(os.environ.get("JUART_HARDWARE_INSTANCE", "0")),
    )
    received = bytearray()
    diagnostics = []
    session = Session(
        QuartusTransport(root),
        target,
        on_rx=received.extend,
        notify=diagnostics.append,
        logger=JsonLogger(),
    )
    try:
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        # Finish draining any earlier terminal data before this test owns its RX stream.
        await asyncio.sleep(0.1)
        received.clear()
        yield session, received, diagnostics
    finally:
        await session.shutdown()
        assert session.state == "DISCONNECTED", diagnostics


async def expect_echo(session, received, payload, diagnostics):
    async with asyncio.timeout(40):
        await session.wait_idle()
        while len(received) < len(payload) and session.state == "CONNECTED":
            await asyncio.sleep(0.01)
    assert session.state == "CONNECTED", diagnostics
    assert bytes(received) == payload, {
        "expected_length": len(payload),
        "received_length": len(received),
        "expected_prefix": payload[:64].hex(),
        "received_prefix": received[:64].hex(),
        "diagnostics": diagnostics,
    }


async def test_physical_direct_echo_and_explicit_enter(board):
    session, received, diagnostics = board
    assert (await session.key("a")).ok
    await expect_echo(session, received, b"a", diagnostics)
    received.clear()
    assert (await session.key("enter")).ok
    await expect_echo(session, received, b"\r", diagnostics)


@pytest.mark.parametrize("length", [0, 3, 63, 64, 65, 256, 4096])
async def test_physical_buffer_exact_payload(board, length):
    session, received, diagnostics = board
    payload = bytes(65 + (index % 26) for index in range(length))
    assert (await session.execute("buffer")).ok
    assert (await session.paste(payload.decode("ascii"))).ok
    assert received == b""
    assert (await session.key("enter")).ok
    await expect_echo(session, received, payload, diagnostics)
    # Give the RX worker time to expose an unintended trailing control byte.
    await asyncio.sleep(0.2)
    assert bytes(received) == payload
    assert session.send_requested == length
    assert session.buffer == ""


async def test_physical_hex_raw_bytes_and_log(board, tmp_path):
    session, received, diagnostics = board
    path = tmp_path / "physical-uart.jsonl"
    assert (await session.execute(f'log start "{path}"')).ok
    # Exclude 04 (EOT): some JTAG UART echo designs treat it as a stop command.
    payload = bytes.fromhex("00 01 08 09 0a 0d 1b 3a 7f 80 fe ff")
    assert (await session.execute("hex " + payload.hex(" "))).ok
    await expect_echo(session, received, payload, diagnostics)
    assert (await session.execute("log stop")).ok
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert b"".join(bytes.fromhex(r["data"]) for r in records if r["event"] == "tx") == payload
    assert b"".join(bytes.fromhex(r["data"]) for r in records if r["event"] == "rx") == payload


async def test_physical_release_external_acquisition_and_reconnect(board):
    session, received, diagnostics = board
    await session.execute("buffer")
    await session.paste("held")
    await session.disconnect()
    assert session.state == "DISCONNECTED"
    assert session.buffer == "held"
    other = QuartusTransport(os.environ["JUART_HARDWARE_ROOT"])
    try:
        await other.connect(session.target)
        assert other.info()["connected"]
    finally:
        await other.close()
    await session.connect()
    assert session.state == "CONNECTED"
    assert session.mode == "buffer" and session.buffer == "held"
    assert received == b""
    await session.key("enter")
    await expect_echo(session, received, b"held", diagnostics)
