import subprocess
import sys

import pytest

from juart import __version__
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


@pytest.mark.parametrize(
    "args",
    [
        ["--driver", "unimplemented"],
        ["--device", "-1"],
        ["--instance", "NaN"],
        ["--list-cables", "--list-drivers"],
    ],
)
def test_invalid_configuration_is_rejected(args):
    with pytest.raises(SystemExit) as result:
        parser().parse_args(args)
    assert result.value.code == 2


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

    monkeypatch.setattr(quartus, "list_cables", discover)
    args = parser().parse_args(["--list-cables", "--quartus-root", "installation with spaces"])
    assert await run(args) == 0
    assert capsys.readouterr().out.splitlines() == ["USB-Blaster [USB-0]", "Other [USB-1]"]


async def test_discovery_error_is_visible(monkeypatch, capsys):
    from juart.backends import quartus
    from juart.backends.base import TransportError

    async def fail(root):
        raise TransportError("JTAG server unavailable", code="server_unavailable")

    monkeypatch.setattr(quartus, "list_cables", fail)
    assert await run(parser().parse_args(["--list-cables"])) == 1
    assert "JTAG server unavailable" in capsys.readouterr().err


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
