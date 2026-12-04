"""Opt-in, real artifact installs; never build/download in the default unit suite.

Supply absolute JUART_TEST_WHEEL and JUART_TEST_SDIST paths from one `uv build`.
Run with `JUART_RUN_HARDWARE=0 uv run pytest -s -q tests/test_installed_package.py`.
The tests use uv and private tool/cache/bin directories. Venv installs omit
runtime dependencies; uv-tool resolves the declared dependencies normally.
UV_OFFLINE defaults to 1: prepopulate the build cache or explicitly permit network
with UV_OFFLINE=0 when installing the sdist (Hatchling is a build dependency).
No copied source tree is represented as an installed artifact.
"""

import base64
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

import juart

_PACKAGE_PARENT = Path(juart.__file__).resolve().parent.parent
_CHECKOUT = Path(__file__).resolve().parents[1]
_WORKER = "juart/backends/_macos_worker.py"
_MODULES = (
    "juart/_bootstrap.py",
    _WORKER,
    "juart/backends/macos.py",
    "juart/backends/_macos_usbblaster.py",
    "juart/backends/_macos_jtag.py",
    "juart/backends/_macos_atlantic.py",
)
_EXAMPLES = (
    "juart/examples/NOTICE",
    "juart/examples/scripts/memget.tcl",
    "juart/examples/scripts/memset.tcl",
    "juart/examples/fpga/echo/juart_echo.sv",
    "juart/examples/fpga/echo_memory/juart_echo.sv",
)
_EPOCH = "0123456789abcdef0123456789abcdef"


def _environment():
    env = os.environ.copy()
    env["JUART_RUN_HARDWARE"] = "0"
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.setdefault("UV_OFFLINE", "1")
    # In particular, never change DYLD_LIBRARY_PATH/FALLBACK_LIBRARY_PATH to make
    # an artifact test pass. Helpers must use the production absolute lookup.
    return env


def _run(argv, *, cwd, env, **kwargs):
    argv = list(map(str, argv))
    print("installed-command:", json.dumps(argv, ensure_ascii=False), flush=True)
    return subprocess.run(
        argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=180, **kwargs
    )


def _require_success(result):
    assert result.returncode == 0, (result.args, result.stdout, result.stderr)
    return result.stdout


def _artifact(kind):
    value = os.environ.get("JUART_TEST_" + kind.upper())
    if not value:
        pytest.skip(f"set JUART_TEST_{kind.upper()} to an explicitly built artifact")
    path = Path(value).expanduser().resolve()
    assert path.is_file(), f"artifact does not exist: {path}"
    assert path.name.endswith(".whl" if kind == "wheel" else ".tar.gz"), path
    print(
        "artifact:",
        json.dumps(
            {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return path


def _uv():
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("real artifact installation requires uv on PATH")
    return uv


def _outside_checkout(path):
    path = path.resolve()
    assert path != _CHECKOUT and _CHECKOUT not in path.parents, path
    assert path != _PACKAGE_PARENT and _PACKAGE_PARENT not in path.parents, path
    return path


def _install(artifact, root, *, tool=False):
    root = _outside_checkout(root)
    root.mkdir(parents=True)
    env = _environment()
    # All three uv directories are disposable, including uv-tool's executable
    # links. The shared user tool/cache/bin directories are never modified.
    env.update(
        UV_TOOL_DIR=str(root / "private tools"),
        UV_TOOL_BIN_DIR=str(root / "private bin"),
        UV_CACHE_DIR=str(root / "private cache"),
    )
    # An explicit cache seed permits offline sdist builds without a global write.
    seed = os.environ.get("JUART_TEST_UV_CACHE_SEED")
    if seed:
        shutil.copytree(Path(seed).expanduser().resolve(), env["UV_CACHE_DIR"])
    if tool:
        command = [_uv(), "tool", "install", "--python", sys.executable, str(artifact)]
        _require_success(_run(command, cwd=root, env=env))
        candidates = list((root / "private tools").glob("*/bin/python"))
        if os.name == "nt":
            candidates = list((root / "private tools").glob("*/Scripts/python.exe"))
        assert len(candidates) == 1, candidates
        python = candidates[0]
        console = root / "private bin" / ("juart.exe" if os.name == "nt" else "juart")
    else:
        venv = root / "venv 日本語 space"
        _require_success(_run([_uv(), "venv", "--python", sys.executable, venv], cwd=root, env=env))
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        _require_success(
            _run(
                [_uv(), "pip", "install", "--python", python, "--no-deps", artifact],
                cwd=root,
                env=env,
            )
        )
        console = python.with_name("juart.exe" if os.name == "nt" else "juart")
    # This is the actual generated console entrypoint, not source `python -m`.
    assert _require_success(_run([console, "--version"], cwd=root, env=env)).startswith("juart ")
    probe = (
        "import json,sys,juart; from pathlib import Path; "
        "print(json.dumps({'parent':str(Path(juart.__file__).resolve().parent.parent),"
        "'prefix':sys.prefix,'python':sys.version,'version':juart.__version__}))"
    )
    info = json.loads(_require_success(_run([python, "-I", "-c", probe], cwd=root, env=env)))
    parent = _outside_checkout(Path(info["parent"]))
    assert root in parent.parents, (root, parent)
    print("installed-runtime:", json.dumps(info, ensure_ascii=False), flush=True)
    return {"root": root, "python": python, "parent": parent, "env": env}


@pytest.fixture(scope="session", params=("wheel", "sdist", "uv-tool"))
def installed(request, tmp_path_factory):
    kind = request.param
    artifact = _artifact("sdist" if kind == "sdist" else "wheel")
    root = tmp_path_factory.mktemp("installed artifacts") / f"{kind} outside 日本語 space"
    result = _install(artifact, root, tool=kind == "uv-tool")
    result["artifact"] = artifact
    hostile = root / "hostile CWD 한국어 space"
    hostile.mkdir()
    markers = [root / name for name in ("cwd-imported", "site-imported", "pth-executed")]
    attack = f"from pathlib import Path; Path({str(markers[0])!r}).touch(); raise RuntimeError('hostile import')\n"
    (hostile / "juart").mkdir()
    (hostile / "juart" / "__init__.py").write_text(attack, encoding="utf-8")
    (hostile / "arbitrary_helper.py").write_text(attack, encoding="utf-8")
    for name in ("sitecustomize.py", "usercustomize.py"):
        (hostile / name).write_text(attack, encoding="utf-8")
    # The .pth lives in the *real installed* site-packages, not just PYTHONPATH.
    # Its positive control demonstrates that -S, rather than an inert sentinel,
    # is responsible for suppressing it in the actual helper invocation.
    (result["parent"] / "sitecustomize.py").write_text(
        f"from pathlib import Path; Path({str(markers[1])!r}).touch()\n", encoding="utf-8"
    )
    (result["parent"] / "juart_hostile.pth").write_text(
        f"import pathlib; pathlib.Path({str(markers[2])!r}).touch()\n", encoding="utf-8"
    )
    _require_success(_run([result["python"], "-I", "-c", "pass"], cwd=root, env=result["env"]))
    assert markers[1].exists() and markers[2].exists(), "site/.pth control did not execute"
    for marker in markers:
        marker.unlink(missing_ok=True)
    # A second control proves hostile PYTHONPATH/CWD is importable without -I.
    hostile_env = {**result["env"], "PYTHONPATH": str(hostile)}
    control = _run([result["python"], "-S", "-c", "import juart"], cwd=hostile, env=hostile_env)
    assert control.returncode != 0 and markers[0].exists(), control
    for marker in markers:
        marker.unlink(missing_ok=True)
    result.update(cwd=hostile, env=hostile_env, markers=markers)
    return result


def _isolated(installed, code, *args):
    result = _run(
        [installed["python"], "-I", "-S", "-c", code, installed["parent"], *args],
        cwd=installed["cwd"],
        env=installed["env"],
    )
    assert not any(path.exists() for path in installed["markers"]), "startup sentinel executed"
    return result


def test_real_artifact_manifest_and_dependency_free_engine(installed):
    artifact = installed["artifact"]
    if artifact.name.endswith(".whl"):
        with zipfile.ZipFile(artifact) as archive:
            names = archive.namelist()
    else:
        with tarfile.open(artifact, "r:gz") as archive:
            names = archive.getnames()
    for name in (*_MODULES, *_EXAMPLES):
        assert any(item == name or item.endswith("/src/" + name) for item in names), name
    assert not any(name.endswith((".dylib", ".dll", ".so")) for name in names), names
    code = r"""
import importlib, importlib.metadata, importlib.util, json, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
assert sys.flags.isolated and sys.flags.no_site
sys.path.insert(0, str(root))
modules = ["juart._bootstrap", "juart.backends.macos", "juart.backends._macos_worker",
           "juart.backends._macos_usbblaster", "juart.backends._macos_jtag",
           "juart.backends._macos_atlantic"]
origins = {}
for name in modules:
    module = importlib.import_module(name)
    origin = pathlib.Path(module.__file__).resolve()
    assert root in origin.parents, (name, origin, root)
    origins[name] = str(origin)
assert importlib.util.find_spec("intel_jtag_uart") is None
assert "prompt_toolkit" not in sys.modules
assert "site" not in sys.modules and "sitecustomize" not in sys.modules
files = importlib.metadata.distribution("juart-cli").files
assert files and any(str(p) == "juart/backends/_macos_worker.py" for p in files)
requires = importlib.metadata.requires("juart-cli") or []
assert not any("intel" in r.lower() or "pyftdi" in r.lower() or "pyusb" in r.lower() for r in requires)
print(json.dumps({"origins": origins, "requires": requires, "sys_path": sys.path}))
"""
    info = json.loads(_require_success(_isolated(installed, code)))
    for name in (*_MODULES, *_EXAMPLES):
        assert (installed["parent"] / name).is_file(), name
    assert str(_PACKAGE_PARENT) not in info["sys_path"]
    print("installed-origins:", json.dumps(info, ensure_ascii=False), flush=True)


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("JUART_RUN_MACOS_LOADER") != "1",
    reason="explicit native Darwin load-only verification required",
)
def test_installed_child_loads_production_libraries_without_device_calls(installed):
    code = r"""
import ctypes, hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
loads = []
def audit(event, args):
    if event == 'ctypes.dlopen': loads.append(args[0])
    if event.startswith('ctypes.dlsym'): raise AssertionError('native function lookup forbidden')
sys.addaudithook(audit)
from juart.backends import _macos_usbblaster as usb
assert root in pathlib.Path(usb.__file__).resolve().parents
paths = usb.library_paths()
handles = [usb._load_library('ftdi1'), usb._load_library('usb-1.0')]
assert loads == list(paths) and len(handles) == 2
print(json.dumps({'origin':usb.__file__, 'loads':loads, 'hardware':'not accessed',
                 'sha256':[hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in paths]}))
"""
    report = json.loads(_require_success(_isolated(installed, code)))
    assert report["hardware"] == "not accessed"
    print("installed-native-load:", json.dumps(report, ensure_ascii=False), flush=True)


def _helper(installed, module="juart.backends._macos_worker", flags=("-I", "-S")):
    if os.name == "nt":
        pytest.skip(
            "POSIX inherited-fd bootstrap probe; native Windows handle coverage is separate"
        )
    # This descriptor is intentionally not a hardware lease: only close is sent.
    # No discovery/connect/device/context/native function is ever requested.
    with open(os.devnull, "rb") as descriptor:
        command = [
            installed["python"],
            *flags,
            installed["parent"] / "juart/_bootstrap.py",
            module,
            str(descriptor.fileno()),
            "--",
        ]
        frame = json.dumps({"v": 1, "epoch": _EPOCH, "id": 1, "op": "close"}) + "\n"
        result = _run(
            command,
            cwd=installed["cwd"],
            env=installed["env"],
            input=frame,
            pass_fds=(descriptor.fileno(),),
        )
    assert not any(path.exists() for path in installed["markers"]), (
        "helper ran hostile startup code"
    )
    return result


def test_actual_installed_isolated_helper_runs_close_without_hardware(installed):
    result = _helper(installed)
    frames = [json.loads(line) for line in _require_success(result).splitlines()]
    assert len(frames) == 1, frames
    assert (
        frames[0].items()
        >= {
            "v": 1,
            "epoch": _EPOCH,
            "id": 1,
            "event": "terminal",
            "ok": True,
            "accepted": 0,
            "uncertain": False,
        }.items()
    ), frames


def test_installed_bootstrap_protects_descriptor_before_real_worker_exec(installed):
    if os.name == "nt":
        pytest.skip("POSIX descriptor audit; Windows handle coverage is separate")
    code = r"""
import ctypes, json, os, pathlib, runpy, sys
root = pathlib.Path(sys.argv[1])
fd = int(sys.argv[2])
observed = []
def audit(event, args):
    if event in {"ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle"}:
        raise AssertionError("close-only installed worker must not load native code")
    if event == "exec" and pathlib.Path(args[0].co_filename) == root / "juart/backends/_macos_worker.py":
        assert sys.flags.isolated and sys.flags.no_site
        assert not os.get_inheritable(fd), "lease still inheritable at worker exec"
        observed.append(True)
sys.addaudithook(audit)
bootstrap = root / "juart/_bootstrap.py"
sys.argv = [str(bootstrap), "juart.backends._macos_worker", str(fd), "--"]
try:
    runpy.run_path(str(bootstrap), run_name="__main__")
except SystemExit as exc:
    assert exc.code in (None, 0), exc
assert observed == [True], observed
print("descriptor-before-worker-import: non-inheritable", file=sys.stderr)
"""
    frame = json.dumps({"v": 1, "epoch": _EPOCH, "id": 1, "op": "close"}) + "\n"
    with open(os.devnull, "rb") as descriptor:
        result = _run(
            [installed["python"], "-I", "-S", "-c", code, installed["parent"], descriptor.fileno()],
            cwd=installed["cwd"],
            env=installed["env"],
            input=frame,
            pass_fds=(descriptor.fileno(),),
        )
    _require_success(result)
    assert "descriptor-before-worker-import: non-inheritable" in result.stderr
    assert json.loads(result.stdout)["ok"] is True
    assert not any(path.exists() for path in installed["markers"])


def test_actual_installed_bootstrap_rejects_arbitrary_helper(installed):
    result = _helper(installed, module="arbitrary_helper")
    assert result.returncode != 0
    assert "Invalid private isolated helper arguments" in result.stderr, result.stderr


def test_actual_installed_bootstrap_requires_isolated_flag(installed):
    # -S alone still avoids startup sentinels; test the guard's -I requirement.
    result = _helper(installed, flags=("-S",))
    assert result.returncode != 0
    assert "Invalid private isolated helper arguments" in result.stderr, result.stderr


def _broken_wheel(original, destination):
    """Make a valid wheel RECORD while removing the worker from the artifact."""
    with zipfile.ZipFile(original) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    assert _WORKER in members
    del members[_WORKER]
    records = [name for name in members if name.endswith(".dist-info/RECORD")]
    assert len(records) == 1, records
    record = records[0]
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    for name, data in members.items():
        if name != record:
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            writer.writerow((name, "sha256=" + digest, len(data)))
    writer.writerow((record, "", ""))
    members[record] = stream.getvalue().encode()
    destination.parent.mkdir(parents=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return destination


def test_broken_real_wheel_cannot_fall_back_to_checkout(tmp_path):
    wheel = _artifact("wheel")
    root = _outside_checkout(tmp_path / "broken artifact 日本語 space")
    broken = _broken_wheel(wheel, root / "artifact" / wheel.name)
    installation = _install(broken, root / "installation")
    assert not (installation["parent"] / _WORKER).exists()
    # Make the real checkout expressly available through PYTHONPATH; -I must
    # still prevent fallback. This deliberately broken artifact is installed by
    # uv, not a hand-copied package or a monkeypatched runpy endpoint.
    cwd = root / "outside CWD"
    cwd.mkdir()
    installation.update(
        cwd=cwd, markers=[], env={**installation["env"], "PYTHONPATH": str(_PACKAGE_PARENT)}
    )
    result = _helper(installation)
    assert result.returncode != 0, result.stdout
    assert "juart.backends._macos_worker" in result.stderr, result.stderr
    assert "No module named" in result.stderr, result.stderr
    assert '"ok":true' not in result.stdout.replace(" ", "")
