"""Hardware-free native loader checks, never enumeration/context/open calls.

Default: audit availability/help/version/copy/list-drivers in fresh processes.
Darwin opt-ins (separate from JUART_RUN_HARDWARE, which is always forced to 0):
  JUART_RUN_MACOS_LOADER=1: load both *production-path* Homebrew dylibs only.
  JUART_RUN_MACOS_FIXTURES=1: compile/load real local dylib error fixtures.
Use pytest -s to retain platform, library realpath/hash/version and command records.
Neither opt-in calls _libraries(): that routine invokes a native version function.
"""

import json
import os
import platform
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import juart

_PACKAGE_PARENT = Path(juart.__file__).resolve().parent.parent


def _env():
    env = os.environ.copy()
    env["JUART_RUN_HARDWARE"] = "0"
    # No DYLD_* search/architecture override is introduced by these tests.
    return env


def _child(code, tmp_path, *args):
    command = [sys.executable, "-I", "-S", "-c", code, str(_PACKAGE_PARENT), *map(str, args)]
    print("native-command:", json.dumps(command, ensure_ascii=False), flush=True)
    result = subprocess.run(
        command, cwd=tmp_path, env=_env(), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    report = json.loads(result.stdout.splitlines()[-1])
    print("native-evidence:", json.dumps(report, ensure_ascii=False), flush=True)
    return report


_AUDIT = r"""
import contextlib, ctypes, io, json, pathlib, sys
sys.path.insert(0, sys.argv[1])
loads = []
spawns = []
def audit(event, args):
    if event in {"ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle"}:
        loads.append([event, repr(args)])
        raise AssertionError("native loading/symbol access in parent-only operation")
    if event == "subprocess.Popen":
        spawns.append(repr(args))
        raise AssertionError("hardware helper launched in parent-only operation")
sys.addaudithook(audit)
from juart.backends import macos
from juart.cli import main
operation = sys.argv[2]
output = io.StringIO()
with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
    if operation == "availability":
        status = macos.availability()
        assert isinstance(status["available"], bool)
        assert isinstance(status["detail"], str) and status["detail"]
        rc = 0
    else:
        arguments = {"help": ["--help"], "version": ["--version"],
                     "copy": ["--copy-examples", sys.argv[3]],
                     "list-drivers": ["--list-drivers"]}[operation]
        try:
            rc = main(arguments)
        except SystemExit as exc:
            rc = exc.code
assert rc == 0, (operation, rc, output.getvalue())
text = output.getvalue()
if operation == "help": assert "--driver" in text
if operation == "version": assert text.startswith("juart ")
if operation == "copy":
    destination = pathlib.Path(sys.argv[3])
    assert (destination / "scripts" / "memget.tcl").is_file()
    assert (destination / "fpga" / "echo_memory" / "juart_echo.sv").is_file()
if operation == "list-drivers":
    rows = [line.split("\t") for line in text.splitlines()]
    assert {row[0] for row in rows} == {"macos", "quartus"}, rows
    assert all(len(row) == 3 and row[1] in {"available", "unavailable"} for row in rows)
assert loads == [] and spawns == []
assert "prompt_toolkit" not in sys.modules
operation_loads = list(loads)
# Prove the observer is live, without ever reaching the system loader.
try:
    ctypes.CDLL("juart-audit-control-must-never-reach-dyld")
except AssertionError:
    assert len(loads) == 1 and loads[0][0] == "ctypes.dlopen", loads
else:
    raise AssertionError("ctypes audit control did not block loading")
print(json.dumps({"operation": operation, "ctypes_events": operation_loads, "spawns": spawns,
                  "audit_control_blocked": True, "output": text, "hardware": "not accessed"}))
"""


@pytest.mark.parametrize("operation", ["availability", "help", "version", "copy", "list-drivers"])
def test_parent_only_operations_never_load_native_code(tmp_path, operation):
    report = _child(_AUDIT, tmp_path, operation, tmp_path / "copied examples 日本語 space")
    assert report["ctypes_events"] == []
    assert report["spawns"] == []
    assert report["audit_control_blocked"] is True


_PLATFORM = r"""
import ctypes, hashlib, json, os, pathlib, platform, shutil, subprocess, sys
sys.path.insert(0, sys.argv[1])
context = {"python": sys.version, "executable": sys.executable, "system": platform.system(),
           "release": platform.release(), "kernel": platform.version(),
           "mac_ver": platform.mac_ver()[0], "architecture": platform.machine(),
           "loader_environment": {k: v for k, v in os.environ.items() if k.startswith("DYLD_")},
           "JUART_RUN_HARDWARE": os.environ.get("JUART_RUN_HARDWARE"),
           "hardware": "not accessed", "native_functions_called": []}
assert context["JUART_RUN_HARDWARE"] == "0"
# ctypes is initialized before the hook: its own PyDLL(None) bootstrap isn't a
# backend load. Any symbol lookup below would violate the no-function contract.
loads = []
def audit(event, args):
    if event == "ctypes.dlopen": loads.append(str(args[0]))
    if event in {"ctypes.dlsym", "ctypes.dlsym/handle"}:
        raise AssertionError("native symbol lookup forbidden in load-only probe")
sys.addaudithook(audit)
from juart.backends import _macos_usbblaster as engine
def describe(path):
    path = pathlib.Path(path)
    data = {"path": str(path), "realpath": str(path.resolve()),
            "exists": path.is_file()}
    if path.is_file():
        data["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        tool = shutil.which("otool")
        if tool:
            command = [tool, "-L", str(path)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            data["image_versions_command"] = command
            data["image_versions_status"] = result.returncode
            data["image_versions"] = result.stdout
            data["image_versions_error"] = result.stderr
        else:
            data["image_versions"] = "unavailable: otool is not installed; no version function called"
    return data
"""

_PRODUCTION_LOAD = (
    _PLATFORM
    + r"""
try:
    paths = engine.library_paths()
except OSError as exc:
    context["skip"] = str(exc)
    print(json.dumps(context))
    raise SystemExit(0)
prefix = {"arm64": "/opt/homebrew", "x86_64": "/usr/local"}[platform.machine()]
assert tuple(paths) == (prefix + "/opt/libftdi/lib/libftdi1.dylib",
                        prefix + "/opt/libusb/lib/libusb-1.0.dylib"), paths
assert all(pathlib.Path(path).is_absolute() for path in paths)
handles = [engine._load_library("ftdi1"), engine._load_library("usb-1.0")]
assert [handle._name for handle in handles] == list(paths)
assert loads == list(paths), loads
context.update(probe="production absolute Homebrew lookup, unpatched", libraries=[describe(p) for p in paths],
               ctypes_loads=loads)
print(json.dumps(context))
"""
)


@pytest.mark.skipif(sys.platform != "darwin", reason="actual native Darwin loader required")
@pytest.mark.skipif(
    os.environ.get("JUART_RUN_MACOS_LOADER") != "1",
    reason="set JUART_RUN_MACOS_LOADER=1 for child-only production dylib loads (no USB)",
)
def test_production_homebrew_dylibs_load_in_child_without_native_calls(tmp_path):
    report = _child(_PRODUCTION_LOAD, tmp_path)
    if "skip" in report:
        pytest.skip("production Homebrew dylibs unavailable: " + report["skip"])
    assert len(report["libraries"]) == len(report["ctypes_loads"]) == 2
    assert report["native_functions_called"] == []
    for library in report["libraries"]:
        assert library["exists"] and len(library["sha256"]) == 64
        assert Path(library["realpath"]).is_absolute()


def _compile(compiler, source, destination, *flags):
    architecture = [] if "-arch" in flags else ["-arch", platform.machine()]
    command = [
        compiler,
        "-dynamiclib",
        str(source),
        "-o",
        str(destination),
        "-Wl,-install_name," + str(destination),
        *architecture,
        *map(str, flags),
    ]
    print("native-fixture-command:", json.dumps(command, ensure_ascii=False), flush=True)
    result = subprocess.run(command, env=_env(), capture_output=True, text=True, timeout=30)
    return result


def _compile_required(compiler, source, destination, *flags):
    result = _compile(compiler, source, destination, *flags)
    if result.returncode:
        pytest.skip("local Darwin dylib toolchain unavailable: " + result.stderr)


@pytest.fixture(scope="module")
def native_images(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("error dylib fixtures require a native Darwin loader")
    if os.environ.get("JUART_RUN_MACOS_FIXTURES") != "1":
        pytest.skip("set JUART_RUN_MACOS_FIXTURES=1 to compile child-only dylib error fixtures")
    if platform.machine() not in {"arm64", "x86_64"}:
        pytest.skip("native fixtures require arm64/x86_64 Python")
    compiler = shutil.which("clang")
    if compiler is None:
        pytest.skip("local clang unavailable; no native fixture result claimed")
    root = tmp_path_factory.mktemp("native dylibs") / "fixtures 日本語 space"
    root.mkdir()
    source = root / "fixture.c"
    source.write_text("int juart_fixture_symbol(void) { return 7; }\n", encoding="utf-8")
    paths = root / "libftdi1.dylib", root / "libusb-1.0.dylib"
    for path in paths:
        _compile_required(compiler, source, path)
    return {"root": root, "compiler": compiler, "source": source, "paths": paths}


_FIXTURE_LOAD = (
    _PLATFORM
    + r"""
paths = tuple(sys.argv[2:4])
# Test-only injection at the internal path boundary. CDLL, Mach-O validation,
# dependency resolution, and the production CableError translation remain real.
# This is NOT evidence about Homebrew selection; that is the unpatched probe.
engine.library_paths = lambda: paths
expected_failure = sys.argv[4]
handles = []
try:
    for name in ("ftdi1", "usb-1.0"):
        handles.append(engine._load_library(name))
except engine.CableError as exc:
    assert exc.code == -4, exc
    assert "Cannot load " in str(exc) and "Python/Homebrew" in str(exc), str(exc)
    assert expected_failure in str(exc), (expected_failure, str(exc))
    assert isinstance(exc.__cause__, OSError), repr(exc.__cause__)
    context.update(error=str(exc), cause=str(exc.__cause__))
else:
    assert expected_failure == "success", "negative control unexpectedly loaded"
context.update(probe="test-only injected library_paths; real CDLL/error translation", libraries=[describe(p) for p in paths],
               ctypes_loads=loads, successful_loads=[handle._name for handle in handles])
print(json.dumps(context))
"""
)


def _fixture_probe(tmp_path, paths, failure):
    return _child(_FIXTURE_LOAD, tmp_path, *paths, failure)


def test_compiled_fixture_positive_control_loads_both_without_functions(native_images, tmp_path):
    report = _fixture_probe(tmp_path, native_images["paths"], "success")
    assert "error" not in report
    assert report["successful_loads"] == list(map(str, native_images["paths"]))
    assert report["native_functions_called"] == []


@pytest.mark.parametrize("missing", [0, 1], ids=["absent-libftdi", "absent-libusb"])
def test_missing_native_library_is_real_child_loader_failure(native_images, tmp_path, missing):
    paths = list(native_images["paths"])
    paths[missing] = native_images["root"] / ("absent-" + paths[missing].name)
    assert not paths[missing].exists()
    report = _fixture_probe(tmp_path, paths, str(paths[missing]))
    assert len(report["successful_loads"]) == missing
    assert report["ctypes_loads"][-1] == str(paths[missing])
    assert "no such file" in report["cause"].lower() or "not found" in report["cause"].lower()


def test_invalid_native_binary_is_real_child_loader_failure(native_images, tmp_path):
    invalid = native_images["root"] / "invalid.dylib"
    invalid.write_bytes(b"Not a Mach-O dynamic library\n")
    report = _fixture_probe(tmp_path, (invalid, native_images["paths"][1]), str(invalid))
    assert report["successful_loads"] == []
    assert any(
        word in report["cause"].lower() for word in ("mach-o", "too short", "file too short")
    )


def test_wrong_architecture_is_real_child_loader_failure(native_images, tmp_path):
    architecture = platform.machine()
    if architecture not in {"arm64", "x86_64"}:
        pytest.skip("wrong-slice fixture supports native arm64/x86_64 only")
    other = "x86_64" if architecture == "arm64" else "arm64"
    wrong = native_images["root"] / "wrong-architecture.dylib"
    _compile_required(native_images["compiler"], native_images["source"], wrong, "-arch", other)
    # Validate that the compiler really emitted the opposite thin Mach-O slice;
    # a successful host load must not be mislabeled a wrong-architecture test.
    header = wrong.read_bytes()[:8]
    assert header[:4] == b"\xcf\xfa\xed\xfe", header
    cpu = struct.unpack("<I", header[4:])[0]
    assert cpu == {"arm64": 0x0100000C, "x86_64": 0x01000007}[other]
    report = _fixture_probe(tmp_path, (wrong, native_images["paths"][1]), str(wrong))
    assert report["successful_loads"] == []
    assert any(word in report["cause"].lower() for word in ("architecture", "incompatible", "arch"))


def test_missing_transitive_dependency_is_real_child_loader_failure(native_images, tmp_path):
    root = native_images["root"]
    dependency_source = root / "dependency.c"
    dependency_source.write_text(
        "int juart_fixture_dependency(void) { return 1; }\n", encoding="utf-8"
    )
    dependency = root / "libprivate_dependency.dylib"
    _compile_required(native_images["compiler"], dependency_source, dependency)
    source = root / "transitive.c"
    source.write_text(
        "extern int juart_fixture_dependency(void);\n"
        "int juart_fixture_symbol(void) { return juart_fixture_dependency(); }\n",
        encoding="utf-8",
    )
    dependent = root / "missing-transitive.dylib"
    _compile_required(native_images["compiler"], source, dependent, dependency)
    # First prove this actual linked image loads; no functions are invoked.
    control = _fixture_probe(tmp_path, (dependent, native_images["paths"][1]), "success")
    assert len(control["successful_loads"]) == 2
    dependency.rename(dependency.with_suffix(".hidden"))
    # Fresh process: a previous dyld handle cannot mask the now-missing image.
    report = _fixture_probe(tmp_path, (dependent, native_images["paths"][1]), str(dependent))
    assert report["successful_loads"] == []
    assert str(dependency) in report["cause"]
    assert any(
        word in report["cause"].lower() for word in ("not loaded", "not found", "no such file")
    )
