"""Real CLI terminal with an explicitly injected hardware-free byte peer."""

import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX terminal oracle")

_SCRIPT = r"""
import asyncio, json, os, sys, termios
from pathlib import Path
from juart.backends import macos, quartus
from juart.cli import main
root = Path(sys.argv.pop(1))
class Peer:
    connect_timeout = operation_timeout = 3.0
    def __init__(self, *args, **kwargs):
        self.rx = asyncio.Queue()
        self.connected = False
    async def connect(self, target):
        self.connected = True
        (root / 'connected').write_text('yes')
    async def close(self): self.connected = False
    async def read(self, size, timeout):
        try: return await asyncio.wait_for(self.rx.get(), timeout)
        except TimeoutError: return b''
    async def write(self, data, timeout):
        with (root / 'tx.bin').open('ab') as stream: stream.write(data)
        await self.rx.put(data)
        return len(data)
    def info(self): return {'driver':'pty-peer','connected':self.connected}
macos.MacOSTransport = quartus.QuartusTransport = Peer
before = termios.tcgetattr(0)
try:
    status = main()
finally:
    after = termios.tcgetattr(0)
    # Darwin may set PENDIN when the tty re-enters cooked mode. It is
    # kernel pending-input status, not an application-owned terminal mode.
    before[3] &= ~getattr(termios, 'PENDIN', 0)
    after[3] &= ~getattr(termios, 'PENDIN', 0)
    (root / 'termios.json').write_text(json.dumps({'equal':before == after, 'differences':[(i,repr(a),repr(b)) for i,(a,b) in enumerate(zip(before,after)) if a != b]}))
raise SystemExit(status)
"""


def test_real_pty_exact_bytes_logs_reconnect_shell_and_termios(tmp_path):
    import fcntl
    import pty
    import struct
    import termios

    shell = shutil.which("sh")
    assert shell
    log = tmp_path / "session.jsonl"
    tx = tmp_path / "tx.bin"
    tx.write_bytes(b"")
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", _SCRIPT, str(tmp_path), "--shell", shell],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        start_new_session=True,
        env={
            **os.environ,
            "TERM": "xterm-256color",
            "JUART_RUN_HARDWARE": "0",
            # The CLI reads the memory state at its first connect and when it quits.
            "XDG_STATE_HOME": str(tmp_path / "state"),
        },
    )
    os.close(slave)
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    os.set_blocking(master, False)
    captured = bytearray()
    answered = 0
    reaped = False
    expected = bytearray()

    def collect():
        nonlocal answered
        if select.select([master], [], [], 0.02)[0]:
            try:
                data = os.read(master, 65536)
            except OSError:
                return
            captured.extend(data)
        count = captured.count(b"\x1b[6n")
        while answered < count:
            try:
                os.write(master, b"\x1b[1;1R")
            except BlockingIOError:
                break
            answered += 1

    def wait(predicate, label, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            collect()
        pytest.fail(f"Missing {label}: {bytes(captured[-4000:])!r}")

    def write_input(data):
        deadline = time.monotonic() + 5
        while data:
            try:
                count = os.write(master, data)
                data = data[count:]
            except BlockingIOError:
                pass
            collect()
            assert time.monotonic() < deadline, "PTY input stopped progressing"

    def visible(offset=0):
        return re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", bytes(captured[offset:]))

    def ready():
        return not termios.tcgetattr(master)[3] & termios.ICANON and captured.rfind(
            b"\x1b[?2004h"
        ) > captured.rfind(b"\x1b[?2004l")

    def command(text, witness):
        wait(ready, "raw prompt before command")
        offset = len(captured)
        write_input(text.encode() + b"\r")
        wait(lambda: witness in visible(offset), text)
        if text != ":quit":
            wait(ready, "raw prompt after command")

    def send(data):
        wait(ready, "raw prompt before data")
        expected.extend(data)
        write_input(data)
        wait(lambda: tx.read_bytes() == bytes(expected), "exact direct peer bytes")

    try:
        wait(lambda: (tmp_path / "connected").exists(), "connected peer")
        command(f':log start "{log}"\r:status', b"log=on")
        send(b"direct\r")
        # Ctrl+D is deliberately tested only against this injected peer.
        send(b"\x04")
        command(":buffer\r:status", b"[buffer]")
        for size in (0, 3, 63, 64, 65, 256, 4096):
            payload = b"B" * size
            # Bracketed paste avoids terminal driver input buffering limits.
            wait(ready, "raw prompt before paste")
            write_input(b"\x1b[200~" + payload + b"\x1b[201~")
            if size:
                command(":status", f"pending={size}/4096".encode())
            expected.extend(payload)
            write_input(b"\r")
            wait(lambda: tx.read_bytes() == bytes(expected), f"buffer {size} exact bytes")
            command(":status", b"pending=0/4096")
        expected.extend(bytes.fromhex("00 03 3f 40 41 ff"))
        command(":hex 00 03 3f 40 41 ff", b"[RX]")
        wait(lambda: tx.read_bytes() == bytes(expected), "HEX exact bytes")
        command(":disconnect\r:status", b"[disconnected]")
        command(":! printf JUART_SHELL_OK", b"JUART_SHELL_OK")
        command(":! exit 7", b"Shell exited with status 7")
        command(":connect\r:status", b"[connected]")
        command(":status", b"pending=0/4096")
        assert tx.read_bytes() == bytes(expected), "reconnect replayed bytes"
        command(":log stop", b"Log stopped:")
        command(":quit", b"Discarded 0 pending byte(s).")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = process.poll()
            if status is not None:
                reaped = True
                assert status == 0
                break
            collect()
        assert reaped
        restored = json.loads((tmp_path / "termios.json").read_text())
        assert restored["equal"], restored
        records = [json.loads(line) for line in log.read_text().splitlines()]
        logged_tx = b"".join(bytes.fromhex(row["data"]) for row in records if row["event"] == "tx")
        logged_rx = b"".join(bytes.fromhex(row["data"]) for row in records if row["event"] == "rx")
        assert logged_tx == bytes(expected)
        assert logged_rx == bytes(expected)
    finally:
        capture = os.environ.get("JUART_TEST_PTY_CAPTURE")
        if capture:
            Path(capture).write_bytes(captured)
        if not reaped:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait(timeout=3)
        os.close(master)
