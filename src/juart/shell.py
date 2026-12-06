"""Shell selection and child lifetime; the terminal owns cooked-mode handoff."""

import asyncio
import os
import shutil
import signal
import subprocess
from contextlib import contextmanager
from pathlib import Path


class ShellError(ValueError):
    """The requested shell cannot be invoked safely with a known convention."""


# Runs `:! <command>` for a POSIX login shell whose command option is unknown.
POSIX_COMMAND_SHELL = "/bin/sh"


def resolve_shell(explicit: str | None = None) -> str:
    selected = explicit or os.environ.get("COMSPEC" if os.name == "nt" else "SHELL")
    if not selected:
        raise ShellError("Select a shell with --shell or set COMSPEC/SHELL.")
    executable = shutil.which(selected)
    if not executable:
        raise ShellError(
            f"Shell executable not found: {selected}. Select another with --shell <path>."
        )
    shell_argv(executable, "")
    return executable


def shell_argv(executable: str, command: str | None) -> list[str]:
    # PureWindowsPath is not used: normalize both separator styles for testability.
    name = Path(executable.replace("\\", "/")).name.lower().removesuffix(".exe")
    if name == "cmd":
        flags = ["/d", "/s", "/c"]
    elif name in {"powershell", "pwsh"}:
        flags = ["-NoLogo", "-NoProfile", "-Command"]
    elif name in {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"}:
        flags = ["-c"]
    elif os.name == "nt":
        raise ShellError(
            f"Unsupported shell convention: {executable}. "
            "Select cmd, PowerShell or a POSIX shell with --shell <path>."
        )
    else:
        # Any other POSIX shell opens as itself; a one-line command needs a known
        # option syntax, which the standard shell provides.
        return [executable] if command is None else [POSIX_COMMAND_SHELL, "-c", command]
    return [executable] if command is None else [executable, *flags, command]


@contextmanager
def child_console_signals():
    # Windows broadcasts CTRL_C_EVENT to CLI and child. A caught handler keeps
    # asyncio.Runner from cancelling the CLI; the child retains its own handler.
    # POSIX SIGINT is routed by the terminal's context-aware Keys.SIGINT binding.
    previous = None
    if os.name == "nt":
        previous = signal.signal(signal.SIGINT, lambda signum, frame: None)
    try:
        yield
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


async def _wait_shell(process: asyncio.subprocess.Process | subprocess.Popen) -> int:
    if not isinstance(process, subprocess.Popen):
        return await process.wait()
    # Polling keeps cancellation bounded without leaving an executor thread
    # blocked in Popen.wait() if the child cannot be reaped.
    while (returncode := process.poll()) is None:
        await asyncio.sleep(0.05)
    return returncode


async def run_shell(command: str | None, executable: str) -> int:
    """Run explicit user text with inherited terminal streams, then reap the child."""
    args = shell_argv(executable, command)
    with child_console_signals():
        try:
            if os.name == "nt" and args[1:4] == ["/d", "/s", "/c"]:
                # CMD does not decode CRT backslash-escaped quotes. Popen accepts
                # a raw Windows command line; /s removes only our outer quotes.
                prefix = subprocess.list2cmdline(args[:-1])
                process = subprocess.Popen(f'{prefix} "{command}"', executable=executable)
            else:
                process = await asyncio.create_subprocess_exec(*args)
        except OSError as exc:
            raise ShellError(f"Cannot start shell: {exc}") from exc
        try:
            return await _wait_shell(process)
        except (asyncio.CancelledError, KeyboardInterrupt):
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(_wait_shell(process), timeout=2.0)
                except TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await asyncio.wait_for(_wait_shell(process), timeout=2.0)
            raise
