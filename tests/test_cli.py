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
    monkeypatch.setattr(quartus, "QuartusTransport", lambda root: object())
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

    async def discover(root):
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

    async def fail(root):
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

    async def forbidden():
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
    monkeypatch.setattr(macos, "MacOSTransport", lambda: object())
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

    async def discover():
        calls.append("discover")
        return [cable]

    transport = object()
    monkeypatch.setattr(macos, "list_cables", discover)
    monkeypatch.setattr(macos, "MacOSTransport", lambda: transport)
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
