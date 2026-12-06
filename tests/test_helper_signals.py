"""Terminal signals stop at juart for its UART workers, which end by juart's release.

The memory tools and discovery stay in the terminal's process group: a terminal
signal reaches them, and whatever a memory script started, as it reaches juart.

The CLI, each spawn site, the bootstrap and every first-party helper's main()
run as production code from a disposable copy of the package. Only the hardware
side is a stand-in inside that copy: the UART workers get a loopback in place of
the native engine, the memory tool waits in place of evaluating Tcl, and the
vendor executables are scripts. No native library is loaded and no cable is
enumerated or opened.

Both memory tools start a child first, as a custom memory script does with
`exec ... &`: no terminal streams, the default signal actions, and it would run
on by itself.
"""

import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

if sys.platform == "win32":
    # Nothing here can be collected there: no sessions, no SIGHUP, no PTY.
    pytest.skip("POSIX sessions and signals", allow_module_level=True)

from test_pty import _Juart  # noqa: E402

import juart  # noqa: E402

CABLE = "USB-Blaster [USB-0]"
_ENTRY = 'if __name__ == "__main__":'

# First lines of every stand-in: one report file per helper process. The handlers
# make a terminal signal that reaches the helper visible instead of fatal.
_RECORDER = r"""
import os as _os
import signal as _signal

_REPORT = _os.path.join(_os.environ["JUART_TEST_HELPERS"], "{kind}-%d" % _os.getpid())


def _note(text):
    with open(_REPORT, "a") as stream:
        stream.write(text + "\n")


def _forbidden(*args, **kwargs):
    raise AssertionError("hardware code must not run in this test")


def _usual_signal_actions():
    # What the real memory tools and discovery run with; the handlers below are
    # for the UART workers, which no terminal signal may reach.
    _signal.signal(_signal.SIGINT, _signal.SIG_DFL)
    _signal.signal(_signal.SIGHUP, _signal.SIG_DFL)


def _script_child():
    import subprocess

    child = subprocess.Popen(
        [_os.environ["JUART_TEST_PYTHON"], "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    path = _os.path.join(_os.environ["JUART_TEST_HELPERS"], "script-%d" % child.pid)
    with open(path, "w") as stream:
        stream.write("session %d\nrunning\n" % _os.getsid(child.pid))


for _terminal_signal in (_signal.SIGINT, _signal.SIGHUP):
    _signal.signal(_terminal_signal, lambda number, frame: _note("signal %d" % number))
_note("session %d" % _os.getsid(0))
"""

_MACOS_WORKER = r"""
class _Link:
    tx_fifo_size = rx_fifo_size = 64

    def exchange(self, data, read_capacity):
        return len(data), b""


class _Engine:
    closed = False

    def open(self, target, deadline):
        node = {
            "device_nr": 1,
            "instance_nr": 0,
            "address": 1,
            "vir_width": 1,
            "total_vir_width": 2,
            "version": 1,
            "idcode": 0x4006E,
        }
        info = {
            "tx_fifo_size": 64,
            "rx_fifo_size": 64,
            "chain_idcodes": ["02b050dd"],
            "node": node,
        }
        return _Link(), Target("usbblaster:6001:1:2:-", 1, 0), info

    def set_deadline(self, deadline):
        pass

    def close(self):
        if not self.closed:
            _note("engine closed")
        self.closed = True


_real_command = Worker._command


def _noted_command(self, command):
    if command.get("op") != "credit":
        _note("op %s" % command.get("op"))
    return _real_command(self, command)


Worker._command = _noted_command
Worker.__init__.__kwdefaults__["engine_factory"] = _Engine
NativeEngine.__init__ = _forbidden
"""

_MACOS_MEMORY = r"""
def _wait(self, guard, arguments):
    _script_child()
    _note("running")
    while "JUART_TEST_TOOL_ENDS" not in _os.environ:
        time.sleep(0.05)
    return 0


_usual_signal_actions()


Tool.__init__ = lambda self, native, tcl_factory=None, *, hard_exit=False: None
Tool.run = _wait
Native._native_enumerate = Native._native_connect = _forbidden
"""

_QUARTUS_WORKER = r"""
import time as _time


class _Uart:
    def connect(self, target):
        return asdict(target)

    def read(self, length):
        _time.sleep(0.01)
        return ""

    def write(self, data, progress):
        progress(len(data))
        return len(data)

    def close(self):
        _note("uart closed")


_real_serve = serve


def serve(input_stream, output_stream):
    def requests():
        for line in input_stream:
            operation = json.loads(line)["op"]
            if operation != "read":
                _note("op %s" % operation)
            yield line

    _real_serve(requests(), output_stream)


NativeUART.load = classmethod(lambda cls, root: _Uart())
NativeUART.__init__ = _forbidden
"""

# The vendor executables: a discovery listing, and a memory tool that runs until
# it is ended. The gate file holds discovery open while a test signals. Neither
# outlives a failed test for long.
_VENDOR = r"""
import sys
import time

_limit = time.monotonic() + 60
_usual_signal_actions()
if "{kind}" == "discovery":
    while _os.path.exists(_os.environ["JUART_TEST_GATE"]) and time.monotonic() < _limit:
        time.sleep(0.02)
    print("1) {cable}")
    if "--nodes" in sys.argv:
        print("  01234567   FPGA")
        print("   + Node 0C006E00  JTAG UART #0")
else:
    _script_child()
    _note("running")
    while time.monotonic() < _limit and "JUART_TEST_TOOL_ENDS" not in _os.environ:
        time.sleep(0.05)
"""

_MACOS_CLI = """
import fcntl, sys, termios
from pathlib import Path
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.argv.pop(1)
import juart.cli
from juart.backends import macos
from juart.memory import MacOSMemory
# Every POSIX host takes the macOS driver's spawn path to this copy's stand-ins.
juart.cli.resolve_driver = lambda driver, system=None: "macos"
macos.availability = lambda: {"available": True, "detail": "stand-in", "root": None}
MacOSMemory._tool = lambda self: (Path(sys.executable), None)
raise SystemExit(juart.cli.main())
"""

_QUARTUS_CLI = """
import fcntl, platform, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.argv.pop(1)
# The Quartus driver's own platform check; the installation holds only stand-ins.
platform.system = lambda: "Linux"
platform.machine = lambda: "x86_64"
import juart.cli
raise SystemExit(juart.cli.main())
"""


def _stand_in(module, kind, body):
    """Apply a stand-in where the module runs as a helper, not where the CLI imports it."""
    source = module.read_text()
    assert source.count(_ENTRY) == 1
    text = _RECORDER.replace("{kind}", kind) + body
    module.write_text(
        source.replace(
            _ENTRY, f"{_ENTRY}\n    exec(compile({text!r}, 'stand-in', 'exec'))\n\n\n{_ENTRY}"
        )
    )


class Installation:
    """A disposable package copy, a stand-in Quartus root and the helper reports."""

    def __init__(self, tmp_path):
        package = tmp_path / "installed package" / "juart"
        shutil.copytree(
            Path(juart.__file__).resolve().parent,
            package,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        _stand_in(package / "backends" / "_macos_worker.py", "uart", _MACOS_WORKER)
        _stand_in(package / "backends" / "_macos_memory.py", "memory", _MACOS_MEMORY)
        _stand_in(package / "backends" / "_quartus_worker.py", "uart", _QUARTUS_WORKER)
        self.root = tmp_path / "quartus"
        tools = self.root / "linux64"
        tools.mkdir(parents=True)
        for name in ("libjtag_client.so", "libjtag_atlantic.so"):
            (tools / name).write_bytes(b"")
        for name, kind in (("jtagconfig", "discovery"), ("quartus_stp", "native")):
            script = tools / (name + ".py")
            script.write_text(
                _RECORDER.replace("{kind}", kind)
                + _VENDOR.replace("{kind}", kind).replace("{cable}", CABLE)
            )
            (tools / name).write_text('#!/bin/sh\nexec "$JUART_TEST_PYTHON" "$0.py" "$@"\n')
            (tools / name).chmod(0o700)
        self.reports = tmp_path / "helpers"
        self.reports.mkdir()
        self.gate = tmp_path / "discovery-gate"
        self.output = tmp_path / "dump.hex"
        # Beyond the stand-ins: nothing in a child could load libftdi or libusb,
        # and the hardware lease and journal are this test's own.
        libraries = tmp_path / "not-a-library"
        libraries.write_text("not a loadable image\n")
        self.environment = {
            "PYTHONPATH": str(package.parent),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "JUART_LIBFTDI": str(libraries),
            "JUART_LIBUSB": str(libraries),
            "JUART_TEST_HELPERS": str(self.reports),
            "JUART_TEST_GATE": str(self.gate),
            "JUART_TEST_PYTHON": sys.executable,
        }
        self.tmp_path = tmp_path
        self.juart = None

    def start(self, driver, *arguments):
        if driver == "macos":
            self.juart = _Juart(self.tmp_path, *arguments, script=_MACOS_CLI, env=self.environment)
        else:
            self.juart = _Juart(
                self.tmp_path,
                "--quartus-root",
                str(self.root),
                *arguments,
                script=_QUARTUS_CLI,
                env=self.environment,
            )
        return self.juart

    def helpers(self, kind):
        """Report lines by PID for every helper of this kind that has started."""
        found = {}
        for path in sorted(self.reports.glob(kind + "-*"), key=lambda item: item.stat().st_mtime):
            found[int(path.name.rpartition("-")[2])] = path.read_text().splitlines()
        return found

    def helper(self, kind, *, line="session", count=1):
        """The newest helper of this kind once its report holds ``line``."""
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            found = self.helpers(kind)
            if len(found) >= count:
                pid, lines = list(found.items())[-1]
                if any(entry.startswith(line) for entry in lines):
                    return pid
            self.juart.collect()
        pytest.fail(f"No {kind} helper reported {line!r}: {self.juart.visible()[-2000:]}")

    def session(self, kind, pid):
        return int(self.helpers(kind)[pid][0].split()[1])

    def assert_untouched(self, *kinds):
        """No helper received a terminal signal, and each ran in its own session."""
        for kind in kinds:
            for pid, lines in self.helpers(kind).items():
                assert not [entry for entry in lines if entry.startswith("signal")], (kind, lines)
                assert self.session(kind, pid) != self.juart.process.pid, (kind, lines)


def _ended(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        # Linux: exited, and its new parent has not collected the status yet.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return False


def _gone(pid, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _ended(pid):
            return
        time.sleep(0.02)
    pytest.fail(f"Helper process {pid} is still running.")


def _kill(juart):
    juart.process.kill()
    # A session leader's exit waits for its terminal output to be read.
    assert juart.exit_status() == -signal.SIGKILL


@pytest.fixture
def installation(tmp_path):
    result = Installation(tmp_path)
    yield result
    # Whatever a failed test left running ends with the CLI and the gate.
    result.gate.unlink(missing_ok=True)
    if result.juart is not None:
        if result.juart.process.poll() is None:
            _kill(result.juart)
        result.juart.close()
    for pid in result.helpers("script"):
        if not _ended(pid):
            os.kill(pid, signal.SIGKILL)


def _signal_group(installation, signum):
    # The CLI leads its session, so its PID names the terminal's foreground group:
    # what Ctrl+C in a cooked-mode window, `kill -INT -<pgid>` and a shell
    # forwarding a hangup to its job all signal.
    os.killpg(installation.juart.process.pid, signum)


@pytest.mark.parametrize("driver", ["macos", "quartus"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_group_signal_leaves_the_uart_worker_to_the_orderly_release(installation, driver, signum):
    juart = installation.start(driver)
    juart.connected()
    worker = installation.helper("uart", line="op connect")
    _signal_group(installation, signum)
    assert juart.exit_status() == (0 if signum == signal.SIGINT else 128 + signum)
    _gone(worker)
    installation.assert_untouched("uart")
    if driver == "macos":
        # The worker was asked to close, and did so, before juart ended.
        assert installation.helpers("uart")[worker][-2:] == ["op close", "engine closed"]
    else:
        # juart ends a Quartus worker that is serving a read by killing and reaping it.
        assert len(installation.helpers("discovery")) == 2


@pytest.mark.parametrize("driver", ["macos", "quartus"])
def test_terminal_hangup_leaves_the_uart_worker_to_the_orderly_release(installation, driver):
    juart = installation.start(driver)
    juart.connected()
    worker = installation.helper("uart", line="op connect")
    juart.raw_mode()
    juart.hang_up()
    assert juart.exit_status() == 128 + signal.SIGHUP
    _gone(worker)
    installation.assert_untouched("uart")
    if driver == "macos":
        assert installation.helpers("uart")[worker][-2:] == ["op close", "engine closed"]


@pytest.mark.parametrize("driver", ["macos", "quartus"])
def test_killed_juart_takes_the_uart_worker_down(installation, driver):
    juart = installation.start(driver)
    juart.connected()
    worker = installation.helper("uart", line="op connect")
    _kill(juart)
    # Nothing asked it to close: its pipes ended with the process that held them.
    _gone(worker)
    lines = installation.helpers("uart")[worker]
    assert "op close" not in lines
    assert lines[-1] == ("engine closed" if driver == "macos" else "uart closed")
    installation.assert_untouched("uart")


def _lease_is_free(installation, monkeypatch):
    from juart import _memory_owner as ownership

    monkeypatch.setenv("XDG_STATE_HOME", installation.environment["XDG_STATE_HOME"])
    lease = ownership.HardwareLease()
    lease.acquire()
    lease.close()
    return True


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_group_signal_during_discovery_ends_jtagconfig_with_juart(
    installation, monkeypatch, signum
):
    installation.gate.touch()
    juart = installation.start("quartus")
    discovery = installation.helper("discovery")
    # Discovery is a vendor executable with a copy of the hardware lease and no tie
    # to juart's life: it stays in the terminal's group and gets the signal itself.
    assert installation.session("discovery", discovery) == juart.process.pid
    _signal_group(installation, signum)
    juart.exit_status()
    _gone(discovery)
    assert _lease_is_free(installation, monkeypatch)


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGTERM])
def test_cable_listing_ended_by_a_group_signal_leaves_no_discovery_and_no_lease(
    installation, monkeypatch, signum
):
    """`--list-cables` has no orderly shutdown: the signal's default action ends it.

    A stalled jtagconfig must end with it, or its copy of the lease would block
    every later hardware operation.
    """
    installation.gate.touch()
    juart = installation.start("quartus", "--list-cables")
    discovery = installation.helper("discovery")
    _signal_group(installation, signum)
    assert juart.exit_status() == -signum
    _gone(discovery)
    assert _lease_is_free(installation, monkeypatch)


def _memory_command(installation, driver, *arguments):
    """Start a memory command; return juart, the tool's PID and its script's child."""
    juart = installation.start(driver, *arguments)
    juart.connected()
    installation.helper("uart", line="op connect")
    kind = "memory" if driver == "macos" else "native"
    juart.command(f":memget ram {installation.output}", "Memory memget: running")
    tool = installation.helper(kind, line="running")
    child = installation.helper("script", line="running")
    # Both are in the terminal's session, in juart's process group.
    for helper, pid in ((kind, tool), ("script", child)):
        assert installation.session(helper, pid) == juart.process.pid
    return juart, tool, child


_MEMORY_DRIVERS = [
    "macos",
    pytest.param(
        "quartus",
        marks=pytest.mark.skipif(
            sys.platform != "linux", reason="the Quartus memory launcher needs Linux containment"
        ),
    ),
]


def _command_over(juart, offset=0):
    """Wait for the notice that ends a memory command, however the command ended."""
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        text = juart.visible(offset)
        if "no UART bytes were replayed." in text or "Memory command failed" in text:
            return
        juart.collect()
    pytest.fail(f"The memory command did not end: {juart.visible()[-2000:]}")


def _session_goes_on(installation, juart):
    # The UART is restored by a second worker.
    juart.command(":status", "[connected] [direct] [transmit]")
    assert len(installation.helpers("uart")) == 2
    juart.command(":q", "Discarded 0 pending byte(s).")
    assert juart.exit_status() == 0
    installation.assert_untouched("uart")
    assert not installation.output.exists()


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
def test_ctrl_c_key_during_memory_cancels_the_command(installation, driver):
    juart, tool, _ = _memory_command(installation, driver)
    offset = len(juart.captured)
    os.write(juart.master, b"\x03")
    juart.wait("Memory command cancelled; no UART bytes were replayed.", offset=offset)
    _gone(tool)
    _session_goes_on(installation, juart)


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
def test_group_interrupt_during_memory_ends_the_tool_and_what_its_script_started(
    installation, driver
):
    juart, tool, child = _memory_command(installation, driver)
    offset = len(juart.captured)
    # The signal reaches juart, the tool and the script's child at once.
    _signal_group(installation, signal.SIGINT)
    _gone(tool)
    _gone(child)
    _command_over(juart, offset)
    _session_goes_on(installation, juart)


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
def test_hangup_during_memory_ends_the_tool_and_what_its_script_started(installation, driver):
    juart, tool, child = _memory_command(installation, driver)
    _signal_group(installation, signal.SIGHUP)
    assert juart.exit_status() == 128 + signal.SIGHUP
    _gone(tool)
    _gone(child)
    installation.assert_untouched("uart")


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_group_signal_reaches_what_a_script_left_running_after_its_command(
    installation, driver, signum
):
    """The tool has ended by itself; the process its script started is still there."""
    installation.environment["JUART_TEST_TOOL_ENDS"] = "1"
    juart = installation.start(driver)
    juart.connected()
    kind = "memory" if driver == "macos" else "native"
    juart.command(f":memget ram {installation.output}", "Memory memget: running")
    tool = installation.helper(kind, line="running")
    child = installation.helper("script", line="running")
    _gone(tool)
    _command_over(juart)
    juart.command(":status", "[connected] [direct] [transmit]")
    assert not _ended(child)
    _signal_group(installation, signum)
    assert juart.exit_status() == (0 if signum == signal.SIGINT else 128 + signum)
    _gone(child)
    installation.assert_untouched("uart")


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
def test_memory_timeout_ends_the_tool(installation, driver):
    juart, tool, _ = _memory_command(installation, driver, "--memory-timeout", "1.5")
    juart.wait("operation timed out.")
    _gone(tool)
    _session_goes_on(installation, juart)


@pytest.mark.parametrize("driver", _MEMORY_DRIVERS)
def test_killed_juart_takes_the_memory_tool_down(installation, driver):
    juart, tool, _ = _memory_command(installation, driver)
    _kill(juart)
    _gone(tool)
