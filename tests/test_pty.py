"""Real POSIX terminal signals complement prompt_toolkit's synthetic pipe tests."""

import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY signal integration")

# The real CLI with a connectable, hardware-free transport. The process becomes a
# session leader that owns the PTY, so control characters raise real signals.
_PEER_SCRIPT = """
import asyncio, fcntl, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
from juart.backends import macos, quartus
from juart.cli import main
report = sys.argv.pop(1)
cooked = termios.ECHO | termios.ICANON | termios.ISIG
assert termios.tcgetattr(0)[3] & cooked == cooked
class Peer:
    connect_timeout = operation_timeout = 3.0
    def __init__(self, *args, **kwargs): self.connected = False
    async def connect(self, target): self.connected = True
    async def close(self): self.connected = False
    async def read(self, size, timeout):
        await asyncio.sleep(min(timeout, 0.05))
        return b''
    async def write(self, data, timeout): return len(data)
    def info(self): return {'driver': 'pty-peer', 'connected': self.connected}
macos.MacOSTransport = quartus.QuartusTransport = Peer
try:
    status = main()
finally:
    # The session leader's exit revokes the terminal, so only this process can
    # still observe the modes it leaves behind.
    try:
        restored = termios.tcgetattr(0)[3] & cooked == cooked
    except termios.error:
        restored = None
    with open(report, 'w') as stream:
        stream.write(repr(restored))
raise SystemExit(status)
"""


class _Juart:
    """Drive the CLI through a PTY; every wait polls against a deadline."""

    def __init__(self, tmp_path, *arguments, script=_PEER_SCRIPT, env=None):
        import fcntl
        import pty
        import struct
        import termios

        self.modes = tmp_path / "terminal-modes"
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        self.process = subprocess.Popen(
            [sys.executable, "-c", script, str(self.modes), *arguments],
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
            # The CLI reads the memory state at its first connect and when it quits.
            env={
                **os.environ,
                "XDG_STATE_HOME": str(tmp_path / "state"),
                **(env or {}),
                "TERM": "xterm-256color",
            },
        )
        self.captured = bytearray()
        self.answered = 0

    def collect(self):
        if self.master is None or not select.select([self.master], [], [], 0.02)[0]:
            return
        try:
            self.captured.extend(os.read(self.master, 65536))
        except OSError:
            return
        # prompt_toolkit waits for cursor position reports before printing.
        requests = self.captured.count(b"\x1b[6n")
        while self.answered < requests:
            os.write(self.master, b"\x1b[1;1R")
            self.answered += 1

    def visible(self, offset=0):
        return re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", bytes(self.captured[offset:])).decode(
            errors="replace"
        )

    def wait(self, text, *, offset=0, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if text in self.visible(offset):
                return
            self.collect()
        pytest.fail(f"Missing {text!r} in terminal output: {self.visible()[-4000:]}")

    def command(self, text, witness, *, timeout=8):
        offset = len(self.captured)
        os.write(self.master, text.encode() + b"\r")
        self.wait(witness, offset=offset, timeout=timeout)

    def connected(self):
        # The status bar is redrawn by difference; only a notice is contiguous text.
        self.wait("TX>")
        self.command(":status", "[connected] [direct] [transmit]")

    def raw_mode(self):
        import termios

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not termios.tcgetattr(self.slave)[3] & (termios.ICANON | termios.ECHO):
                return
            self.collect()
        pytest.fail("The terminal did not return to raw mode.")

    def hang_up(self):
        for descriptor in (self.slave, self.master):
            os.close(descriptor)
        self.master = self.slave = None

    def exit_status(self, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.process.poll()
            if status is not None:
                return status
            self.collect()
        pytest.fail(f"CLI did not exit: {self.visible()[-4000:]}")

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        for descriptor in (self.master, self.slave):
            if descriptor is not None:
                os.close(descriptor)
        self.master = self.slave = None


def _state_codes(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row["code"] for row in rows if row["event"] == "state"]


def test_shell_ctrl_c_returns_to_cli_in_real_terminal(tmp_path):
    import fcntl
    import pty
    import struct
    import termios

    shell = shutil.which("sh")
    assert shell
    pid, master = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm-256color"
        os.environ["XDG_STATE_HOME"] = str(tmp_path / "state")
        # Exercise the real CLI/terminal/shell without probing an attached cable.
        script = """
from juart.backends import quartus, macos
from juart.backends.base import TransportError
from juart.cli import main
class UnavailableTransport:
    connect_timeout = operation_timeout = 3.0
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


def test_log_keeps_recording_across_shell_ctrl_c(tmp_path):
    shell = shutil.which("sh")
    assert shell
    log = tmp_path / "session.jsonl"
    juart = _Juart(tmp_path, "--shell", shell)
    try:
        juart.connected()
        juart.command(f':log start "{log}"\r:status', "log=on")
        juart.command(":d\r:status", "[disconnected] [direct] [transmit]")
        child = "import time; print('JUART_' + 'READY', flush=True); time.sleep(30)"
        juart.command(
            f":! exec {shlex.quote(sys.executable)} -c {shlex.quote(child)}", "JUART_READY"
        )
        # Cooked mode during the shell: the terminal signals the whole foreground group.
        offset = len(juart.captured)
        os.write(juart.master, b"\x03")
        juart.wait("Shell exited with status", offset=offset)
        juart.command(":status", "log=on")
        juart.command(":c\r:status", "[connected] [direct] [transmit]")
        juart.command(":q", "Discarded 0 pending byte(s).")
        assert juart.exit_status() == 0
        assert "log worker exited" not in juart.visible()
        assert _state_codes(log) == [
            "log_started",
            "disconnect_started",
            "released",
            "connect_started",
            "connected",
            "disconnect_started",
            "released",
        ]
    finally:
        juart.close()


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_termination_signal_restores_terminal_and_finishes_log(tmp_path, name):
    # Looked up here: Windows has no SIGHUP, and this module is still collected there.
    signum = getattr(signal, name)
    log = tmp_path / "session.jsonl"
    juart = _Juart(tmp_path)
    try:
        juart.connected()
        juart.command(f':log start "{log}"\r:status', "log=on")
        juart.raw_mode()
        juart.process.send_signal(signum)
        status = juart.exit_status()
        assert juart.modes.exists(), "ended without restoring the terminal"
        assert juart.modes.read_text() == "True", "terminal left in raw mode"
        assert status == 128 + signum
        assert _state_codes(log) == ["log_started", "disconnect_started", "released"]
    finally:
        juart.close()


def test_closed_terminal_releases_uart_and_finishes_log(tmp_path):
    log = tmp_path / "session.jsonl"
    juart = _Juart(tmp_path)
    try:
        juart.connected()
        juart.command(f':log start "{log}"\r:status', "log=on")
        juart.raw_mode()
        # The kernel hangs up the session: SIGHUP, and every terminal write fails.
        juart.hang_up()
        assert juart.exit_status() == 128 + signal.SIGHUP
        assert _state_codes(log) == ["log_started", "disconnect_started", "released"]
    finally:
        juart.close()
