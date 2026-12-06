"""Physical Quartus memory acceptance through Session. Opt in explicitly.

JUART_RUN_QUARTUS_MEMORY=1
JUART_QUARTUS_MEMORY_INSTANCE=<exact in-system memory instance name>
JUART_HARDWARE_ROOT=<Quartus installation that contains quartus_stp>
JUART_HARDWARE_CABLE=<exact cable name from `juart --list-cables`>
JUART_HARDWARE_DEVICE and JUART_HARDWARE_INSTANCE are optional, as in tests/test_hardware.py.
The FPGA must already be configured with a design that exposes that runtime-modifiable
memory and a JTAG UART. The test writes a different pattern, reads it back, then restores
the original contents and checks them. It never programs the FPGA.
A missing variable, or a platform without the quartus driver, skips the test and says why;
tests/test_macos_memory_hardware.py is the macOS counterpart.

Example (Linux; on Windows set the same variables with $env:NAME = "value"):
  JUART_RUN_QUARTUS_MEMORY=1 JUART_QUARTUS_MEMORY_INSTANCE=<name> \
    JUART_HARDWARE_ROOT=<Quartus installation> JUART_HARDWARE_CABLE='<cable>' \
    uv run pytest -q tests/test_quartus_memory_hardware.py
"""

import os
import platform
from collections.abc import Mapping

import pytest
from test_hardware import QUARTUS_ENVIRONMENT, Board, board_session, board_settings

from juart import _memfile
from juart.backends.base import Target
from juart.memory import QuartusMemory


def memory_settings(
    environ: Mapping[str, str], system: str | None = None
) -> tuple[Board, str] | str:
    """Return the board and memory instance for the round trip, or the skip reason."""
    system = platform.system() if system is None else system
    if environ.get("JUART_RUN_QUARTUS_MEMORY") == "1" and system == "Darwin":
        # Said before any variable is asked for: none of them makes it run here.
        return (
            "the Quartus memory round trip runs on Windows and Linux; "
            "tests/test_macos_memory_hardware.py covers macOS"
        )
    board = board_settings(environ, system, opt_in="JUART_RUN_QUARTUS_MEMORY")
    if isinstance(board, str):
        return board
    instance = environ.get("JUART_QUARTUS_MEMORY_INSTANCE")
    if not instance:
        return "JUART_RUN_QUARTUS_MEMORY=1 also requires JUART_QUARTUS_MEMORY_INSTANCE"
    return board, instance


_MEMORY = memory_settings(os.environ)


def test_memory_round_trip_is_not_selected_without_its_own_opt_in():
    for environ in ({}, QUARTUS_ENVIRONMENT, {**QUARTUS_ENVIRONMENT, "JUART_RUN_HARDWARE": "1"}):
        assert memory_settings({**environ, "JUART_QUARTUS_MEMORY_INSTANCE": "ram"}, "Linux") == (
            "physical FPGA tests require explicit JUART_RUN_QUARTUS_MEMORY=1 opt-in"
        )


def test_memory_round_trip_selection_requires_quartus_and_an_instance():
    opted = {"JUART_RUN_QUARTUS_MEMORY": "1", **QUARTUS_ENVIRONMENT}
    assert memory_settings(opted, "Linux") == (
        "JUART_RUN_QUARTUS_MEMORY=1 also requires JUART_QUARTUS_MEMORY_INSTANCE"
    )
    for environ in (
        {"JUART_RUN_QUARTUS_MEMORY": "1"},
        {**opted, "JUART_QUARTUS_MEMORY_INSTANCE": "ram"},
    ):
        assert memory_settings(environ, "Darwin").startswith(
            "the Quartus memory round trip runs on Windows and Linux"
        )
    assert memory_settings({**opted, "JUART_HARDWARE_DRIVER": "macos"}, "Linux").startswith(
        "JUART_HARDWARE_DRIVER: "
    )
    assert memory_settings({"JUART_RUN_QUARTUS_MEMORY": "1"}, "Windows").endswith(
        "also requires JUART_HARDWARE_CABLE and JUART_HARDWARE_ROOT"
    )
    board, instance = memory_settings({**opted, "JUART_QUARTUS_MEMORY_INSTANCE": "ram"}, "Linux")
    assert board == Board("quartus", "/opt/quartus", Target("USB-Blaster [USB-0]", 1, 0))
    assert instance == "ram"


def _geometry(path):
    text = path.read_text()
    width = int(text.split("WIDTH=", 1)[1].split(";", 1)[0])
    depth = int(text.split("DEPTH=", 1)[1].split(";", 1)[0])
    return width, depth


@pytest.mark.hardware
async def test_physical_quartus_memory_write_read_and_restore(tmp_path):
    if isinstance(_MEMORY, str):
        pytest.skip(_MEMORY)
    selected, instance = _MEMORY
    notices = []
    session = board_session(selected, memory=QuartusMemory(selected.root), notify=notices.append)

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
