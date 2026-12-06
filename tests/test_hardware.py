"""Physical UART echo acceptance. Opt in explicitly; never programs or resets hardware.

  JUART_RUN_HARDWARE=1
  JUART_HARDWARE_CABLE=<exact cable name from `juart --list-cables`>
  JUART_HARDWARE_ROOT=<Quartus installation>   quartus driver only, where it is required
  JUART_HARDWARE_DRIVER=auto|quartus|macos     optional; `auto` selects as `juart --driver auto`
  JUART_HARDWARE_DEVICE, JUART_HARDWARE_INSTANCE
      optional; the quartus driver defaults to device 1 and instance 0, and the macos
      driver selects the only JTAG UART on the cable
The connected FPGA must already contain a JTAG UART byte-echo (loopback) design.
A missing or unusable variable skips the physical tests and says which one.

Examples:
  PowerShell (Windows):
    $env:JUART_RUN_HARDWARE = "1"
    $env:JUART_HARDWARE_ROOT = "<Quartus installation>"
    $env:JUART_HARDWARE_CABLE = "<cable>"
    uv run pytest -q tests/test_hardware.py
  Linux:
    JUART_RUN_HARDWARE=1 JUART_HARDWARE_ROOT=<Quartus installation> \
      JUART_HARDWARE_CABLE='<cable>' uv run pytest -q tests/test_hardware.py
  macOS:
    JUART_RUN_HARDWARE=1 JUART_HARDWARE_CABLE='<cable>' uv run pytest -q tests/test_hardware.py

The memory round trips are separate opt-ins: tests/test_quartus_memory_hardware.py and
tests/test_macos_memory_hardware.py.
"""

import asyncio
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

import pytest

from juart.backends.base import Target
from juart.backends.macos import MacOSTransport
from juart.backends.quartus import QuartusTransport
from juart.cli import resolve_driver
from juart.logging import JsonLogger
from juart.session import Session


@dataclass(frozen=True)
class Board:
    driver: str
    root: str | None
    target: Target


def board_settings(
    environ: Mapping[str, str], system: str | None = None, *, opt_in: str = "JUART_RUN_HARDWARE"
) -> Board | str:
    """Return the board the environment selects, or the reason its tests are skipped."""
    if environ.get(opt_in) != "1":
        return f"physical FPGA tests require explicit {opt_in}=1 opt-in"
    try:
        driver = resolve_driver(environ.get("JUART_HARDWARE_DRIVER") or "auto", system)
    except ValueError as exc:
        return f"JUART_HARDWARE_DRIVER: {exc}"
    quartus = driver == "quartus"
    required = ["JUART_HARDWARE_CABLE", *(["JUART_HARDWARE_ROOT"] if quartus else [])]
    missing = [name for name in required if not environ.get(name)]
    if missing:
        return f"{opt_in}=1 with the {driver} driver also requires {' and '.join(missing)}"
    numbers = []
    for name, default in (("JUART_HARDWARE_DEVICE", 1), ("JUART_HARDWARE_INSTANCE", 0)):
        value = environ.get(name)
        try:
            # The macos driver selects the only UART itself; nothing is assumed for it.
            numbers.append(int(value) if value else default if quartus else None)
        except ValueError:
            return f"{name} must be an integer, not {value!r}"
    return Board(
        driver,
        environ["JUART_HARDWARE_ROOT"] if quartus else None,
        Target(environ["JUART_HARDWARE_CABLE"], *numbers),
    )


def _transport(board: Board):
    # The same choice juart.cli.run() makes once resolve_driver() has named the driver.
    return MacOSTransport() if board.driver == "macos" else QuartusTransport(board.root)


def board_session(settings: Board | str, **options) -> Session:
    """Skip on a reason; only a selected board ever constructs a transport."""
    if isinstance(settings, str):
        pytest.skip(settings)
    return Session(
        _transport(settings),
        settings.target,
        concurrent_io=settings.driver == "macos",
        **options,
    )


_ECHO = board_settings(os.environ)

QUARTUS_ENVIRONMENT = {
    "JUART_HARDWARE_ROOT": "/opt/quartus",
    "JUART_HARDWARE_CABLE": "USB-Blaster [USB-0]",
}


def test_hardware_is_not_selected_without_the_opt_in():
    for environ in ({}, {"JUART_RUN_HARDWARE": "0"}, QUARTUS_ENVIRONMENT):
        for system in ("Linux", "Windows", "Darwin"):
            reason = board_settings(environ, system)
            assert reason == "physical FPGA tests require explicit JUART_RUN_HARDWARE=1 opt-in"
    # The memory round trip's opt-in does not select the echo suite.
    assert isinstance(
        board_settings({**QUARTUS_ENVIRONMENT, "JUART_RUN_QUARTUS_MEMORY": "1"}, "Linux"), str
    )


@pytest.mark.parametrize(
    "system,extra,missing",
    [
        ("Linux", {}, "JUART_HARDWARE_CABLE and JUART_HARDWARE_ROOT"),
        ("Windows", {"JUART_HARDWARE_ROOT": "C:/quartus"}, "JUART_HARDWARE_CABLE"),
        ("Linux", {"JUART_HARDWARE_CABLE": "cable"}, "JUART_HARDWARE_ROOT"),
        (
            "Linux",
            {"JUART_HARDWARE_CABLE": "cable", "JUART_HARDWARE_ROOT": ""},
            "JUART_HARDWARE_ROOT",
        ),
        ("Darwin", {}, "JUART_HARDWARE_CABLE"),
        ("Darwin", {"JUART_HARDWARE_ROOT": "/opt/quartus"}, "JUART_HARDWARE_CABLE"),
    ],
)
def test_opt_in_with_a_missing_variable_skips_before_any_transport_exists(
    monkeypatch, system, extra, missing
):
    reason = board_settings({"JUART_RUN_HARDWARE": "1", **extra}, system)
    assert isinstance(reason, str) and reason.endswith(f"also requires {missing}")
    module = sys.modules[__name__]
    for name in ("_transport", "MacOSTransport", "QuartusTransport", "Session"):
        monkeypatch.setattr(
            module, name, lambda *args, **kwargs: pytest.fail("constructed without a board")
        )
    with pytest.raises(pytest.skip.Exception, match=missing):
        board_session(reason)


def test_board_selection_follows_the_cli_driver_rules():
    opted = {"JUART_RUN_HARDWARE": "1", **QUARTUS_ENVIRONMENT}
    for system in ("Linux", "Windows"):
        assert board_settings(opted, system) == Board(
            "quartus", "/opt/quartus", Target("USB-Blaster [USB-0]", 1, 0)
        )
    numbered = {**opted, "JUART_HARDWARE_DEVICE": "2", "JUART_HARDWARE_INSTANCE": "5"}
    assert board_settings(numbered, "Linux").target == Target("USB-Blaster [USB-0]", 2, 5)
    # The macos driver takes no Quartus root and is not told which UART to expect.
    assert board_settings(opted, "Darwin") == Board("macos", None, Target("USB-Blaster [USB-0]"))
    assert board_settings(numbered, "Darwin").target == Target("USB-Blaster [USB-0]", 2, 5)
    assert board_settings({**opted, "JUART_HARDWARE_DRIVER": "macos"}, "Darwin").driver == "macos"
    for driver, system in (("quartus", "Darwin"), ("macos", "Linux"), ("other", "Linux")):
        reason = board_settings({**opted, "JUART_HARDWARE_DRIVER": driver}, system)
        assert isinstance(reason, str) and reason.startswith("JUART_HARDWARE_DRIVER: ")
    assert "Unsupported platform" in board_settings(opted, "Plan9")
    assert board_settings({**opted, "JUART_HARDWARE_DEVICE": "first"}, "Linux") == (
        "JUART_HARDWARE_DEVICE must be an integer, not 'first'"
    )


def test_transport_matches_the_selected_driver():
    quartus = _transport(Board("quartus", "/opt/quartus", Target("cable", 1, 0)))
    assert isinstance(quartus, QuartusTransport) and quartus.root == "/opt/quartus"
    assert isinstance(_transport(Board("macos", None, Target("cable"))), MacOSTransport)


@pytest.fixture
async def board():
    received = bytearray()
    diagnostics = []
    session = board_session(
        _ECHO, on_rx=received.extend, notify=diagnostics.append, logger=JsonLogger()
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


@pytest.mark.hardware
async def test_physical_direct_echo_and_explicit_enter(board):
    session, received, diagnostics = board
    assert (await session.key("a")).ok
    await expect_echo(session, received, b"a", diagnostics)
    received.clear()
    assert (await session.key("enter")).ok
    await expect_echo(session, received, b"\r", diagnostics)


@pytest.mark.hardware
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


@pytest.mark.hardware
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


@pytest.mark.hardware
async def test_physical_release_external_acquisition_and_reconnect(board):
    session, received, diagnostics = board
    await session.execute("buffer")
    await session.paste("held")
    await session.disconnect()
    assert session.state == "DISCONNECTED"
    assert session.buffer == "held"
    other = _transport(_ECHO)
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
