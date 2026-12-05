"""Real POSIX terminal signals complement prompt_toolkit's synthetic pipe tests."""

import os
import re
import select
import shlex
import shutil
import signal
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY signal integration")


def test_shell_ctrl_c_returns_to_cli_in_real_terminal():
    import fcntl
    import pty
    import struct
    import termios

    shell = shutil.which("sh")
    assert shell
    pid, master = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm-256color"
        # Exercise the real CLI/terminal/shell without probing an attached cable.
        script = """
from juart.backends import quartus, macos
from juart.backends.base import TransportError
from juart.cli import main
class UnavailableTransport:
    def __init__(self, *args, **kwargs): pass
    async def connect(self, target):
        raise TransportError('hardware-free PTY peer is disconnected', code='target')
    async def close(self): pass
    def info(self): return {'driver': 'pty-test', 'connected': False}
quartus.QuartusTransport = macos.MacOSTransport = UnavailableTransport
raise SystemExit(main())
"""
        os.execv(sys.executable, [sys.executable, "-c", script, "--shell", shell])
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
    captured = bytearray()
    reaped = False
    answered_cpr = 0

    def collect():
        nonlocal answered_cpr
        if select.select([master], [], [], 0.05)[0]:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                return False
            if not chunk:
                return False
            captured.extend(chunk)
            requests = captured.count(b"\x1b[6n")
            while answered_cpr < requests:
                os.write(master, b"\x1b[1;1R")
                answered_cpr += 1
        return True

    def wait_for(text, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            visible = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", bytes(captured))
            if text.encode() in visible:
                return
            if not collect():
                break
        pytest.fail(
            f"Missing {text!r} in terminal output: {captured.decode(errors='replace')[-5000:]}"
        )

    try:
        wait_for("[direct]")
        # The ready marker comes from the already-executing child, not a shell
        # builtin before a later spawn (which would race the process-group signal).
        child = "import time; print('JUART_' + 'READY', flush=True); time.sleep(10)"
        command = f":! exec {shlex.quote(sys.executable)} -c {shlex.quote(child)}\r"
        os.write(master, command.encode())
        wait_for("JUART_READY")
        os.write(master, b"\x03")
        wait_for("Shell exited with status", timeout=3)
        os.write(master, b":status\r")
        wait_for("pending=0/4096")
        os.write(master, b":quit\r")
        wait_for("Discarded 0 pending byte(s).")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            finished, status = os.waitpid(pid, os.WNOHANG)
            if finished:
                reaped = True
                assert os.waitstatus_to_exitcode(status) == 0
                break
            collect()
        assert reaped, "CLI did not exit after :quit"
    finally:
        if not reaped:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(master)
