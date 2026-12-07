import builtins
import subprocess
import sys
from pathlib import Path

import pytest

from juart import __version__, cli
from juart.cli import main, parser, run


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
        "--macro-file PATH load command macros from TOML without running them",
        ":macro list/show/run",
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
        ["--macro-file", "macros.toml", "--list-drivers"],
        ["--macro-file", "macros.toml", "--list-cables"],
        ["--macro-file", "macros.toml", "--copy-examples", "examples"],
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


@pytest.mark.parametrize("failure", ["missing", "toml", "schema", "shell"])
def test_invalid_macro_file_fails_before_backend_or_session_construction(
    monkeypatch, tmp_path, capsys, failure
):
    path = tmp_path / "macros.toml"
    if failure == "toml":
        path.write_text("version = [", encoding="utf-8")
    elif failure == "schema":
        path.write_text("version = 99\n[macros]\n", encoding="utf-8")
    elif failure == "shell":
        path.write_text(
            "version = 1\n[macros.unsafe]\nparameters = []\n"
            'steps = [{command = "!", args = ["echo forbidden"]}]\n',
            encoding="utf-8",
        )
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        assert not name.startswith("juart.backends"), "invalid macros reached backend setup"
        return original_import(name, *args, **kwargs)

    def unexpected_session(*args, **kwargs):
        pytest.fail("invalid macros reached Session construction")

    monkeypatch.setattr(builtins, "__import__", checked_import)
    monkeypatch.setattr(cli, "create_session", unexpected_session)
    assert main(["--macro-file", str(path)]) == 1
    assert "juart:" in capsys.readouterr().err


@pytest.mark.parametrize(
    "mode", [["--list-drivers"], ["--list-cables"], ["--copy-examples", "out"]]
)
def test_macro_mode_conflicts_do_not_load_or_connect(monkeypatch, mode):
    from juart import macros

    def unexpected_load(path):
        pytest.fail("conflicting mode loaded a macro file")

    def unexpected_session(*args, **kwargs):
        pytest.fail("conflicting mode constructed a session")

    monkeypatch.setattr(macros, "load_macros", unexpected_load)
    monkeypatch.setattr(cli, "create_session", unexpected_session)
    with pytest.raises(SystemExit) as result:
        main(["--macro-file", "unused.toml", *mode])
    assert result.value.code == 2


async def test_macro_registry_is_loaded_once_before_session_and_not_executed(monkeypatch, tmp_path):
    from juart import macros, terminal
    from juart.backends import quartus
    from juart.session import Session

    path = tmp_path / "command macros.toml"
    path.write_text(
        'version = 1\n[macros.inspect]\nparameters = []\nsteps = [{command = "info", args = []}]\n',
        encoding="utf-8",
    )
    events = []
    original_load = macros.load_macros
    original_create = cli.create_session
    registry = None

    def load(path):
        nonlocal registry
        events.append("load")
        registry = original_load(path)
        return registry

    def create(*args, **kwargs):
        assert events == ["load"]
        assert kwargs["macros"] is registry
        events.append("session")
        return original_create(*args, **kwargs)

    async def unexpected_execute(self, line):
        pytest.fail("loading a macro executed a command")

    async def unexpected_connect(self):
        pytest.fail("CLI connected before handing control to the terminal")

    async def capture(session, *, shell):
        assert events == ["load", "session"]
        assert session.macros is registry
        assert session.macros.names == ("inspect",)
        assert not session.macro_active
        return 0

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus, "QuartusTransport", lambda *args, **kwargs: object())
    monkeypatch.setattr(macros, "load_macros", load)
    monkeypatch.setattr(cli, "create_session", create)
    monkeypatch.setattr(Session, "execute", unexpected_execute)
    monkeypatch.setattr(Session, "connect", unexpected_connect)
    monkeypatch.setattr(terminal, "run_terminal", capture)
    assert await run(parser().parse_args(["--macro-file", str(path)])) == 0
    assert events == ["load", "session"]


async def test_no_macro_option_does_not_load_ambient_files(monkeypatch, tmp_path):
    from juart import macros

    (tmp_path / "macros.toml").write_text("not valid TOML", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    def unexpected_load(path):
        pytest.fail("macro loading must be explicit")

    monkeypatch.setattr(macros, "load_macros", unexpected_load)
    session = await _started_session(monkeypatch, "Linux", [])
    assert session.macros.names == ()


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
    described = _help_text(capsys)
    for fragment in (
        "--connect-timeout SECONDS time limit for a connect (cable discovery, driver start "
        "and open together) and for --list-cables, 0.1-60 (default: 3)",
        "--write-timeout SECONDS time a send may wait for the JTAG UART to accept data before "
        "it fails and the UART disconnects, 0.1-60 (default: 2)",
        "--memory-timeout SECONDS time limit for one :memset or :memget run, 0.1-3600 "
        "(default: 120)",
    ):
        assert fragment in described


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


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
async def test_both_drivers_accept_the_whole_option_range(monkeypatch, system):
    from juart.backends import macos

    # The command line's range is the one the macOS worker accepts.
    assert cli.MAX_IO_TIMEOUT == macos.REQUEST_TIMEOUT_LIMIT
    session = await _started_session(
        monkeypatch, system, ["--connect-timeout", "60", "--write-timeout", "60"]
    )
    assert (session.transport.connect_timeout, session.write_timeout) == (60.0, 60.0)
