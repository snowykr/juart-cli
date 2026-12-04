"""Physical macOS memory acceptance through Session. Opt in explicitly.

JUART_RUN_MACOS_MEMORY=1
JUART_MACOS_MEMORY_INSTANCE=<exact in-system memory instance name>
The FPGA must already be configured with a design that exposes that runtime-modifiable
memory and a JTAG UART. The test writes a different pattern, reads it back, then restores
the original contents and checks them. It never programs the FPGA.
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


async def test_physical_memory_write_read_and_restore(tmp_path):
    instance = os.environ["JUART_MACOS_MEMORY_INSTANCE"]
    notices = []
    session = Session(MacOSTransport(), memory=MacOSMemory(), notify=notices.append)

    async def run(command):
        result = await session.execute(command)
        assert result.ok, session.last_error
        assert session.state == "CONNECTED"

    try:
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        original = tmp_path / "original.mif"
        await run(f'memget {instance} "{original}"')
        width, depth = _geometry(original)
        words = _memfile.parse(original.read_bytes(), ".mif", width, depth)
        suffix = ".hex" if width <= _memfile.MAX_HEX_WIDTH else ".mif"
        if suffix == ".hex":
            as_hex = tmp_path / "original.hex"
            await run(f'mget {instance} "{as_hex}"')
            assert _memfile.parse(as_hex.read_bytes(), ".hex", width, depth) == words

        # Inverting every word proves the write reached each address.
        changed = [word ^ ((1 << width) - 1) for word in words]
        pattern = tmp_path / ("pattern" + suffix)
        pattern.write_bytes(_memfile.serialize(changed, suffix, width))
        try:
            await run(f'memeset {instance} "{pattern}"')
            readback = tmp_path / "readback.mif"
            await run(f'mget {instance} "{readback}"')
            assert _memfile.parse(readback.read_bytes(), ".mif", width, depth) == changed
        finally:
            await session.execute(f'memeset {instance} "{original}"')
        restored = tmp_path / "restored.mif"
        await run(f'mget {instance} "{restored}"')
        assert _memfile.parse(restored.read_bytes(), ".mif", width, depth) == words
        assert any("no UART bytes were replayed" in notice for notice in notices)
    finally:
        await session.shutdown()
