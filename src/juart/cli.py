"""Package entry point and non-interactive device discovery commands."""

import argparse
import asyncio
import os
import platform
import shutil
import signal
import sys
from pathlib import Path

from juart import __version__


def _index(value: str, minimum: int, maximum: int | None) -> int:
    try:
        index = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("index must be an integer") from exc
    if index < minimum or (maximum is not None and index > maximum):
        expected = f"{minimum} or greater" if maximum is None else f"from {minimum} to {maximum}"
        raise argparse.ArgumentTypeError(f"index must be {expected}")
    return index


def device_index(value: str) -> int:
    # Both drivers number JTAG chain devices from 1.
    return _index(value, 1, None)


def instance_index(value: str) -> int:
    # Both drivers accept JTAG UART instance IDs 0 to 255.
    return _index(value, 0, 255)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="juart",
        description="JTAG UART terminal: :direct, :buffer, :help, :disconnect, :quit",
        epilog=(
            "examples:\n"
            "  juart --list-cables\n"
            '  juart --cable "<name from --list-cables>" --device 1 --instance 0\n'
            "  juart --copy-examples ./juart-examples\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    result.add_argument("--version", action="version", version=f"juart {__version__}")
    result.add_argument(
        "--driver",
        choices=["auto", "quartus", "macos"],
        default="auto",
        help="backend: auto selects macos on macOS and quartus on Windows/Linux (default: auto)",
    )
    discovery = result.add_mutually_exclusive_group()
    discovery.add_argument(
        "--list-drivers",
        action="store_true",
        help="print each driver and whether it is available, then exit",
    )
    discovery.add_argument(
        "--list-cables", action="store_true", help="print the detected JTAG cables, then exit"
    )
    discovery.add_argument(
        "--copy-examples",
        metavar="DIRECTORY",
        help="copy bundled scripts and FPGA examples to a new directory without Quartus",
    )
    result.add_argument("--cable", help="exact cable identifier reported by --list-cables")
    result.add_argument(
        "--device",
        type=device_index,
        help="device position in the JTAG chain, starting at 1 (default: the only device)",
    )
    result.add_argument(
        "--instance",
        type=instance_index,
        help="JTAG UART instance ID, 0-255 (default: the only instance)",
    )
    result.add_argument("--quartus-root", help="Quartus directory (or QUARTUS_ROOTDIR)")
    result.add_argument(
        "--hdl-dir",
        help=(
            "directory containing memset.tcl/memget.tcl (default: bundled example scripts; "
            "use a native Windows path on Windows; macOS runs them in embedded Tcl)"
        ),
    )
    result.add_argument("--shell", help="shell executable for :! (cmd, PowerShell, or POSIX shell)")
    return result


def resolve_driver(driver: str, system: str | None = None) -> str:
    system = platform.system() if system is None else system
    expected = {"Darwin": "macos", "Windows": "quartus", "Linux": "quartus"}.get(system)
    if expected is None:
        raise ValueError(f"Unsupported platform: {system}; use macOS, Windows, or Linux.")
    if driver not in {"auto", expected}:
        raise ValueError(f"Driver {driver} is unsupported on {system}; use --driver {expected}.")
    return expected


def create_session(transport, target, memory, *, concurrent_io: bool):
    """Build a session whose logger reports its own failures as session notices."""
    from juart.logging import JsonLogger
    from juart.session import Session

    def log_error(message: str) -> None:
        if session.notify is None:
            print(f"juart: {message}", file=sys.stderr)
        else:
            session.log_error(message)

    session = Session(
        transport,
        target,
        logger=JsonLogger(on_error=log_error),
        memory=memory,
        concurrent_io=concurrent_io,
    )
    return session


async def run(args: argparse.Namespace) -> int:
    if args.copy_examples is not None:
        source = (Path(__file__).resolve().parent / "examples").resolve()
        destination = Path(args.copy_examples).expanduser().resolve()
        if destination == source or source in destination.parents:
            raise ValueError("example destination must be outside the bundled examples directory")
        shutil.copytree(source, destination)
        print(f"Copied examples to {destination}")
        return 0

    # Vendor loading occurs only in an isolated backend child, never at CLI import.
    from juart.backends import macos, quartus
    from juart.backends.base import Target, TransportError

    if args.list_drivers:
        for driver, status in (
            ("quartus", quartus.availability(args.quartus_root)),
            ("macos", macos.availability()),
        ):
            label = "available" if status["available"] else "unavailable"
            print(f"{driver}\t{label}\t{status['detail']}")
        return 0
    driver = resolve_driver(args.driver)
    if driver == "macos" and args.quartus_root is not None:
        raise ValueError("--quartus-root is unsupported with the macos driver.")
    if args.list_cables:
        try:
            cables = (
                await macos.list_cables()
                if driver == "macos"
                else await quartus.list_cables(args.quartus_root)
            )
        except (TransportError, OSError, ValueError) as exc:
            print(f"juart: {exc}", file=sys.stderr)
            return 1
        if not cables:
            print("No JTAG cables detected.", file=sys.stderr)
            return 1
        for cable in cables:
            print(cable)
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(
            "juart: an interactive terminal is required; use --help for discovery options.",
            file=sys.stderr,
        )
        return 2

    from juart.memory import MacOSMemory, QuartusMemory
    from juart.terminal import run_terminal

    transport = (
        macos.MacOSTransport() if driver == "macos" else quartus.QuartusTransport(args.quartus_root)
    )
    session = create_session(
        transport,
        Target(args.cable, args.device, args.instance),
        (
            MacOSMemory(args.hdl_dir)
            if driver == "macos"
            else QuartusMemory(args.quartus_root, args.hdl_dir)
        ),
        concurrent_io=driver == "macos",
    )
    return await run_terminal(session, shell=args.shell)


def _discard_output_after_hangup() -> None:
    # Text still buffered for the closed terminal can never be written. Without
    # this, the interpreter's exit-time flush fails and replaces the exit status.
    for stream in (sys.stdout, sys.stderr):
        try:
            descriptor = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(descriptor, stream.fileno())
            finally:
                os.close(descriptor)
        except (OSError, ValueError, AttributeError):
            pass


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        status = asyncio.run(run(args))
        if hasattr(signal, "SIGHUP") and status == 128 + signal.SIGHUP:
            _discard_output_after_hangup()
        return status
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(f"juart: {exc}", file=sys.stderr)
        return 1
