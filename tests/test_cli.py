import asyncio
import builtins
import subprocess
import sys
from pathlib import Path

import pytest

from juart import __version__, cli
from juart.cli import main, parser, run


@pytest.fixture(autouse=True)
def private_state(monkeypatch, tmp_path):
    # --list-cables and a session's first connect read the memory state.
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    return state / "juart" / "memory.json"


def test_help_and_version_do_not_import_vendor_libraries(capsys):
    with pytest.raises(SystemExit) as help_result:
        main(["--help"])
    assert help_result.value.code == 0
    assert "--list-cables" in capsys.readouterr().out
    with pytest.raises(SystemExit) as version_result:
        main(["--version"])
    assert version_result.value.code == 0
    assert capsys.readouterr().out == f"juart {__version__}\n"


def test_help_describes_every_option_with_examples_in_ascii(monkeypatch, capsys):
    # Python 3.14 argparse can colour option names; compare the plain text.
    monkeypatch.setenv("NO_COLOR", "1")
    for variable in ("FORCE_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(variable, raising=False)
    with pytest.raises(SystemExit):
        main(["--help"])
    text = capsys.readouterr().out
    assert text.isascii()
    described = " ".join(text.split())
    for fragment in (
        "auto selects macos on macOS and quartus on Windows/Linux",
        "--list-drivers print each driver and whether it is available, then exit",
        "--list-cables print the detected JTAG cables, then exit",
        "device position in the JTAG chain, starting at 1",
        "JTAG UART instance ID, 0-255",
    ):
        assert fragment in described
    examples = text[text.index("examples:") :].splitlines()[1:]
    assert [line.split()[:2] for line in examples if line.strip()] == [
        ["juart", "--list-cables"],
        ["juart", "--cable"],
        ["juart", "--copy-examples"],
    ]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--device", "1"], (1, None)),
        (["--device", "12", "--instance", "0"], (12, 0)),
        (["--instance", "255"], (None, 255)),
    ],
)
def test_target_indexes_within_the_driver_ranges_are_accepted(args, expected):
    parsed = parser().parse_args(args)
    assert (parsed.device, parsed.instance) == expected


@pytest.mark.parametrize(
    "args",
    [
        ["--driver", "unimplemented"],
        ["--device", "-1"],
        ["--device", "0"],
        ["--device", "1.5"],
        ["--instance", "-1"],
        ["--instance", "256"],
        ["--instance", "999"],
        ["--instance", "NaN"],
        ["--list-cables", "--list-drivers"],
        ["--copy-examples", "examples", "--list-cables"],
        ["--copy-examples", "examples", "--list-drivers"],
    ],
)
def test_invalid_configuration_is_rejected(args):
    with pytest.raises(SystemExit) as result:
        parser().parse_args(args)
    assert result.value.code == 2


@pytest.mark.parametrize("term", ["dumb", "xterm-256color"])
def test_copy_examples_needs_neither_backend_imports_nor_tty(monkeypatch, tmp_path, capsys, term):
    monkeypatch.setenv("TERM", term)
    for variable in ("NO_COLOR", "FORCE_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(variable, raising=False)
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        assert not name.startswith("juart.backends"), "example export must not import a backend"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked_import)
    # Python 3.14 argparse probes stdout for optional color; export must work
    # without a TTY, not prohibit the standard library from checking for one.
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    destination = tmp_path / "exported examples"
    assert main(["--copy-examples", str(destination)]) == 0
    assert capsys.readouterr().out == f"Copied examples to {destination}\n"
    source = Path(cli.__file__).resolve().parent / "examples"
    for relative in ("scripts/memset.tcl", "scripts/memget.tcl", "fpga/build.tcl"):
        assert (destination / relative).read_bytes() == (source / relative).read_bytes()


def test_copy_examples_refuses_existing_destination(tmp_path, capsys):
    destination = tmp_path / "existing"
    destination.mkdir()
    sentinel = destination / "keep.txt"
    sentinel.write_text("unchanged")
    assert main(["--copy-examples", str(destination)]) == 1
    assert sentinel.read_text() == "unchanged"
    assert set(destination.iterdir()) == {sentinel}
    assert "juart:" in capsys.readouterr().err


@pytest.mark.parametrize("nested", [False, True])
def test_copy_examples_rejects_source_and_its_subdirectories(tmp_path, capsys, nested):
    source = Path(cli.__file__).resolve().parent / "examples"
    destination = source / tmp_path.name if nested else source
    assert main(["--copy-examples", str(destination)]) == 1
    assert "outside the bundled examples directory" in capsys.readouterr().err
    if nested:
        assert not destination.exists()


@pytest.mark.parametrize("arguments", [[], ["--hdl-dir", "custom scripts"]])
async def test_interactive_cli_preserves_bundled_default_and_custom_script_directory(
    monkeypatch, arguments
):
    from juart import memory, terminal
    from juart.backends import quartus

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus, "QuartusTransport", lambda root, **options: object())
    observed = []

    async def capture_session(session, *, shell):
        observed.append(session.memory)
        assert shell is None
        return 0

    monkeypatch.setattr(terminal, "run_terminal", capture_session)
    args = parser().parse_args(arguments)
    assert await run(args) == 0
    assert len(observed) == 1
    expected = (
        Path("custom scripts")
        if arguments
        else Path(memory.__file__).resolve().parent / "examples" / "scripts"
    )
    assert Path(observed[0].hdl_dir) == expected
    if not arguments:
        assert args.hdl_dir is None
        assert observed[0].hdl_dir == memory.QuartusMemory().hdl_dir


async def test_driver_listing_reports_unavailable_without_connect(monkeypatch, capsys):
    from juart.backends import quartus

    monkeypatch.setattr(
        quartus,
        "availability",
        lambda root: {
            "available": False,
            "detail": "missing test installation",
            "root": root,
        },
    )
    assert await run(parser().parse_args(["--list-drivers"])) == 0
    assert "unavailable" in capsys.readouterr().out


async def test_cable_discovery_preserves_identifiers(monkeypatch, capsys):
    from juart.backends import quartus

    async def discover(root, **options):
        assert root == "installation with spaces"
        return ["USB-Blaster [USB-0]", "Other [USB-1]"]

    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus, "list_cables", discover)
    args = parser().parse_args(["--list-cables", "--quartus-root", "installation with spaces"])
    assert await run(args) == 0
    assert capsys.readouterr().out.splitlines() == ["USB-Blaster [USB-0]", "Other [USB-1]"]


async def test_discovery_error_is_visible(monkeypatch, capsys):
    from juart.backends import quartus
    from juart.backends.base import TransportError

    async def fail(root, **options):
        raise TransportError("JTAG server unavailable", code="server_unavailable")

    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus, "list_cables", fail)
    assert await run(parser().parse_args(["--list-cables"])) == 1
    assert "JTAG server unavailable" in capsys.readouterr().err


@pytest.mark.parametrize(
    "system,expected", [("Darwin", "macos"), ("Linux", "quartus"), ("Windows", "quartus")]
)
def test_driver_routing_is_platform_explicit(system, expected):
    assert cli.resolve_driver("auto", system) == expected
    assert cli.resolve_driver(expected, system) == expected
    incompatible = "quartus" if expected == "macos" else "macos"
    with pytest.raises(ValueError, match="unsupported"):
        cli.resolve_driver(incompatible, system)


async def test_macos_rejects_quartus_root_before_discovery(monkeypatch):
    from juart.backends import macos

    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")

    async def forbidden(**options):
        pytest.fail("invalid configuration reached discovery")

    monkeypatch.setattr(macos, "list_cables", forbidden)
    with pytest.raises(ValueError, match="unsupported"):
        await run(parser().parse_args(["--list-cables", "--quartus-root", "not used"]))


@pytest.mark.parametrize("arguments", [[], ["--hdl-dir", "custom scripts"]])
async def test_macos_session_uses_native_memory_with_script_directory(monkeypatch, arguments):
    from juart import memory, terminal
    from juart.backends import macos

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(macos, "MacOSTransport", lambda **options: object())
    observed = []

    async def capture_session(session, *, shell):
        observed.append(session.memory)
        return 0

    monkeypatch.setattr(terminal, "run_terminal", capture_session)
    assert await run(parser().parse_args(arguments)) == 0
    (runner,) = observed
    assert isinstance(runner, memory.MacOSMemory)
    expected = Path("custom scripts") if arguments else memory.QuartusMemory().hdl_dir
    assert Path(runner.hdl_dir) == Path(expected)


async def test_macos_discovery_and_connect_share_routing(monkeypatch, capsys):
    from juart import terminal
    from juart.backends import macos

    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setenv("QUARTUS_ROOTDIR", "ignored ambient root")
    cable = "usbblaster:6001:1:2:616263"
    calls = []

    async def discover(**options):
        calls.append("discover")
        return [cable]

    transport = object()
    monkeypatch.setattr(macos, "list_cables", discover)
    monkeypatch.setattr(macos, "MacOSTransport", lambda **options: transport)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    async def capture(session, *, shell):
        assert session.transport is transport
        assert session.concurrent_io is True
        assert session.target.cable == cable
        calls.append("connect")
        return 0

    monkeypatch.setattr(terminal, "run_terminal", capture)
    assert await run(parser().parse_args(["--list-cables"])) == 0
    assert capsys.readouterr().out.splitlines() == [cable]
    assert await run(parser().parse_args(["--cable", cable])) == 0
    assert calls == ["discover", "connect"]


def test_module_entry_point_rejects_noninteractive_input():
    result = subprocess.run(
        [sys.executable, "-m", "juart"],
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "interactive terminal" in result.stderr


async def test_session_logger_diagnostics_reach_the_session_or_stderr(capsys):
    from juart.backends.base import Target

    session = cli.create_session(object(), Target(), None, concurrent_io=True)
    assert session.concurrent_io and session.memory is None
    report = session.logger._on_error
    report("log write failed")
    assert capsys.readouterr().err == "juart: log write failed\n"
    messages = []
    session.notify = messages.append
    report("log write failed")
    assert messages == ["log write failed"]
    assert capsys.readouterr().err == ""


@pytest.fixture
def plain_argparse(monkeypatch):
    # Python 3.14 argparse can colour its help and error text; compare the plain text.
    monkeypatch.setenv("NO_COLOR", "1")
    for variable in ("FORCE_COLOR", "PYTHON_COLORS"):
        monkeypatch.delenv(variable, raising=False)


def _help_text(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    return " ".join(capsys.readouterr().out.split())


def test_help_states_what_each_timeout_bounds_its_range_and_default(plain_argparse, capsys):
    from juart.backends import macos

    described = _help_text(capsys)
    for fragment in (
        "--connect-timeout SECONDS time limit for a connect (cable discovery, driver start "
        "and open together) and for --list-cables, 0.1-60 (default: 3; at most 3 with the "
        "macos driver)",
        "--write-timeout SECONDS time a send may make no progress before it fails and the "
        "UART disconnects, 0.1-60 (default: 2; at most 3 with the macos driver)",
        "--memory-timeout SECONDS time limit for one :memset or :memget run, 0.1-3600 "
        "(default: 120)",
    ):
        assert fragment in described
    # The help names the macos bound as a literal; the driver module owns the value.
    assert macos.REQUEST_TIMEOUT_LIMIT == 3


def test_timeout_defaults_are_the_constructor_defaults():
    import inspect

    from juart.backends import macos, quartus
    from juart.memory import MacOSMemory, QuartusMemory
    from juart.session import Session

    def default(function, name):
        return inspect.signature(function).parameters[name].default

    args = parser().parse_args([])
    assert (args.connect_timeout, args.write_timeout, args.memory_timeout) == (3.0, 2.0, 120.0)
    for transport in (quartus.QuartusTransport, macos.MacOSTransport):
        assert default(transport, "operation_timeout") == args.connect_timeout
        assert default(transport, "connect_timeout") is None
    assert default(Session, "write_timeout") == args.write_timeout
    assert default(cli.create_session, "write_timeout") == args.write_timeout
    for tool in (QuartusMemory, MacOSMemory):
        assert default(tool, "timeout") == args.memory_timeout
    assert cli.MAX_MEMORY_TIMEOUT == MacOSMemory.MAX_TIMEOUT


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["--connect-timeout", "0.1"], (0.1, 2.0, 120.0)),
        (["--connect-timeout", "60", "--write-timeout", "60"], (60.0, 60.0, 120.0)),
        (["--write-timeout", "0.1", "--memory-timeout", "0.1"], (3.0, 0.1, 0.1)),
        (["--memory-timeout", "3600"], (3.0, 2.0, 3600.0)),
        (["--connect-timeout", "1e1", "--memory-timeout", " 45 "], (10.0, 2.0, 45.0)),
    ],
)
def test_timeouts_within_the_documented_ranges_are_accepted(arguments, expected):
    args = parser().parse_args(arguments)
    assert (args.connect_timeout, args.write_timeout, args.memory_timeout) == expected


@pytest.mark.parametrize("option", ["--connect-timeout", "--write-timeout", "--memory-timeout"])
@pytest.mark.parametrize(
    "value", ["0", "-1", "0.09", "nan", "inf", "-inf", "1e400", "abc", "", "3s", "3601"]
)
def test_timeout_that_is_not_a_number_in_range_is_a_usage_error(
    plain_argparse, capsys, option, value
):
    with pytest.raises(SystemExit) as result:
        main([f"{option}={value}"])
    assert result.value.code == 2
    maximum = "3600" if option == "--memory-timeout" else "60"
    expected = (
        f"timeout must be from 0.1 to {maximum} seconds"
        if value not in {"abc", "", "3s"}
        else "timeout must be a number of seconds"
    )
    assert f"juart: error: argument {option}: {expected}" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--connect-timeout", "--write-timeout"])
def test_io_timeout_above_sixty_seconds_is_a_usage_error(plain_argparse, capsys, option):
    with pytest.raises(SystemExit) as result:
        main([option, "60.5"])
    assert result.value.code == 2
    assert "timeout must be from 0.1 to 60 seconds" in capsys.readouterr().err


async def _started_session(monkeypatch, system, arguments):
    """The session that run() hands to the terminal, built from the real classes."""
    from juart import terminal

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(cli.platform, "system", lambda: system)
    observed = []

    async def capture_session(session, *, shell):
        observed.append(session)
        return 0

    monkeypatch.setattr(terminal, "run_terminal", capture_session)
    assert await run(parser().parse_args(arguments)) == 0
    (session,) = observed
    return session


@pytest.mark.parametrize("system", ["Linux", "Windows", "Darwin"])
async def test_no_timeout_option_keeps_every_duration(monkeypatch, system):
    session = await _started_session(monkeypatch, system, [])
    transport = session.transport
    assert (transport.connect_timeout, transport.operation_timeout) == (3.0, 3.0)
    assert (session.write_timeout, session.memory.timeout) == (2.0, 120.0)
    # 3 s for the driver's own connect or close deadline plus the 1 s margin.
    assert session._lifecycle_timeout(transport.connect_timeout) == 4.0
    assert session._lifecycle_timeout(transport.operation_timeout) == 4.0


@pytest.mark.parametrize(
    ("system", "connect", "write"),
    [("Linux", 45.0, 30.0), ("Windows", 0.5, 0.25), ("Darwin", 1.5, 2.5)],
)
async def test_timeout_options_reach_the_transport_session_and_memory_tool(
    monkeypatch, system, connect, write
):
    from juart import memory
    from juart.backends import macos, quartus

    session = await _started_session(
        monkeypatch,
        system,
        [
            "--connect-timeout",
            str(connect),
            "--write-timeout",
            str(write),
            "--memory-timeout",
            "45",
        ],
    )
    expected = macos.MacOSTransport if system == "Darwin" else quartus.QuartusTransport
    assert type(session.transport) is expected
    assert session.transport.connect_timeout == connect
    # Only a connect follows --connect-timeout; a close and a read keep their bound.
    assert session.transport.operation_timeout == 3.0
    assert session.write_timeout == write
    tool = memory.MacOSMemory if system == "Darwin" else memory.QuartusMemory
    assert type(session.memory) is tool and session.memory.timeout == 45.0
    assert session._lifecycle_timeout(session.transport.connect_timeout) == (
        max(connect, write) + 1.0
    )
    # A close waits as long as before: the driver's 3 s, or a longer write timeout.
    assert session._lifecycle_timeout(session.transport.operation_timeout) == (
        max(3.0, write) + 1.0
    )


async def test_memory_timeout_option_reaches_the_macos_tool_child(monkeypatch):
    from juart import memory
    from juart.backends.base import Target

    session = await _started_session(monkeypatch, "Darwin", ["--memory-timeout", "45"])
    request = memory.MemoryRequest(
        "memget", "ram", Path("x.mif"), Path("x.mif"), Path("memget.tcl"), Path("python"), None
    )
    argv, _ = session.memory._command(request, Path("x.mif"), Target())
    # The child enforces its first argument itself, with a watchdog two seconds later.
    assert argv[:2] == ["juart.backends._macos_memory", "45.0"]


@pytest.mark.parametrize(
    ("system", "arguments", "expected"),
    [
        ("Linux", [], {"timeout": 3.0}),
        ("Linux", ["--connect-timeout", "45"], {"timeout": 45.0}),
        ("Darwin", [], {"timeout": 3.0}),
        ("Darwin", ["--connect-timeout", "1.5"], {"timeout": 1.5}),
        ("Darwin", ["--connect-timeout", "3", "--write-timeout", "3"], {"timeout": 3.0}),
    ],
)
async def test_cable_listing_uses_the_connect_timeout(
    monkeypatch, capsys, system, arguments, expected
):
    from juart.backends import macos, quartus

    monkeypatch.setattr(cli.platform, "system", lambda: system)
    seen = []

    async def discover(*roots, **options):
        seen.append(options)
        return ["cable"]

    monkeypatch.setattr(macos if system == "Darwin" else quartus, "list_cables", discover)
    assert await run(parser().parse_args(["--list-cables", *arguments])) == 0
    assert seen == [expected]
    assert capsys.readouterr().out == "cable\n"


@pytest.mark.parametrize(
    ("arguments", "option"),
    [
        (["--connect-timeout", "3.5"], "--connect-timeout"),
        (["--write-timeout", "4"], "--write-timeout"),
        (["--list-cables", "--connect-timeout", "60"], "--connect-timeout"),
        (["--driver", "macos", "--list-cables", "--write-timeout", "3.001"], "--write-timeout"),
    ],
)
def test_macos_driver_refuses_a_timeout_above_its_worker_bound(
    plain_argparse, monkeypatch, capsys, arguments, option
):
    from juart.backends import macos

    def forbidden(*args, **kwargs):
        pytest.fail("a refused configuration reached the driver")

    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(macos, "list_cables", forbidden)
    monkeypatch.setattr(macos, "MacOSTransport", forbidden)
    with pytest.raises(SystemExit) as result:
        main(arguments)
    assert result.value.code == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("usage: juart ")
    assert captured.err.endswith(
        f"juart: error: argument {option}: the macos driver accepts at most 3 seconds\n"
    )
    assert captured.out == ""


async def test_quartus_driver_accepts_timeouts_above_the_macos_bound(monkeypatch):
    session = await _started_session(
        monkeypatch, "Linux", ["--connect-timeout", "60", "--write-timeout", "60"]
    )
    assert (session.transport.connect_timeout, session.write_timeout) == (60.0, 60.0)


async def test_driver_listing_ignores_a_timeout_the_macos_driver_would_refuse(monkeypatch, capsys):
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    args = parser().parse_args(["--list-drivers", "--connect-timeout", "60"])
    assert await run(args) == 0
    assert capsys.readouterr().out.count("\n") == 2


_RECOVERED = "Recovered an interrupted memory operation; its hardware result is unknown."
_BUSY = (
    "Hardware is in use or its lease cannot be acquired. Hardware ownership is busy or "
    "uncertain; disconnect the owning juart session and stop any prior operation before "
    "retrying :disconnect."
)


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
@pytest.mark.parametrize("notice", [None, _RECOVERED])
async def test_cable_listing_recovers_first_and_reports_it_on_stderr(
    monkeypatch, capsys, system, notice
):
    from juart import _memory_owner as ownership
    from juart.backends import macos, quartus

    monkeypatch.setattr(cli.platform, "system", lambda: system)
    events = []

    def recover():
        events.append("recover")
        return notice

    async def discover(*roots, **options):
        events.append("discover")
        return ["cable"]

    monkeypatch.setattr(ownership, "recover_at_startup", recover)
    monkeypatch.setattr(macos if system == "Darwin" else quartus, "list_cables", discover)
    assert await run(parser().parse_args(["--list-cables"])) == 0
    assert events == ["recover", "discover"]
    captured = capsys.readouterr()
    assert captured.out == "cable\n"
    assert captured.err == ("" if notice is None else f"juart: {notice}\n")


@pytest.mark.parametrize(
    "arguments",
    [
        ["--list-drivers"],
        ["--copy-examples", "{tmp}/examples"],
        ["--list-cables", "--quartus-root", "not used"],
        ["--list-cables", "--connect-timeout", "10"],
        ["--connect-timeout", "10"],
        [],
    ],
)
async def test_startup_recovery_is_left_to_cable_listing_and_the_first_connect(
    monkeypatch, tmp_path, arguments
):
    from juart import _memory_owner as ownership
    from juart import terminal

    def forbidden():
        pytest.fail("recovery ran outside a cable listing or a session's connect")

    async def no_terminal(session, *, shell):
        return 0

    monkeypatch.setattr(ownership, "recover_at_startup", forbidden)
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(terminal, "run_terminal", no_terminal)
    args = parser().parse_args([item.replace("{tmp}", str(tmp_path)) for item in arguments])
    try:
        # Building a session does not recover; its first connect does.
        assert await run(args) == 0
    except ValueError as refused:
        assert "macos driver" in str(refused)


class _LeasingTransport:
    """A driver's first step on connect or discovery: take the hardware lease."""

    connect_timeout = operation_timeout = 3.0

    def __init__(self, *args, **options):
        self.lease = None

    async def connect(self, target):
        from juart import _memory_owner as ownership

        lease = ownership.HardwareLease()
        lease.acquire()
        self.lease = lease

    async def read(self, max_bytes, timeout):
        await asyncio.sleep(timeout)
        return b""

    async def close(self):
        if self.lease is not None:
            self.lease.close()
            self.lease = None

    def info(self):
        return {"driver": "test"}


@pytest.fixture
def killed_memory_operation(monkeypatch, private_state):
    """A memory operation record in the private state; yields a way to end its owner."""
    if sys.platform == "win32":
        pytest.skip("uses the POSIX lease")
    from juart import _memory_owner as ownership
    from juart.backends import macos

    # The macOS flavour needs only the lease to prove that the owner is gone.
    monkeypatch.setattr(ownership.sys, "platform", "darwin")
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(macos, "MacOSTransport", _LeasingTransport)
    owner = ownership.LeasedToolOwner()
    owner.acquire()
    assert private_state.is_file()
    yield owner
    if owner._lease._lease.fd is not None:
        owner.finish()


@pytest.mark.parametrize("owner_alive", [False, True])
async def test_cable_listing_after_a_killed_memory_operation(
    monkeypatch, capsys, private_state, killed_memory_operation, owner_alive
):
    from juart.backends import macos

    async def discover(**options):
        transport = _LeasingTransport()
        await transport.connect(None)
        await transport.close()
        return ["cable"]

    monkeypatch.setattr(macos, "list_cables", discover)
    if not owner_alive:
        killed_memory_operation._lease._lease.close()
    status = await run(parser().parse_args(["--list-cables"]))
    captured = capsys.readouterr()
    if owner_alive:
        # Left alone and reported by the listing itself, as before.
        assert (status, captured.out, captured.err) == (1, "", f"juart: {_BUSY}\n")
        assert private_state.is_file()
    else:
        assert (status, captured.out) == (0, "cable\n")
        assert captured.err == f"juart: {_RECOVERED}\n"
        assert not private_state.exists()


@pytest.mark.parametrize("owner_alive", [False, True])
async def test_first_connect_after_a_killed_memory_operation(
    monkeypatch, private_state, killed_memory_operation, owner_alive
):
    session = await _started_session(monkeypatch, "Darwin", [])
    messages = []
    session.notify = messages.append
    if not owner_alive:
        killed_memory_operation._lease._lease.close()
    try:
        await session.connect()
        if owner_alive:
            # Left alone and reported by the connect itself, as before.
            assert messages == [f"Connection failed: {_BUSY}"]
            assert session.state == "DISCONNECTED" and private_state.is_file()
        else:
            assert messages[0] == _RECOVERED and messages[1].startswith("Connected: ")
            assert len(messages) == 2
            assert session.state == "CONNECTED" and not private_state.exists()
    finally:
        await session.shutdown()
