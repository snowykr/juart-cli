"""Physical macOS memory acceptance through Session. Opt in explicitly.

JUART_RUN_MACOS_MEMORY=1
JUART_MACOS_MEMORY_INSTANCE=<exact in-system memory instance name>
The FPGA must already be configured with a design that exposes that runtime-modifiable
memory and a JTAG UART. The test writes back exactly the contents it read, so memory
contents are unchanged afterwards. It never programs the FPGA.
"""

import os
import sys

import pytest

from juart import _memfile
from juart.backends.macos import MacOSTransport
from juart.memory import MacOSMemory
from juart.session import Session

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(
        sys.platform != "darwin" or os.environ.get("JUART_RUN_MACOS_MEMORY") != "1",
        reason="physical macOS memory tests require JUART_RUN_MACOS_MEMORY=1 on macOS",
    ),
]


def _geometry(path):
    text = path.read_text()
    width = int(text.split("WIDTH=", 1)[1].split(";", 1)[0])
    depth = int(text.split("DEPTH=", 1)[1].split(";", 1)[0])
    return width, depth


async def test_physical_memory_round_trip_keeps_uart_and_contents(tmp_path):
    instance = os.environ["JUART_MACOS_MEMORY_INSTANCE"]
    notices = []
    session = Session(MacOSTransport(), memory=MacOSMemory(), notify=notices.append)
    try:
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        first = tmp_path / "first dump.mif"
        assert (await session.execute(f'memget {instance} "{first}"')).ok, session.last_error
        assert session.state == "CONNECTED"
        width, depth = _geometry(first)
        words = _memfile.parse(first.read_bytes(), ".mif", width, depth)

        if width <= _memfile.MAX_HEX_WIDTH:
            as_hex = tmp_path / "first dump.hex"
            assert (await session.execute(f'mget {instance} "{as_hex}"')).ok, session.last_error
            assert _memfile.parse(as_hex.read_bytes(), ".hex", width, depth) == words

        assert (await session.execute(f'memeset {instance} "{first}"')).ok, session.last_error
        second = tmp_path / "second dump.mif"
        assert (await session.execute(f'mget {instance} "{second}"')).ok, session.last_error
        assert _memfile.parse(second.read_bytes(), ".mif", width, depth) == words
        assert session.state == "CONNECTED"
        assert any("no UART bytes were replayed" in notice for notice in notices)
    finally:
        await session.shutdown()
