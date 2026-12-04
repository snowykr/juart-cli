"""Package entry point and non-interactive device discovery commands."""

import argparse
import asyncio
import shutil
import sys
from pathlib import Path

from juart import __version__


def nonnegative_index(value: str) -> int:
    try:
        index = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("index must be an integer") from exc
    if index < 0:
        raise argparse.ArgumentTypeError("index must be nonnegative")
    return index


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="juart",
        description="JTAG UART terminal: :direct, :buffer, :help, :disconnect, :quit",
        epilog=(
            "Use native Windows Python or a Linux Python/Quartus runtime in WSL. "
            "Install the matching cable OS driver separately. "
            "Buffer Enter submits only edited bytes (empty is a no-op); direct Enter sends CR. Use :hex 0d for an explicit CR. Direct Ctrl+D sends 0x04."
        ),
    )
    result.add_argument("--version", action="version", version=f"juart {__version__}")
    result.add_argument("--driver", choices=["quartus"], default="quartus")
    discovery = result.add_mutually_exclusive_group()
    discovery.add_argument("--list-drivers", action="store_true")
    discovery.add_argument("--list-cables", action="store_true")
    discovery.add_argument(
        "--copy-examples",
        metavar="DIRECTORY",
        help="copy bundled scripts and FPGA examples to a new directory without Quartus",
    )
    result.add_argument("--cable", help="exact cable identifier reported by --list-cables")
    result.add_argument("--device", type=nonnegative_index, help="driver-reported device index")
    result.add_argument("--instance", type=nonnegative_index, help="driver-reported UART index")
    result.add_argument("--quartus-root", help="Quartus directory (or QUARTUS_ROOTDIR)")
    result.add_argument(
        "--hdl-dir",
        help=(
            "directory containing memset.tcl/memget.tcl (default: bundled example scripts; "
            "use a native Windows path on Windows)"
        ),
    )
    result.add_argument("--shell", help="shell executable for :! (cmd, PowerShell, or POSIX shell)")
    return result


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
    from juart.backends.base import Target, TransportError
    from juart.backends.quartus import QuartusTransport, availability, list_cables

    if args.list_drivers:
        status = availability(args.quartus_root)
        label = "available" if status["available"] else "unavailable"
        print(f"quartus\t{label}\t{status['detail']}")
        return 0
    if args.list_cables:
        try:
            cables = await list_cables(args.quartus_root)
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

    from juart.logging import JsonLogger
    from juart.memory import QuartusMemory
    from juart.session import Session
    from juart.terminal import run_terminal

    transport = QuartusTransport(args.quartus_root)

    def log_error(message: str) -> None:
        if session.notify is not None:
            session.notify(message)
        else:
            print(f"juart: {message}", file=sys.stderr)
        if session.on_change is not None:
            session.on_change()

    session = Session(
        transport,
        Target(args.cable, args.device, args.instance),
        logger=JsonLogger(on_error=log_error),
        memory=QuartusMemory(args.quartus_root, args.hdl_dir),
    )
    return await run_terminal(session, shell=args.shell)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(f"juart: {exc}", file=sys.stderr)
        return 1
