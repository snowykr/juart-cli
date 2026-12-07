import asyncio
import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

from juart.backends import quartus
from juart.backends.base import Target, TransportError

CABLE = "USB-Blaster [USB-0]"
NODES = f"""1) {CABLE}
  01234567   FPGA
   + Node 1C006E07  JTAG UART #7
   + Node 0C006E02  JTAG UART #2
  89ABCDEF   OTHER
   + Node 00006E00  Signal Tap #0
"""


class FakeHardwareLease:
    mode = "normal"

    def __init__(self):
        self.events = []
        self.acquired = False
        self.pending = False
        self.process = None
        self.close_error = None
        self.spawn_error = None

    def acquire(self):
        assert not self.acquired
        self.acquired = True
        self.events.append("acquire")

    def launch_worker(self, env):
        assert self.acquired and not self.pending
        if self.process is not None and self.process.returncode is None:
            raise TransportError("Hardware child has not been waited/reaped.", code="release")
        self.pending = True
        self.events.append("launch")
        return [sys.executable, "-u", "-c", WORKER, self.mode], {"env": env}

    def launch_discovery(self, argv, env):
        assert self.acquired and not self.pending
        if self.process is not None and self.process.returncode is None:
            raise TransportError("Hardware child has not been waited/reaped.", code="release")
        self.pending = True
        self.events.append("launch_discovery")
        return argv, {"env": env, "close_fds": True}

    def spawned(self, process=None):
        if self.spawn_error is not None:
            raise self.spawn_error
        self.events.append("spawned")
        self.process = process
        self.pending = False

    def close(self):
        assert not self.pending
        assert self.process is None or self.process.returncode is not None
        if self.close_error is not None:
            raise self.close_error
        self.events.append("close")
        self.acquired = False


@pytest.fixture
def installation(monkeypatch, tmp_path):
    monkeypatch.setattr(quartus, "HardwareLease", FakeHardwareLease)
    monkeypatch.setattr(quartus.platform, "system", lambda: "Linux")
    monkeypatch.setattr(quartus.platform, "machine", lambda: "x86_64")
    directory = tmp_path / "linux64"
    directory.mkdir()
    for name in ("libjtag_client.so", "libjtag_atlantic.so", "jtagconfig"):
        (directory / name).write_bytes(b"")
    return quartus._installation(str(tmp_path))


def test_parser_preserves_cable_names_and_ignores_remote_server():
    output = f"1) {CABLE}\n2) Remote server unused: not connected\n3) USB-BlasterII [2-3]\n"
    assert quartus._parse_cables(output) == [CABLE, "USB-BlasterII [2-3]"]


def test_parser_device_ordinals_and_instance_from_nodeid():
    assert quartus._parse_nodes(NODES) == {CABLE: {1: [7, 2], 2: []}}
    output = NODES + "  Captured IR: 12345678\n    12345678 noisy debug value\n  12345678   THIRD\n"
    assert quartus._parse_nodes(output)[CABLE] == {1: [7, 2], 2: [], 3: None}


@pytest.mark.parametrize(
    "extra",
    [
        "    + Node 0C006E07  JTAG UART #7\n",
        "    + Node 1C006E07  JTAG UART #7\n",
        "       + Node 0C006E09  JTAG UART #9\n",
    ],
)
def test_duplicate_or_hierarchical_uart_nodes_fail_closed(extra):
    output = f"1) {CABLE}\n  01234567   FPGA\n    + Node 0C006E07  JTAG UART #7\n" + extra
    with pytest.raises(TransportError) as error:
        quartus._parse_nodes(output)
    assert error.value.code == "target"


def test_auto_device_excludes_only_known_non_uart_devices():
    nodes = quartus._parse_nodes(NODES)
    assert quartus._resolve_target(Target(instance=7), [CABLE], nodes) == Target(CABLE, 1, 7)
    with pytest.raises(TransportError, match="instance"):
        quartus._resolve_target(Target(), [CABLE], nodes)
    assert quartus._resolve_target(Target(), [CABLE], {CABLE: {1: [7], 2: []}}) == Target(
        CABLE, 1, 7
    )


def _selection_error(target, cables, nodes):
    with pytest.raises(TransportError) as error:
        quartus._resolve_target(target, cables, nodes)
    assert error.value.code == "target"
    return str(error.value)


def test_cable_selection_messages_name_the_candidates():
    assert _selection_error(Target(), [], None).startswith("No JTAG cable found.")
    message = _selection_error(Target(), [CABLE, "USB-BlasterII [2-3]"], None)
    assert message == (
        f"Several JTAG cables found: {CABLE}, USB-BlasterII [2-3]. Select one with --cable."
    )
    # Explicit --device/--instance do not choose a cable.
    assert _selection_error(Target(device=1, instance=0), [CABLE, "Other"], None) == (
        f"Several JTAG cables found: {CABLE}, Other. Select one with --cable."
    )


@pytest.mark.parametrize(
    "target,nodes",
    [
        (Target(), {CABLE: {1: None}}),
        (Target(), {CABLE: {1: None, 2: None}}),
        (Target(), {CABLE: {1: []}}),
        (Target(), {CABLE: {1: [], 2: []}}),
        (Target(instance=3), {CABLE: {1: []}}),
        (Target(device=1), {CABLE: {1: None}}),
        (Target(device=1), {CABLE: {1: []}}),
    ],
)
def test_missing_uart_message_asks_whether_the_fpga_is_programmed(target, nodes):
    message = _selection_error(target, [CABLE], nodes)
    assert message.startswith(
        f"No JTAG UART found on {CABLE}; is the FPGA programmed with a design that contains "
        "a JTAG UART?"
    )
    assert "Several" not in message


@pytest.mark.parametrize(
    "target,nodes,listed",
    [
        (Target(), {CABLE: {1: [7, 2], 2: []}}, "device 1 instance 7, device 1 instance 2"),
        (Target(device=1), {CABLE: {1: [7, 2]}}, "device 1 instance 7, device 1 instance 2"),
        (Target(), {CABLE: {1: [0], 2: [0]}}, "device 1 instance 0, device 2 instance 0"),
        (
            Target(instance=0),
            {CABLE: {1: [0, 1], 2: [0]}},
            "device 1 instance 0, device 2 instance 0",
        ),
        (
            Target(),
            {CABLE: {1: [4], 3: [5, 6]}},
            "device 1 instance 4, device 3 instance 5, device 3 instance 6",
        ),
    ],
)
def test_several_uarts_message_lists_device_and_instance_pairs(target, nodes, listed):
    assert _selection_error(target, [CABLE], nodes) == (
        f"Several JTAG UARTs found: {listed}. Select one with --device and --instance."
    )


def test_unmatched_instance_message_lists_the_uarts_that_exist():
    message = _selection_error(Target(instance=9), [CABLE], {CABLE: {1: [0], 2: [3]}})
    assert "instance 9" in message
    assert "device 1 instance 0, device 2 instance 3" in message
    assert not message.startswith("No JTAG UART found on")


def test_unscanned_device_beside_a_uart_is_reported_as_such():
    message = _selection_error(Target(), [CABLE], {CABLE: {1: None, 2: [0], 3: None}})
    assert "device 2 instance 0" in message
    assert "devices 1, 3" in message
    assert "specify --device and --instance" in message
    assert not message.startswith(("Several", "No JTAG UART found"))


def test_empty_node_listing_names_the_cable():
    for nodes in ({}, None, {"Other": {1: [0]}}):
        message = _selection_error(Target(), [CABLE], nodes)
        assert CABLE in message and "specify both --device and --instance" in message


@pytest.mark.parametrize("nodes", [{CABLE: {1: [0], 2: None}}, {CABLE: {1: None}}, {}, None])
def test_incomplete_scan_requires_explicit_target(nodes):
    with pytest.raises(TransportError, match="specify"):
        quartus._resolve_target(Target(), [CABLE], nodes)
    assert quartus._resolve_target(Target(device=4, instance=9), [CABLE], nodes) == Target(
        CABLE, 4, 9
    )


@pytest.mark.parametrize(
    "target,cables,nodes",
    [
        (Target(), [], None),
        (Target(), [CABLE, "Other"], None),
        (Target("Wrong", 1, 0), [CABLE], None),
        (Target(device=0, instance=0), [CABLE], None),
        (Target(device=1, instance=-1), [CABLE], None),
        (Target(device=1, instance=256), [CABLE], None),
        (Target(), [CABLE], {CABLE: {1: [0], 2: [0]}}),
    ],
)
def test_target_ambiguity_and_invalid_identifiers(target, cables, nodes):
    with pytest.raises(TransportError):
        quartus._resolve_target(target, cables, nodes)


@pytest.mark.parametrize(
    "system,machine", [("Darwin", "arm64"), ("Linux", "aarch64"), ("Windows", "x86")]
)
def test_unsupported_host_has_actionable_diagnostic(monkeypatch, system, machine):
    monkeypatch.setattr(quartus.platform, "system", lambda: system)
    monkeypatch.setattr(quartus.platform, "machine", lambda: machine)
    result = quartus.availability("/unused")
    assert not result["available"]
    assert "x64" in result["detail"]


@pytest.mark.parametrize("invalid", ["platform", "files"])
async def test_connect_validates_installation_before_acquiring_lease(
    installation, monkeypatch, tmp_path, invalid
):
    state = tmp_path / "unused state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    if invalid == "platform":
        monkeypatch.setattr(quartus.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(quartus.platform, "machine", lambda: "arm64")
        expected = "architecture"
    else:
        installation.atlantic.unlink()
        expected = "library"

    def forbidden_lease():
        pytest.fail("Invalid installation must be rejected before acquiring hardware ownership")

    async def forbidden_discovery(*args, **kwargs):
        pytest.fail("Invalid installation must not start hardware discovery")

    monkeypatch.setattr(quartus, "HardwareLease", forbidden_lease)
    monkeypatch.setattr(quartus, "_discover", forbidden_discovery)
    transport = quartus.QuartusTransport(str(installation.root))
    with pytest.raises(TransportError) as error:
        await transport.connect(Target(CABLE, 1, 0))
    assert error.value.code == expected
    assert transport._lease is None
    assert not state.exists()
    await transport.close()


def test_availability_checks_only_trusted_root_files(installation, monkeypatch, tmp_path):
    monkeypatch.setenv("QUARTUS_ROOTDIR", str(installation.root))
    assert quartus.availability()["available"]
    assert quartus.availability()["root"] == str(installation.root)
    other = tmp_path / "other"
    assert not quartus.availability(str(other))["available"]
    installation.atlantic.unlink()
    assert "libjtag_atlantic.so" in quartus.availability()["detail"]


def test_missing_root_guidance(installation, monkeypatch):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    monkeypatch.setenv("PATH", "")
    result = quartus.availability()
    assert "--quartus-root" in result["detail"] and "PATH" in result["detail"]
    assert result["root"] is None


def _linux_tree(root):
    directory = root / "linux64"
    directory.mkdir(parents=True)
    for name in ("libjtag_client.so", "libjtag_atlantic.so", "jtagconfig"):
        (directory / name).write_bytes(b"")
    return root.resolve()


@pytest.mark.parametrize(
    "tool", ["linux64/jtagconfig", "bin/jtagconfig", "bin/quartus_stp", "linux64/quartus_stp"]
)
def test_root_is_derived_from_a_tool_on_path(installation, monkeypatch, tmp_path, tool):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    location = installation.root / tool
    location.parent.mkdir(exist_ok=True)
    location.write_bytes(b"")
    entries = [str(tmp_path / "absent"), str(tmp_path / "empty"), str(location.parent)]
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join(entries))
    assert quartus._installation() == installation
    assert quartus.availability() == {
        "available": True,
        "detail": quartus.availability(str(installation.root))["detail"],
        "root": str(installation.root),
    }
    assert quartus._environment(quartus._installation())["QUARTUS_ROOTDIR"] == str(
        installation.root
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink creation")
@pytest.mark.parametrize("link", ["file", "directory"])
def test_root_from_path_follows_symlinks_to_the_installation(
    installation, monkeypatch, tmp_path, link
):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    local = tmp_path / "local"
    if link == "file":
        (local / "tools").mkdir(parents=True)
        (local / "tools" / "jtagconfig").symlink_to(installation.jtagconfig)
        entry = local / "tools"
    else:
        local.mkdir()
        (local / "tools").symlink_to(installation.directory, target_is_directory=True)
        entry = local / "tools"
    monkeypatch.setenv("PATH", str(entry))
    assert quartus._installation().root == installation.root


@pytest.mark.parametrize("entry", ["", ".", "linux64", "../linux64"])
def test_root_from_path_never_uses_the_current_directory(installation, monkeypatch, entry):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    monkeypatch.chdir(installation.directory if entry in {"", "."} else installation.root)
    if entry == "../linux64":
        monkeypatch.chdir(installation.directory)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, entry]))
    with pytest.raises(TransportError, match="--quartus-root") as error:
        quartus._installation()
    assert error.value.code == "installation"
    assert quartus.availability()["root"] is None


def test_root_from_path_requires_a_recognised_tool_directory(installation, monkeypatch, tmp_path):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    tools = tmp_path / "opt" / "tools"
    tools.mkdir(parents=True)
    (tools / "jtagconfig").write_bytes(b"")
    (tools / "linux64").mkdir()  # a directory named like a tool is not a tool
    monkeypatch.setenv("PATH", os.pathsep.join([str(tools), str(installation.root)]))
    with pytest.raises(TransportError, match="--quartus-root") as error:
        quartus._installation()
    assert error.value.code == "installation"


def test_root_from_path_skips_tool_directories_without_an_installation(
    installation, monkeypatch, tmp_path
):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    wrappers = tmp_path / "home" / "bin"
    wrappers.mkdir(parents=True)
    (wrappers / "jtagconfig").write_bytes(b"")
    monkeypatch.setenv("PATH", str(wrappers))
    with pytest.raises(TransportError, match="--quartus-root") as error:
        quartus._installation()
    assert error.value.code == "installation"
    assert quartus.availability()["root"] is None
    monkeypatch.setenv("PATH", os.pathsep.join([str(wrappers), str(installation.directory)]))
    assert quartus._installation() == installation


def test_explicit_roots_keep_priority_over_path(installation, monkeypatch, tmp_path):
    from_path = installation.root
    from_environment = _linux_tree(tmp_path / "environment")
    from_option = _linux_tree(tmp_path / "option")
    monkeypatch.setenv("PATH", str(from_path / "linux64"))
    monkeypatch.setenv("QUARTUS_ROOTDIR", str(from_environment))
    assert quartus._installation().root == from_environment
    assert quartus._installation(str(from_option)).root == from_option
    # A broken explicit setting is reported, never silently replaced by PATH.
    (from_environment / "linux64" / "jtagconfig").unlink()
    with pytest.raises(TransportError, match="Missing Quartus") as error:
        quartus._installation()
    assert str(from_environment) in str(error.value)
    monkeypatch.setenv("QUARTUS_ROOTDIR", str(tmp_path / "absent"))
    assert quartus.availability()["root"] == str(tmp_path / "absent")
    assert not quartus.availability()["available"]


def test_incomplete_root_from_path_is_reported_with_its_location(installation, monkeypatch):
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    monkeypatch.setenv("PATH", str(installation.directory))
    installation.atlantic.unlink()
    result = quartus.availability()
    assert not result["available"]
    assert str(installation.atlantic) in result["detail"]
    assert result["root"] == str(installation.root)


@pytest.mark.parametrize("subdirectory", ["quartus", "qprogrammer"])
@pytest.mark.parametrize("source", ["option", "environment", "path"])
def test_version_directory_resolves_to_its_installation_subdirectory(
    installation, monkeypatch, tmp_path, subdirectory, source
):
    version = tmp_path / "25.1std"
    expected = _linux_tree(version / subdirectory)
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    monkeypatch.setenv("PATH", "")
    if source == "option":
        root = str(version)
    elif source == "environment":
        root = None
        monkeypatch.setenv("QUARTUS_ROOTDIR", str(version))
    else:
        root = None
        (version / "bin").mkdir()
        (version / "bin" / "jtagconfig").write_bytes(b"")
        monkeypatch.setenv("PATH", str(version / "bin"))
    actual = quartus._installation(root)
    assert actual.root == expected
    assert actual.directory == expected / "linux64"
    assert quartus.availability(root)["root"] == str(expected)
    # The worker receives the resolved root and must resolve it to the same place.
    assert quartus._installation(str(actual.root)) == actual


def test_root_with_its_own_library_directory_is_not_redirected(installation, monkeypatch):
    _linux_tree(installation.root / "quartus")
    installation.atlantic.unlink()
    with pytest.raises(TransportError, match="Missing Quartus") as error:
        quartus._installation(str(installation.root))
    assert str(installation.atlantic) in str(error.value)


def test_windows_root_is_derived_from_bin64_on_path(monkeypatch, tmp_path):
    monkeypatch.setattr(quartus.platform, "system", lambda: "Windows")
    monkeypatch.setattr(quartus.platform, "machine", lambda: "AMD64")
    monkeypatch.delenv("QUARTUS_ROOTDIR", raising=False)
    directory = tmp_path / "quartus" / "bin64"
    directory.mkdir(parents=True)
    for name in ("jtag_client.dll", "jtag_atlantic.dll", "jtagconfig.exe"):
        (directory / name).write_bytes(b"")
    (directory / "jtagconfig").write_bytes(b"")
    monkeypatch.setenv("PATH", str(directory))
    actual = quartus._installation()
    assert actual.root == (tmp_path / "quartus").resolve()
    assert actual.jtagconfig == actual.directory / "jtagconfig.exe"
    (directory / "jtagconfig.exe").unlink()
    # Only the platform's executable name identifies an installation.
    with pytest.raises(TransportError, match="--quartus-root"):
        quartus._installation()


def test_invalid_root_returns_diagnostic(installation):
    result = quartus.availability("invalid\x00root")
    assert not result["available"]
    assert "installation root" in result["detail"]


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
async def test_timeouts_must_be_finite_positive(timeout):
    with pytest.raises(ValueError):
        quartus.QuartusTransport(operation_timeout=timeout)
    transport = quartus.QuartusTransport()
    with pytest.raises(ValueError):
        await transport.read(1, timeout)
    with pytest.raises(ValueError):
        await transport.write(b"a", timeout)


def test_dependency_environment_excludes_cwd(installation, monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", ".:/unsafe")
    assert quartus._environment(installation)["LD_LIBRARY_PATH"] == str(installation.directory)


class _WindowsEnviron(dict):
    """os.environ on Windows: lookups ignore case, and copy() is a plain upper-cased dict."""

    def __init__(self, values):
        super().__init__({key.upper(): value for key, value in values.items()})

    def get(self, key, default=None):
        return super().get(key.upper(), default)

    def copy(self):
        return dict(self)


@pytest.mark.parametrize("system_root", ["absolute", "relative", "", None])
def test_windows_dependency_path_uses_the_real_system_root(
    installation, monkeypatch, tmp_path, system_root
):
    values = {"Path": os.pathsep.join([".", str(tmp_path / "unsafe")])}
    if system_root is not None:
        values["SystemRoot"] = str(tmp_path / "WinNT") if system_root == "absolute" else system_root
    monkeypatch.setattr(quartus.os, "environ", _WindowsEnviron(values))
    windows = dataclasses.replace(installation, system="Windows")
    root = tmp_path / "WinNT" if system_root == "absolute" else Path(r"C:\Windows")
    environment = quartus._environment(windows)
    assert environment["PATH"] == os.pathsep.join(
        map(str, (installation.directory, root / "System32", root))
    )
    assert environment["QUARTUS_ROOTDIR"] == str(installation.root)
    assert "LD_LIBRARY_PATH" not in environment


async def test_list_cables_invokes_hardware_discovery(installation, monkeypatch):
    async def discover(actual, args, timeout, *, owner, cable=None):
        assert actual == installation
        assert args == ["--listhardware"]
        return f"1) {CABLE}\n"

    monkeypatch.setattr(quartus, "_discover", discover)
    assert await quartus.list_cables(str(installation.root)) == [CABLE]


@pytest.mark.parametrize(
    "text",
    [
        "Error when scanning hardware - fail",
        "Unable to lock chain",
        "No JTAG hardware available",
        "SLD nodes in hierarchy lower than 8th-level cannot be accessed",
    ],
)
async def test_exit_zero_discovery_errors_are_rejected(installation, monkeypatch, text):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys; print(sys.argv[1])",
        text,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(TransportError) as error:
        await quartus._discover(installation, ["--nodes"], 1, owner=quartus.QuartusTransport())
    assert error.value.code == "discovery"
    assert process.returncode == 0


async def test_discovery_ignores_failed_remote_sections_with_valid_local_cables(
    installation, monkeypatch
):
    output = (
        "1) Remote server unavailable: not connected\n"
        "  Error: remote connection failed\n"
        f"2) {CABLE}\n"
        "  01234567   FPGA\n"
        "   + Node 0C006E07 JTAG UART #7\n"
        "3) Remote server unused: not connected\n"
        "  Unable to access remote hardware\n"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys; print(sys.argv[1])",
        output,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    owner = quartus.QuartusTransport()
    discovered = await quartus._discover(installation, ["--nodes"], 1, owner=owner)
    assert quartus._parse_cables(discovered) == [CABLE]
    assert quartus._parse_nodes(discovered) == {CABLE: {1: [7]}}
    assert owner._discovery_process is None
    assert owner.info()["discovery_pid"] is None
    assert process.returncode == 0


@pytest.mark.parametrize(
    "output,diagnostic,returncode",
    [
        (
            f"1) {CABLE}\n  Error: local chain failed\n2) Remote server unused: not connected",
            "",
            0,
        ),
        (f"1) Remote server unused: not connected\n2) {CABLE}\n  Unable to lock chain", "", 0),
        (f"1) {CABLE}\n2) Remote server unused: not connected", "Error: local driver failed", 0),
        (
            f"1) {CABLE}\n2) Remote server unused: not connected\nError: local driver failed",
            "",
            0,
        ),
        (
            f"1) {CABLE}",
            "1) Remote server unused: not connected\nError: local driver failed",
            0,
        ),
        (f"1) {CABLE}\n2) Remote server unused: not connected", "", 1),
    ],
)
async def test_discovery_remote_sections_do_not_hide_local_failures(
    installation, monkeypatch, output, diagnostic, returncode
):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys; print(sys.argv[1]); print(sys.argv[2], file=sys.stderr); "
        "sys.exit(int(sys.argv[3]))",
        output,
        diagnostic,
        str(returncode),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    owner = quartus.QuartusTransport()
    with pytest.raises(TransportError) as error:
        await quartus._discover(installation, ["--nodes"], 1, owner=owner)
    assert error.value.code == "discovery"
    assert owner._discovery_process is None
    assert process.returncode == returncode


OTHER = "USB-BlasterII [2-3]"
HEALTHY = f"{CABLE}\n  01234567   FPGA\n   + Node 0C006E07 JTAG UART #7\n"
# The helper below replaces the attribute it is looked up through.
_create_subprocess_exec = asyncio.create_subprocess_exec


async def _discovery_printing(monkeypatch, output, diagnostic="", returncode=0):
    process = await _create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys; print(sys.argv[1]); print(sys.argv[2], file=sys.stderr); "
        "sys.exit(int(sys.argv[3]))",
        output,
        diagnostic,
        str(returncode),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)


@pytest.mark.parametrize(
    "output",
    [
        f"1) {OTHER}\n  Unable to lock chain\n2) {HEALTHY}",
        f"1) {HEALTHY}2) {OTHER}\n  Unable to lock chain\n",
        f"1) {OTHER}\n  Error: local chain failed\n2) {HEALTHY}"
        "3) Remote server unused: not connected\n",
    ],
    ids=["other-first", "other-last", "other-and-remote"],
)
async def test_selected_cable_discovery_ignores_failures_of_other_cables(
    installation, monkeypatch, output
):
    await _discovery_printing(monkeypatch, output)
    owner = quartus.QuartusTransport()
    discovered = await quartus._discover(installation, ["--nodes"], 1, owner=owner, cable=CABLE)
    assert quartus._parse_nodes(discovered, cable=CABLE) == {CABLE: {1: [7]}}
    # Without a selected cable every local section still counts.
    await _discovery_printing(monkeypatch, output)
    with pytest.raises(TransportError) as error:
        await quartus._discover(installation, ["--nodes"], 1, owner=owner)
    assert error.value.code == "discovery"


@pytest.mark.parametrize(
    "output,diagnostic,returncode,quoted",
    [
        (
            f"1) {OTHER}\n  Error: local chain failed\n2) {CABLE}\n  Unable to lock chain\n",
            "",
            0,
            "Unable to lock chain",
        ),
        (
            f"Error: local driver failed\n1) {OTHER}\n  Error: local chain failed\n2) {HEALTHY}",
            "",
            0,
            "Error: local driver failed",
        ),
        (
            f"1) {OTHER}\n  Error: local chain failed\nError: local driver failed\n2) {HEALTHY}",
            "",
            0,
            "Error: local driver failed",
        ),
        (
            f"1) {OTHER}\n  Error: local chain failed\n2) {HEALTHY}",
            "Error: local driver failed",
            0,
            "Error: local driver failed",
        ),
        (f"1) {OTHER}\n  Error: local chain failed\n2) {HEALTHY}", "", 1, CABLE),
    ],
    ids=["own-section", "leading-line", "line-after-section", "stderr", "exit-status"],
)
async def test_selected_cable_discovery_rejects_and_quotes_only_relevant_failures(
    installation, monkeypatch, output, diagnostic, returncode, quoted
):
    await _discovery_printing(monkeypatch, output, diagnostic, returncode)
    owner = quartus.QuartusTransport()
    with pytest.raises(TransportError) as error:
        await quartus._discover(installation, ["--nodes"], 1, owner=owner, cable=CABLE)
    assert error.value.code == "discovery"
    assert quoted in str(error.value)
    assert OTHER not in str(error.value) and "local chain failed" not in str(error.value)
    assert owner._discovery_process is None


async def test_connect_to_selected_cable_survives_another_cable_failing_its_scan(
    installation, monkeypatch
):
    original_spawn = asyncio.create_subprocess_exec
    outputs = {
        "--listhardware": f"1) {OTHER}\n2) {CABLE}\n",
        "--nodes": f"1) {OTHER}\n  Unable to lock chain\n2) {HEALTHY}",
    }

    async def spawn(*args, **kwargs):
        if args[0] == str(installation.jtagconfig):
            return await original_spawn(
                sys.executable, "-c", f"print({outputs[args[1]]!r})", **kwargs
            )
        return await original_spawn(*args, **kwargs)

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(FakeHardwareLease, "mode", "normal")
    transport = quartus.QuartusTransport(str(installation.root), operation_timeout=2)
    try:
        await transport.connect(Target(cable=CABLE))
        assert transport.info()["connected"]
        assert (transport.info()["cable"], transport.info()["device"]) == (CABLE, 1)
        assert transport.info()["instance"] == 7
    finally:
        await transport.close()


# A real child process with controllable RPC behavior; no vendor library fallback.
WORKER = r"""
import json, sys, time
mode = sys.argv[1]
for line in sys.stdin:
    request = json.loads(line)
    op = request['op']
    if op == 'connect':
        if mode == 'slow_connect': time.sleep(0.8)
        result = request['target']
        if mode == 'mismatch': result['instance'] += 1
    elif op == 'write':
        if mode == 'hang_write': time.sleep(60)
        count = min(2, request['length']) if mode != 'zero' else 0
        print(json.dumps({'id': request['id'], 'event': 'accepted', 'accepted': count}), flush=True)
        if mode == 'hang_flush': time.sleep(60)
        if mode == 'flush_error':
            print(json.dumps({'id': request['id'], 'ok': False, 'error': {'message': 'flush failed', 'code': 'native'}}), flush=True)
            continue
        result = count
        if mode == 'invalid_count': result = 'invalid'
        if mode == 'mismatched_count': result = count - 1
        if mode == 'regressed_ack':
            result = count - 1
            print(json.dumps({'id': request['id'], 'event': 'accepted', 'accepted': result}), flush=True)
    elif op == 'read':
        if mode == 'hang_read': time.sleep(60)
        result = '41005a'[:request['length']*2]
    elif op == 'close':
        if mode == 'hang_close': time.sleep(60)
        result = None
    if mode == 'malformed':
        print('not json', flush=True)
    else:
        print(json.dumps({'id': request['id'], 'ok': True, 'result': result}), flush=True)
    if op == 'close': break
"""


async def transport_with_worker(mode="normal", operation_timeout=0.5, **options):
    transport = quartus.QuartusTransport(operation_timeout=operation_timeout, **options)
    lease = FakeHardwareLease()
    lease.mode = mode
    lease.acquire()
    transport._lease = lease
    argv, kwargs = lease.launch_worker(os.environ.copy())
    transport._process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        **kwargs,
    )
    lease.spawned(transport._process)
    transport._connected = True
    return transport


@pytest.mark.parametrize("mode,count", [("normal", 2), ("zero", 0)])
async def test_rpc_preserves_short_and_zero_writes_and_read_nul(mode, count):
    transport = await transport_with_worker(mode)
    process = transport._process
    try:
        assert await transport.write(b"abc", 1) == count
        assert await transport.read(3, 1) == b"A\x00Z"
        assert await transport.read(1, 1) == b"A"
    finally:
        await transport.close()
    assert process.returncode is not None
    await transport.close()


@pytest.mark.parametrize(
    "mode,accepted", [("hang_write", 0), ("hang_flush", 2), ("flush_error", 2)]
)
async def test_write_timeout_and_flush_errors_kill_reap_preserve_prefix(mode, accepted):
    transport = await transport_with_worker(mode)
    process = transport._process
    with pytest.raises(TransportError) as error:
        await transport.write(b"abc", 0.15)
    assert error.value.accepted == accepted
    assert error.value.uncertain
    assert process.returncode is not None
    assert transport._process is None
    assert not transport.info()["connected"]


@pytest.mark.parametrize("mode", ["invalid_count", "mismatched_count", "regressed_ack"])
@pytest.mark.parametrize("release_fails", [False, True])
async def test_invalid_final_write_reply_preserves_accepted_prefix(
    monkeypatch, mode, release_fails
):
    transport = await transport_with_worker(mode)
    process = transport._process
    stop = transport._stop

    async def failed_release():
        await stop()
        raise TransportError("release failed", code="release")

    if release_fails:
        monkeypatch.setattr(transport, "_stop", failed_release)
    try:
        with pytest.raises(TransportError) as error:
            await transport.write(b"abc", 1)
        assert error.value.accepted == 2
        assert error.value.uncertain
        assert error.value.code == ("release" if release_fails else "worker")
        assert process.returncode is not None
        assert transport._process is None
    finally:
        await stop()


async def test_write_cancellation_preserves_acknowledged_count_and_reaps():
    transport = await transport_with_worker("hang_flush", 5)
    process = transport._process
    # Observe a real acknowledgement without racing a wall-clock sleep.
    received = asyncio.Event()
    original = process.stdout.readline

    async def readline():
        line = await original()
        if b'"accepted"' in line:
            received.set()
        return line

    process.stdout.readline = readline
    task = asyncio.create_task(transport.write(b"abc", 5))
    await asyncio.wait_for(received.wait(), 2)
    task.cancel()
    with pytest.raises(TransportError) as error:
        await task
    assert error.value.accepted == 2
    assert error.value.uncertain
    assert process.returncode is not None


async def test_read_cancellation_and_close_interrupt_reap():
    transport = await transport_with_worker("hang_read", 5)
    process = transport._process
    entered = asyncio.Event()
    original = process.stdin.drain

    async def drain():
        await original()
        entered.set()

    process.stdin.drain = drain
    task = asyncio.create_task(transport.read(10, 5))
    await entered.wait()
    await transport.close()
    with pytest.raises(TransportError):
        await task
    assert process.returncode is not None
    await transport.close()


async def test_cancel_read_kills_worker():
    transport = await transport_with_worker("hang_read", 5)
    process = transport._process
    entered = asyncio.Event()
    original = process.stdin.drain

    async def drain():
        await original()
        entered.set()

    process.stdin.drain = drain
    task = asyncio.create_task(transport.read(10, 5))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.returncode is not None


async def test_closed_io_never_spawns_worker():
    transport = quartus.QuartusTransport()
    with pytest.raises(TransportError) as read_error:
        await transport.read(1, 1)
    with pytest.raises(TransportError) as write_error:
        await transport.write(b"a", 1)
    assert read_error.value.code == write_error.value.code == "closed"
    assert not write_error.value.uncertain
    await transport.close()


async def test_serialized_operations_do_not_mix_responses():
    transport = await transport_with_worker()
    try:
        results = await asyncio.gather(
            transport.write(b"abc", 1), transport.read(3, 1), transport.write(b"a", 1)
        )
        assert results == [2, b"A\x00Z", 1]
    finally:
        await transport.close()


@pytest.mark.parametrize("mode", ["hang_close", "malformed"])
async def test_close_failure_is_bounded_and_reaped(mode):
    transport = await transport_with_worker(mode, 0.15)
    process = transport._process
    with pytest.raises(TransportError):
        await transport.close()
    assert process.returncode is not None
    await transport.close()


@pytest.mark.parametrize("mode", ["normal", "mismatch"])
async def test_connect_resolves_actual_target_and_reconnect_identity(
    installation, monkeypatch, mode
):
    async def discover(actual, args, timeout, *, owner, cable=None):
        if args == ["--listhardware"]:
            return f"1) {CABLE}\n"
        return f"1) {CABLE}\n  12345678   FPGA\n   + Node 0C006E07 JTAG UART #7\n"

    monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(FakeHardwareLease, "mode", mode)
    transport = quartus.QuartusTransport(str(installation.root), operation_timeout=2)
    if mode == "mismatch":
        with pytest.raises(TransportError) as error:
            await transport.connect(Target())
        assert error.value.code == "target_mismatch"
        assert transport._process is None
        assert transport._lease is None
    else:
        await transport.connect(Target())
        assert transport.info()["device"] == 1
        assert transport.info()["instance"] == 7
        await transport.close()
        assert transport.info()["instance"] == 7


@pytest.mark.parametrize("device", [None, 1])
@pytest.mark.parametrize(
    "invalid",
    [
        "    + Node 0C006E07 JTAG UART #7\n    + Node 1C006E07 JTAG UART #7\n",
        "       + Node 0C006E09 JTAG UART #9\n",
    ],
)
async def test_connect_selected_target_ignores_unrelated_uart_ambiguity(
    installation, monkeypatch, device, invalid
):
    unrelated_device = "  89ABCDEF   OTHER\n" + invalid if device is not None else ""
    output = (
        "1) Other cable\n  89ABCDEF   OTHER\n" + invalid + f"2) {CABLE}\n  01234567   FPGA\n"
        "    + Node 0C006E07 JTAG UART #7\n" + unrelated_device
    )

    async def discover(actual, args, timeout, *, owner, cable=None):
        return output

    monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(FakeHardwareLease, "mode", "normal")
    transport = quartus.QuartusTransport(str(installation.root), operation_timeout=2)
    try:
        await transport.connect(Target(cable=CABLE, device=device))
        assert transport.info()["cable"] == CABLE
        assert transport.info()["device"] == 1
        assert transport.info()["instance"] == 7
    finally:
        await transport.close()


@pytest.mark.parametrize("device", [None, 1])
@pytest.mark.parametrize(
    "invalid",
    [
        "    + Node 0C006E07 JTAG UART #7\n    + Node 1C006E07 JTAG UART #7\n",
        "       + Node 0C006E09 JTAG UART #9\n",
    ],
)
async def test_connect_selected_target_rejects_relevant_uart_ambiguity(
    installation, monkeypatch, device, invalid
):
    async def discover(actual, args, timeout, *, owner, cable=None):
        return f"1) {CABLE}\n  01234567   FPGA\n" + invalid

    monkeypatch.setattr(quartus, "_discover", discover)
    transport = quartus.QuartusTransport(str(installation.root))
    with pytest.raises(TransportError) as error:
        await transport.connect(Target(cable=CABLE, device=device))
    assert error.value.code == "target"
    assert transport._process is None
    assert transport._lease is None


async def test_automatic_device_selection_rejects_unrelated_device_hierarchy(
    installation, monkeypatch
):
    output = (
        f"1) {CABLE}\n  01234567   FPGA\n"
        "    + Node 0C006E07 JTAG UART #7\n"
        "  89ABCDEF   OTHER\n"
        "       + Node 0C006E09 JTAG UART #9\n"
    )

    async def discover(actual, args, timeout, *, owner, cable=None):
        return output

    monkeypatch.setattr(quartus, "_discover", discover)
    transport = quartus.QuartusTransport(str(installation.root))
    with pytest.raises(TransportError) as error:
        await transport.connect(Target(cable=CABLE, instance=7))
    assert error.value.code == "target"
    assert transport._process is None
    assert transport._lease is None


@pytest.mark.parametrize("streams", ["stdout", "stderr", "stdout,stderr"])
async def test_discovery_output_overflow_reaps_child(installation, monkeypatch, streams):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-c",
        "import sys\nwhile True:\n"
        f" for name in {streams.split(',')!r}:\n"
        "  stream = getattr(sys, name); stream.write('x' * 64); stream.flush()\n",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(quartus, "_DISCOVERY_OUTPUT_LIMIT", 256)
    owner = quartus.QuartusTransport()
    try:
        with pytest.raises(TransportError, match="256-byte output limit") as error:
            await quartus._discover(installation, ["--nodes"], 2, owner=owner)
        assert error.value.code == "discovery"
        assert len(str(error.value)) < 100
        assert process.returncode is not None
        assert owner.info()["discovery_pid"] is None
    finally:
        await quartus._reap(process)


@pytest.mark.parametrize("stdout_size", [128, 129])
async def test_discovery_output_budget_is_shared_and_inclusive(
    installation, monkeypatch, stdout_size
):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"import sys; sys.stdout.write('x' * {stdout_size}); sys.stderr.write('y' * 128)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(quartus, "_DISCOVERY_OUTPUT_LIMIT", 256)
    owner = quartus.QuartusTransport()
    try:
        if stdout_size == 128:
            assert await quartus._discover(installation, ["--nodes"], 2, owner=owner) == "x" * 128
        else:
            with pytest.raises(TransportError, match="256-byte output limit"):
                await quartus._discover(installation, ["--nodes"], 2, owner=owner)
        assert process.returncode is not None
        assert owner.info()["discovery_pid"] is None
    finally:
        await quartus._reap(process)


async def test_discovery_timeout_and_cancel_reap(installation, monkeypatch):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(TimeoutError):
        await quartus._discover(installation, ["--nodes"], 0.05, owner=quartus.QuartusTransport())
    assert process.returncode is not None


async def test_reap_failure_is_bounded_keeps_ownership_for_retry(monkeypatch):
    class Process:
        pid = 9876
        returncode = None
        released = False
        kills = 0

        def kill(self):
            self.kills += 1

        async def wait(self):
            if not self.released:
                await asyncio.Event().wait()
            self.returncode = -9
            return -9

    process = Process()
    transport = quartus.QuartusTransport()
    transport._process = process
    lease = FakeHardwareLease()
    lease.acquire()
    lease.spawned(process)
    transport._lease = lease
    original = quartus._reap

    async def bounded_reap(child):
        await original(child, 0.01)

    monkeypatch.setattr(quartus, "_reap", bounded_reap)
    with pytest.raises(TransportError) as error:
        await transport._stop()
    assert error.value.code == "release"
    assert "9876" in str(error.value)
    assert transport._process is process
    assert transport.info()["worker_pid"] == 9876
    assert transport._lease is lease and lease.acquired
    assert "close" not in lease.events
    process.released = True
    await transport._stop()
    assert transport._process is None
    assert transport._lease is None and not lease.acquired
    assert lease.events[-1] == "close"
    assert process.kills == 2


@pytest.mark.parametrize("arguments", [["--listhardware"], ["--nodes"]])
@pytest.mark.parametrize("connecting", [False, True])
async def test_discovery_reap_failure_keeps_ownership_until_close_retry(
    installation, monkeypatch, arguments, connecting
):
    class Process:
        pid = 8765
        returncode = None
        released = False
        kills = 0

        @property
        def stdout(self):
            return self

        @property
        def stderr(self):
            return self

        async def read(self, size):
            await asyncio.Event().wait()

        def kill(self):
            self.kills += 1

        async def wait(self):
            if not self.released:
                await asyncio.Event().wait()
            self.returncode = -9
            return -9

    process = Process()
    original_reap = quartus._reap
    original_discover = quartus._discover

    async def spawn(*args, **kwargs):
        return process

    async def bounded_reap(child):
        await original_reap(child, 0.01)

    async def discover(actual, args, timeout, *, owner, cable=None):
        if args == arguments:
            return await original_discover(actual, args, timeout, owner=owner)
        return f"1) {CABLE}\n"

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(quartus, "_reap", bounded_reap)
    monkeypatch.setattr(quartus, "_discover", discover)
    transport = quartus.QuartusTransport(str(installation.root), operation_timeout=0.02)
    with pytest.raises(TransportError) as error:
        if connecting:
            await transport.connect(Target())
        else:
            await quartus._discover(installation, arguments, 0.01, owner=transport)
    assert error.value.code == "release"
    assert transport._discovery_process is process
    assert transport.info()["discovery_pid"] == process.pid
    lease = transport._lease
    assert lease is not None and lease.acquired
    assert "close" not in lease.events
    assert process.returncode is None
    with pytest.raises(TransportError) as error:
        await transport.close()
    assert error.value.code == "release"
    assert transport._discovery_process is process
    assert process.returncode is None
    process.released = True
    await transport.close()
    assert transport._discovery_process is None
    assert transport.info()["discovery_pid"] is None
    assert transport._lease is None and not lease.acquired
    assert process.returncode == -9
    assert process.kills == (4 if connecting else 3)
    await transport.close()


async def test_connect_uses_lease_launch_and_borrows_it_for_discovery(installation, monkeypatch):
    class Lease(FakeHardwareLease):
        # The lease decides how its children start; every spawn passes that through.
        def launch_worker(self, env):
            argv, kwargs = super().launch_worker(env)
            return argv, {**kwargs, "start_new_session": True}

        def launch_discovery(self, argv, env):
            argv, kwargs = super().launch_discovery(argv, env)
            return argv, {**kwargs, "start_new_session": True}

    lease = Lease()
    monkeypatch.setattr(quartus, "HardwareLease", lambda: lease)
    original_spawn = asyncio.create_subprocess_exec
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == str(installation.jtagconfig):
            return await original_spawn(sys.executable, "-c", f"print({NODES!r})", **kwargs)
        return await original_spawn(*args, **kwargs)

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    transport = quartus.QuartusTransport(str(installation.root))
    try:
        await transport.connect(Target(CABLE, instance=7))
        assert lease.events == [
            "acquire",
            "launch_discovery",
            "spawned",
            "launch_discovery",
            "spawned",
            "launch",
            "spawned",
        ]
        for (argv, kwargs), argument in zip(calls[:2], ("--listhardware", "--nodes")):
            assert argv == (str(installation.jtagconfig), argument)
            assert kwargs["env"]["LD_LIBRARY_PATH"] == str(installation.directory)
            assert kwargs["close_fds"] is True
            assert kwargs["start_new_session"] is True
            assert kwargs["stdout"] == asyncio.subprocess.PIPE
            assert kwargs["stderr"] == asyncio.subprocess.PIPE
        argv, kwargs = calls[2]
        assert argv == (sys.executable, "-u", "-c", WORKER, "normal")
        assert kwargs["env"]["LD_LIBRARY_PATH"] == str(installation.directory)
        # The worker's parent watch needs to know which process started it.
        assert kwargs["env"][quartus.WORKER_PARENT_ENV] == str(os.getpid())
        assert kwargs["start_new_session"] is True
        assert kwargs["stdin"] == asyncio.subprocess.PIPE
        assert kwargs["stdout"] == asyncio.subprocess.PIPE
        assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
        assert transport.info()["lease_owned"]
        with pytest.raises(TransportError, match="waited/reaped"):
            await quartus._discover(installation, ["--nodes"], 2, owner=transport)
        assert transport._lease is lease and lease.acquired
        assert len(calls) == 3
    finally:
        await transport.close()
    assert lease.events[-1] == "close" and not lease.acquired
    assert not transport.info()["lease_owned"]


@pytest.mark.parametrize("discovery", [False, True])
async def test_confirmed_spawn_failure_releases_lease(installation, monkeypatch, discovery):
    lease = FakeHardwareLease()
    monkeypatch.setattr(quartus, "HardwareLease", lambda: lease)

    async def discover(*args, **kwargs):
        return f"1) {CABLE}\n"

    async def spawn(*args, **kwargs):
        raise OSError("fixture creation failed")

    if not discovery:
        monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    transport = quartus.QuartusTransport(str(installation.root))
    with pytest.raises(OSError if discovery else TransportError, match="fixture creation failed"):
        if discovery:
            await quartus._discover(installation, ["--nodes"], 1, owner=transport)
        else:
            await transport.connect(Target(CABLE, 1, 7))
    assert transport._lease is None and not lease.acquired
    assert transport._worker_spawn is None and transport._discovery_spawn is None
    assert lease.events == (
        ["acquire", "launch_discovery", "spawned", "close"]
        if discovery
        else ["acquire", "launch", "spawned", "close"]
    )
    assert lease.process is None and not lease.pending
    await transport.close()


@pytest.mark.parametrize("discovery", [False, True])
@pytest.mark.parametrize("creation_fails", [False, True])
async def test_pending_creation_retains_lease_until_late_adoption_and_reap(
    installation, monkeypatch, discovery, creation_fails
):
    lease = FakeHardwareLease()
    monkeypatch.setattr(quartus, "HardwareLease", lambda: lease)
    monkeypatch.setattr(quartus, "_SPAWN_RELEASE_TIMEOUT", 0.01)
    started, release = asyncio.Event(), asyncio.Event()
    original_spawn = asyncio.create_subprocess_exec
    children = []

    async def discover(*args, **kwargs):
        return f"1) {CABLE}\n"

    async def spawn(*args, **kwargs):
        started.set()
        await release.wait()
        if creation_fails:
            raise OSError("late fixture creation failure")
        if discovery:
            args = (sys.executable, "-c", "import time; time.sleep(60)")
        process = await original_spawn(*args, **kwargs)
        children.append(process)
        return process

    if not discovery:
        monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    transport = quartus.QuartusTransport(str(installation.root), operation_timeout=0.02)
    connecting = asyncio.create_task(transport.connect(Target(CABLE, 1, 7)))
    try:
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(TransportError) as error:
            await connecting
        assert error.value.code == "release"
        pending = transport._discovery_spawn if discovery else transport._worker_spawn
        assert pending is not None and not pending.done()
        assert transport._lease is lease and lease.acquired
        assert "close" not in lease.events
        assert lease.pending
        with pytest.raises(TransportError) as error:
            await transport.close()
        assert error.value.code == "release"
        assert transport._lease is lease and not pending.cancelled()
    finally:
        release.set()
        # Resolve the retained creation before requesting the bounded close retry.
        pending = transport._discovery_spawn if discovery else transport._worker_spawn
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await transport.close()
    assert transport._lease is None and not lease.acquired and not lease.pending
    assert all(process.returncode is not None for process in children)
    assert lease.events.count("spawned") == 1
    assert lease.events[-1] == "close"


@pytest.mark.parametrize("discovery", [False, True])
@pytest.mark.parametrize("failed_creation", [False, True])
async def test_launch_handle_release_failure_retains_creation_for_close_retry(
    installation, monkeypatch, failed_creation, discovery
):
    lease = FakeHardwareLease()
    lease.spawn_error = OSError("fixture duplicate close failed")
    monkeypatch.setattr(quartus, "HardwareLease", lambda: lease)
    original_spawn = asyncio.create_subprocess_exec

    async def discover(*args, **kwargs):
        return f"1) {CABLE}\n"

    async def spawn(*args, **kwargs):
        if failed_creation:
            raise OSError("fixture spawn failed")
        if discovery:
            args = (sys.executable, "-c", "import time; time.sleep(60)")
        return await original_spawn(*args, **kwargs)

    if not discovery:
        monkeypatch.setattr(quartus, "_discover", discover)
    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    transport = quartus.QuartusTransport(str(installation.root))
    try:
        with pytest.raises(TransportError) as error:
            await transport.connect(Target(CABLE, 1, 7))
        assert error.value.code == "release"
        pending = transport._discovery_spawn if discovery else transport._worker_spawn
        assert pending is not None and pending.done()
        assert transport._lease is lease and lease.pending and lease.acquired
        assert "close" not in lease.events
    finally:
        lease.spawn_error = None
        await transport.close()
    assert transport._worker_spawn is None and transport._process is None
    assert transport._discovery_spawn is None and transport._discovery_process is None
    assert transport._lease is None and not lease.acquired and not lease.pending
    assert lease.process is None or lease.process.returncode is not None


@pytest.mark.parametrize(
    "failure",
    [OSError("fixture close failed"), TransportError("fixture close failed", code="release")],
)
async def test_write_release_failure_retains_lease_and_accepted_prefix(failure):
    transport = await transport_with_worker("hang_flush")
    lease, process = transport._lease, transport._process
    try:
        # Establish child readiness before measuring a short flush timeout;
        # interpreter startup is not the accepted-prefix behavior under test.
        assert await transport.read(1, 2) == b"A"
        lease.close_error = failure
        with pytest.raises(TransportError) as error:
            await transport.write(b"ABC", 0.1)
        assert error.value.code == "release"
        assert error.value.accepted == 2 and error.value.uncertain
        assert process.returncode is not None and transport._process is None
        assert transport._lease is lease and lease.acquired
        assert "close" not in lease.events
    finally:
        lease.close_error = None
        await transport.close()
    assert transport._lease is None and not lease.acquired


async def test_lease_close_failure_retains_ownership_after_worker_reap():
    transport = await transport_with_worker()
    lease, process = transport._lease, transport._process
    lease.close_error = TransportError("fixture lease close failed", code="release")
    try:
        with pytest.raises(TransportError, match="fixture lease close failed"):
            await transport.close()
        assert process.returncode is not None and transport._process is None
        assert transport._lease is lease and lease.acquired
        assert "close" not in lease.events
    finally:
        lease.close_error = None
        await transport.close()
    assert transport._lease is None and not lease.acquired


async def test_disconnect_cancels_connect_during_discovery(installation, monkeypatch):
    started, released = asyncio.Event(), asyncio.Event()

    async def discover(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            released.set()

    monkeypatch.setattr(quartus, "_discover", discover)
    transport = quartus.QuartusTransport(str(installation.root))
    connecting = asyncio.create_task(transport.connect(Target()))
    await started.wait()
    await transport.close()
    assert released.is_set()
    assert connecting.cancelled()
    assert transport._process is None
    assert not transport.info()["connected"]


@pytest.mark.parametrize("late_creation", [False, True])
async def test_discovery_cancellation_reaps_child(installation, monkeypatch, late_creation):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    started, release = asyncio.Event(), asyncio.Event()

    async def spawn(*args, **kwargs):
        started.set()
        if late_creation:
            await release.wait()
        return process

    monkeypatch.setattr(quartus.asyncio, "create_subprocess_exec", spawn)
    owner = quartus.QuartusTransport()
    discovery = asyncio.create_task(quartus._discover(installation, ["--nodes"], 10, owner=owner))
    await started.wait()
    lease = owner._lease
    discovery.cancel()
    # Let cancellation reach the shielded, still unresolved creation first.
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await discovery
    assert process.returncode is not None
    assert lease.events == ["acquire", "launch_discovery", "spawned", "close"]
    assert not lease.pending and not lease.acquired and owner._lease is None


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
async def test_connect_timeout_must_be_finite_positive(timeout):
    with pytest.raises(ValueError, match="connect_timeout"):
        quartus.QuartusTransport(connect_timeout=timeout)


async def test_connect_timeout_defaults_to_the_operation_timeout():
    assert quartus.QuartusTransport().connect_timeout == 3.0
    assert quartus.QuartusTransport(operation_timeout=0.5).connect_timeout == 0.5
    transport = quartus.QuartusTransport(connect_timeout=7.5)
    assert (transport.connect_timeout, transport.operation_timeout) == (7.5, 3.0)


async def _stub_discovery(monkeypatch, seen):
    async def discover(actual, args, timeout, *, owner, cable=None):
        seen.append((args[0], timeout))
        if args == ["--listhardware"]:
            return f"1) {CABLE}\n"
        return f"1) {CABLE}\n  12345678   FPGA\n   + Node 0C006E07 JTAG UART #7\n"

    monkeypatch.setattr(quartus, "_discover", discover)


@pytest.mark.parametrize("configured,expected", [(None, 3.0), (7.5, 7.5)])
async def test_every_connect_gives_discovery_the_configured_timeout(
    installation, monkeypatch, configured, expected
):
    seen = []
    await _stub_discovery(monkeypatch, seen)
    monkeypatch.setattr(FakeHardwareLease, "mode", "normal")
    transport = quartus.QuartusTransport(str(installation.root), connect_timeout=configured)
    try:
        # The second round is what :connect does after a :disconnect.
        for _ in range(2):
            await transport.connect(Target())
            await transport.close()
    finally:
        await transport.close()
    assert seen == [("--listhardware", expected), ("--nodes", expected)] * 2


async def test_open_is_bounded_by_the_connect_timeout_alone(installation, monkeypatch):
    await _stub_discovery(monkeypatch, [])
    # The worker answers the open request after 0.8 s.
    monkeypatch.setattr(FakeHardwareLease, "mode", "slow_connect")
    patient = quartus.QuartusTransport(
        str(installation.root), operation_timeout=0.5, connect_timeout=10
    )
    try:
        await patient.connect(Target())
        assert patient.info()["connected"]
    finally:
        await patient.close()
    hasty = quartus.QuartusTransport(
        str(installation.root), operation_timeout=10, connect_timeout=0.2
    )
    try:
        with pytest.raises(TransportError) as error:
            await hasty.connect(Target())
        assert error.value.code == "timeout"
        assert str(error.value) == (
            "Quartus connection timed out; worker and discovery process reaped."
        )
        assert hasty._process is None and hasty._lease is None
    finally:
        await hasty.close()


@pytest.mark.parametrize("options", [{}, {"connect_timeout": 0.05}])
async def test_write_is_bounded_by_its_own_timeout_alone(options):
    # Neither a shorter operation timeout nor a shorter connect timeout cuts it short.
    transport = await transport_with_worker("hang_flush", 0.1, **options)
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with pytest.raises(TransportError) as error:
            await transport.write(b"abc", 0.6)
        assert loop.time() - started >= 0.5
        assert (error.value.code, error.value.accepted) == ("timeout", 2)
        assert str(error.value) == "Quartus operation timed out; worker killed and reaped."
    finally:
        await transport.close()


async def test_connect_timeout_does_not_bound_a_close():
    transport = await transport_with_worker("hang_close", 0.4, connect_timeout=0.05)
    process = transport._process
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(TransportError) as error:
        await transport.close()
    assert loop.time() - started >= 0.3
    assert error.value.code == "timeout" and process.returncode is not None
    await transport.close()


@pytest.mark.parametrize("options,expected", [({}, 3.0), ({"timeout": 7.5}, 7.5)])
async def test_list_cables_gives_discovery_the_configured_timeout(
    installation, monkeypatch, options, expected
):
    seen = []
    await _stub_discovery(monkeypatch, seen)
    assert await quartus.list_cables(str(installation.root), **options) == [CABLE]
    assert seen == [("--listhardware", expected)]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
async def test_real_discovery_process_stays_in_this_process_group(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    executable = Path(sys._base_executable)
    installation = quartus.Installation(
        tmp_path, executable.parent, executable, executable, executable, "Linux"
    )
    transport = quartus.QuartusTransport()
    report = "import os; print(os.getsid(0), os.getpgrp())"
    output = await quartus._discover(installation, ["-I", "-S", "-c", report], 8, owner=transport)
    session, group = map(int, output.split())
    # A terminal signal that ends this process ends discovery too: jtagconfig holds
    # a copy of the hardware lease and has no other tie to this process's life.
    assert session == os.getsid(0) and group == os.getpgrp()
    assert transport._lease is None and transport._discovery_process is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
async def test_real_worker_runs_in_its_own_session_and_ends_with_its_input(tmp_path, monkeypatch):
    from juart._memory_owner import HardwareLease

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    lease = HardwareLease()
    lease.acquire()
    argv, kwargs = lease.launch_worker(os.environ.copy())
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **kwargs,
    )
    lease.spawned(process)
    try:
        assert os.getsid(process.pid) != os.getsid(0)
        assert os.getpgid(process.pid) != os.getpgrp()
        # No vendor library is loaded before a connect request.
        process.stdin.write(b'{"id":1,"op":"read","length":1}\n')
        reply = json.loads(await asyncio.wait_for(process.stdout.readline(), 8))
        assert reply["error"]["code"] == "closed"
        # Parent death closes this pipe; end-of-input alone ends the worker.
        process.stdin.close()
        assert await asyncio.wait_for(process.wait(), 8) == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        lease.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent identity")
def test_real_worker_ends_after_its_parent_is_gone_even_with_its_input_open(monkeypatch):
    """A worker blocked in a native call never reads end-of-input; the watch ends it."""
    import subprocess
    import time

    from juart.backends import _quartus_worker as worker
    from juart.backends.quartus import WORKER_PARENT_ENV

    # The test holds the write end, so the orphaned worker never sees end-of-input.
    read_end, write_end = os.pipe()
    launcher = (
        "import os, subprocess, sys\n"
        "child = subprocess.Popen(\n"
        "    [sys.executable, '-c', 'import sys; from juart.backends import _quartus_worker as w;'\n"
        "     ' w.ORPHAN_GRACE = 0.2; w._watch_parent.__defaults__ = (0.2, 0.05); w.main()'],\n"
        "    stdin=int(sys.argv[1]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        f"    env={{**os.environ, {WORKER_PARENT_ENV!r}: str(os.getpid())}}, start_new_session=True,\n"
        ")\n"
        "print(child.pid, flush=True)\n"
    )
    try:
        parent = subprocess.run(
            [sys.executable, "-c", launcher, str(read_end)],
            pass_fds=(read_end,),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        pid = int(parent.stdout)
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline:
                os.kill(pid, 0)
                time.sleep(0.05)
            os.kill(pid, 9)
            pytest.fail("the worker outlived its parent with its input still open")
        except ProcessLookupError:
            pass
    finally:
        os.close(read_end)
        os.close(write_end)
    assert worker.ORPHANED_STATUS == 126


def test_worker_parent_watch_waits_for_the_parent_then_exits(monkeypatch):
    from juart.backends import _quartus_worker as worker

    parents = iter([41, 41, 1])
    events = []
    monkeypatch.setattr(worker.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(worker.time, "sleep", events.append)

    def leave(status):
        events.append(("exit", status))
        raise SystemExit

    monkeypatch.setattr(worker.os, "_exit", leave)
    with pytest.raises(SystemExit):
        worker._watch_parent(41, grace=3.0, interval=0.5)
    assert events == [0.5, 0.5, 3.0, ("exit", 126)]
