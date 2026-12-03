"""Exercise native leases and IPC, plus a compiled test-only Atlantic ABI on Linux.

The fixtures are deterministic stand-ins, not hardware verification.
"""

import asyncio
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import juart
from juart.backends.base import Target, TransportError

SOURCE = r"""
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>
struct JTAGATLANTIC { std::string cable; int device, instance; std::vector<char> rx; };
JTAGATLANTIC *jtagatlantic_open(const char *c, int d, int i, const char *) {
    return new JTAGATLANTIC{c ? c : "USB-Blaster [fixture]", d, i, {}};
}
int jtagatlantic_read(JTAGATLANTIC *h, char *out, unsigned int size) {
    unsigned int n = std::min(size, static_cast<unsigned int>(h->rx.size()));
    std::copy_n(h->rx.begin(), n, out);
    h->rx.erase(h->rx.begin(), h->rx.begin()+n);
    return n;
}
int jtagatlantic_write(JTAGATLANTIC *h, const char *in, unsigned int size) {
    unsigned int n = std::min(size, 2u);
    h->rx.insert(h->rx.end(), in, in+n);
    return n;
}
int jtagatlantic_flush(JTAGATLANTIC *) {
    const char *delay = std::getenv("JUART_FIXTURE_FLUSH_DELAY_MS");
    if (delay) std::this_thread::sleep_for(std::chrono::milliseconds(std::atoi(delay)));
    return 0;
}
void jtagatlantic_get_info(JTAGATLANTIC *h, const char **c, int *d, int *i) {
    *c=h->cable.c_str(); *d=h->device; *i=h->instance;
}
void jtagatlantic_close(JTAGATLANTIC *h) { delete h; }
int jtagatlantic_get_error(const char **) { return -8; }
"""


@pytest.fixture
def native_root(tmp_path, monkeypatch):
    if sys.platform != "linux" or shutil.which("g++") is None:
        pytest.skip("requires Linux and g++ for the native ABI fixture")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "Quartus installation with spaces"
    libraries = root / "linux64"
    libraries.mkdir(parents=True)
    source = tmp_path / "atlantic.cpp"
    source.write_text(SOURCE)
    subprocess.run(
        [
            "g++",
            "-shared",
            "-fPIC",
            "-std=c++17",
            str(source),
            "-o",
            str(libraries / "libjtag_atlantic.so"),
        ],
        check=True,
        timeout=30,
    )
    client = tmp_path / "client.cpp"
    client.write_text('extern "C" int fixture_client() { return 0; }\n')
    subprocess.run(
        ["g++", "-shared", "-fPIC", str(client), "-o", str(libraries / "libjtag_client.so")],
        check=True,
        timeout=30,
    )
    # Put the vendor-tool fixture in conventional locations used by Quartus distributions.
    for directory in (root / "bin", libraries):
        directory.mkdir(exist_ok=True)
        tool = directory / "jtagconfig"
        tool.write_text(
            "#!/bin/sh\nprintf '1) USB-Blaster [fixture]\\n'\n"
            "if [ \"$1\" != '--listhardware' ]; then\n"
            "printf '  02B050DD  5CEBA4\\n    + Node 0C006E00  JTAG UART #0\\n'\nfi\n"
        )
        tool.chmod(0o755)
    return root


_PROBE = r"""
import asyncio, sys
sys.path.insert(0, sys.argv[1])
from juart._memory_owner import MemoryOwner
from juart.backends import quartus
from juart.backends.base import Target, TransportError
async def discover(*args, **kwargs):
    return '1) USB-Blaster [fixture]\n'
quartus._discover = discover
async def main():
    if sys.argv[3] == 'memory':
        owner = MemoryOwner()
        owner.acquire()
        owner.finish()
    else:
        transport = quartus.QuartusTransport(sys.argv[2])
        try:
            await transport.connect(Target('USB-Blaster [fixture]', 1, 0))
        finally:
            await transport.close()
try:
    asyncio.run(main())
except TransportError as exc:
    if exc.code != 'release':
        raise
    print('blocked', flush=True)
else:
    print('acquired', flush=True)
"""


async def _fresh_probe(package_parent, root, environment, operation):
    process = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-I",
        "-S",
        "-c",
        _PROBE,
        str(package_parent),
        str(root),
        operation,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, stderr.decode("utf-8", "replace")
        return stdout.strip()
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()


async def test_real_connected_uart_excludes_fresh_uart_and_memory_processes(native_root):
    from juart.backends.quartus import QuartusTransport

    package_parent = Path(juart.__file__).resolve().parent.parent
    environment = os.environ.copy()
    transport = QuartusTransport(str(native_root))
    second = QuartusTransport(str(native_root))
    try:
        await transport.connect(Target("USB-Blaster [fixture]", 1, 0))
        with pytest.raises(TransportError) as error:
            await second.connect(Target("USB-Blaster [fixture]", 1, 0))
        assert error.value.code == "release"
        for operation in ("uart", "memory"):
            result = await _fresh_probe(package_parent, native_root, environment, operation)
            assert result == b"blocked"
        assert await transport.write(b"\x00\xff", 1) == 2
        assert await transport.read(8, 1) == b"\x00\xff"
        await transport.close()
        for operation in ("uart", "memory"):
            result = await _fresh_probe(package_parent, native_root, environment, operation)
            assert result == b"acquired"
        await second.connect(Target("USB-Blaster [fixture]", 1, 0))
    finally:
        await second.close()
        await transport.close()


@pytest.mark.skipif(sys.platform not in {"linux", "win32"}, reason="native Windows/Linux lease")
@pytest.mark.parametrize("layout", ["source", "installed"])
async def test_connected_transport_excludes_memory_across_processes_and_package_layouts(
    tmp_path, layout
):
    # Copy the currently imported package, whether tests run against source or an
    # installed wheel. Only the vendor RPC endpoint is replaced; the transport,
    # isolated bootstrap and inherited native OS lease are the production code.
    package_parent = (
        tmp_path / "source" / "src" if layout == "source" else tmp_path / "installed site-packages"
    )
    package = package_parent / "juart"
    shutil.copytree(
        Path(juart.__file__).resolve().parent,
        package,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (package / "backends" / "_quartus_worker.py").write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        " request = json.loads(line)\n"
        " result = request['target'] if request['op'] == 'connect' else None\n"
        " print(json.dumps({'id': request['id'], 'ok': True, 'result': result}), flush=True)\n"
        " if request['op'] == 'close': break\n"
    )
    root = tmp_path / "Quartus fixture"
    directory = root / ("bin64" if sys.platform == "win32" else "linux64")
    directory.mkdir(parents=True)
    names = (
        ("jtag_client.dll", "jtag_atlantic.dll", "jtagconfig.exe")
        if sys.platform == "win32"
        else ("libjtag_client.so", "libjtag_atlantic.so", "jtagconfig")
    )
    for name in names:
        (directory / name).touch()
    environment = os.environ.copy()
    environment["XDG_STATE_HOME"] = str(tmp_path / "state")
    environment["LOCALAPPDATA"] = str(tmp_path / "state")
    script = r"""
import asyncio, sys
sys.path.insert(0, sys.argv[1])
from juart.backends import quartus
from juart.backends.base import Target
async def discover(*args, **kwargs):
    return '1) USB-Blaster [fixture]\n'
quartus._discover = discover
async def main():
    transport = quartus.QuartusTransport(sys.argv[2])
    try:
        await transport.connect(Target('USB-Blaster [fixture]', 1, 0))
        assert transport.info()['connected'] and transport.info()['lease_owned']
        print('connected', flush=True)
        await asyncio.to_thread(sys.stdin.readline)
    finally:
        await transport.close()
    print('disconnected', flush=True)
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-I",
        "-S",
        "-c",
        script,
        str(package_parent),
        str(root),
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        ready = await asyncio.wait_for(process.stdout.readline(), 10)
        assert ready.strip() == b"connected"
        for operation in ("uart", "memory"):
            result = await _fresh_probe(package_parent, root, environment, operation)
            assert result == b"blocked"
        assert not (tmp_path / "state" / "juart" / "memory.json").exists()
        process.stdin.write(b"disconnect\n")
        await process.stdin.drain()
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, stderr.decode("utf-8", "replace")
        assert stdout.strip() == b"disconnected"
        for operation in ("uart", "memory"):
            result = await _fresh_probe(package_parent, root, environment, operation)
            assert result == b"acquired"
        assert not (tmp_path / "state" / "juart" / "memory.json").exists()
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()


@pytest.mark.skipif(sys.platform not in {"linux", "win32"}, reason="native Windows/Linux lease")
async def test_native_discovery_then_worker_reuses_one_lease(tmp_path, monkeypatch):
    from juart._memory_owner import MemoryOwner
    from juart.backends import quartus

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    executable = Path(sys._base_executable)
    installation = quartus.Installation(
        tmp_path,
        executable.parent,
        executable,
        executable,
        executable,
        "Windows" if sys.platform == "win32" else "Linux",
    )
    owner = quartus.QuartusTransport()
    owner._acquire_lease()
    lease = owner._lease
    try:
        for argument in ("--listhardware", "--nodes"):
            output = await quartus._discover(
                installation,
                ["-I", "-S", "-c", "import sys; print(sys.argv[1])", argument],
                8,
                owner=owner,
            )
            assert output.strip() == argument
            assert owner._lease is lease and lease._process.returncode == 0
            assert not lease._spawn_pending and not lease._launch_handles
            with pytest.raises(TransportError, match="lease"):
                MemoryOwner().acquire()
        argv, kwargs = lease.launch_worker(os.environ.copy())
        owner._worker_spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **kwargs,
            )
        )
        await asyncio.shield(owner._worker_spawn)
        owner._adopt_spawn(discovery=False)
        process = owner._process
        output, errors = await asyncio.wait_for(
            process.communicate(b'{"id":7,"op":"read","length":1}\n'), 8
        )
        assert process.returncode == 0, errors.decode("utf-8", "replace")
        assert json.loads(output)["error"]["code"] == "closed"
        assert lease._process is process and owner._lease is lease
        with pytest.raises(TransportError, match="lease"):
            MemoryOwner().acquire()
    finally:
        await owner._stop()
    released = MemoryOwner()
    released.acquire()
    released.finish()


_DISCOVERY_OWNER = r'''
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from juart._memory_owner import _identity
from juart.backends import quartus
child_code = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from juart._memory_owner import _identity
marker = Path(sys.argv[2])
temporary = marker.with_suffix(".tmp")
temporary.write_text(json.dumps(_identity()))
temporary.replace(marker)
time.sleep(60)
"""
async def main():
    executable = Path(sys._base_executable)
    installation = quartus.Installation(
        Path(sys.argv[2]), executable.parent, executable, executable, executable,
        "Windows" if sys.platform == "win32" else "Linux",
    )
    owner = quartus.QuartusTransport()
    discovery = asyncio.create_task(quartus._discover(
        installation, ["-I", "-S", "-c", child_code, sys.argv[1], sys.argv[3]],
        60, owner=owner,
    ))
    while owner._discovery_process is None:
        if discovery.done():
            await discovery
            raise AssertionError("discovery exited before entry")
        await asyncio.sleep(0.01)
    print(json.dumps({"owner": _identity(), "child": _identity(owner._discovery_process.pid)}), flush=True)
    await discovery
asyncio.run(main())
'''


@pytest.mark.skipif(sys.platform not in {"linux", "win32"}, reason="native Windows/Linux lease")
async def test_native_discovery_retains_lease_after_actual_owner_death(tmp_path):
    from juart import _memory_owner as ownership

    package_parent = Path(juart.__file__).resolve().parent.parent
    environment = os.environ.copy()
    environment["XDG_STATE_HOME"] = str(tmp_path / "state")
    environment["LOCALAPPDATA"] = str(tmp_path / "state")
    marker = tmp_path / "native discovery entered.json"
    capture = None
    child = None
    process = None
    previous = ctypes.c_int()
    if sys.platform == "linux":
        # Adopt/reap only this orphaned fixture after its actual owner dies.
        libc = ctypes.CDLL(None, use_errno=True)
        assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
        assert libc.prctl(36, 1, 0, 0, 0) == 0

    def pin(identity):
        if sys.platform == "linux":
            handle = os.pidfd_open(identity["pid"])
            try:
                assert not ownership._pidfd_exited(handle)
                assert ownership._identity(identity["pid"]) == identity
                assert not ownership._pidfd_exited(handle)
            except BaseException:
                os.close(handle)
                raise
        else:
            windows = ownership._windows()
            handle = windows.check(
                windows.api.OpenProcess(0x00100000 | 0x1000 | 1, False, identity["pid"])
            )
            try:
                assert windows._birth(handle) == identity["start"]
                assert windows.api.WaitForSingleObject(handle, 0) == 258
            except BaseException:
                windows.close(handle)
                raise
        return handle

    async def terminate_and_reap():
        nonlocal capture
        if capture is None:
            return
        try:
            if sys.platform == "linux":
                try:
                    signal.pidfd_send_signal(capture, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                async with asyncio.timeout(8):
                    while os.waitpid(child["pid"], os.WNOHANG) == (0, 0):
                        await asyncio.sleep(0.01)
                assert ownership._pidfd_exited(capture)
            else:
                windows = ownership._windows()
                terminate = windows.api.TerminateProcess
                terminate.argtypes = [windows.w.HANDLE, windows.w.UINT]
                terminate.restype = windows.w.BOOL
                windows.check(terminate(capture, 1))
                assert windows.api.WaitForSingleObject(capture, 8000) == 0
        finally:
            if sys.platform == "linux":
                os.close(capture)
            else:
                ownership._windows().close(capture)
            capture = None

    try:
        # Python is the native fake discovery executable, not a shell or module
        # launcher; its inherited lease must survive entry into the actual tool.
        process = await asyncio.create_subprocess_exec(
            sys._base_executable,
            "-I",
            "-S",
            "-c",
            _DISCOVERY_OWNER,
            str(package_parent),
            str(tmp_path),
            str(marker),
            env=environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        line = await asyncio.wait_for(process.stdout.readline(), 10)
        evidence = json.loads(line)
        actual_owner, child = evidence["owner"], evidence["child"]
        assert actual_owner["pid"] == process.pid  # Never kill a venv redirector.
        assert ownership._identity(process.pid) == actual_owner
        capture = pin(child)
        async with asyncio.timeout(8):
            while not marker.exists():
                await asyncio.sleep(0.01)
        assert json.loads(marker.read_text()) == child
        if sys.platform == "linux":
            links = []
            for descriptor in Path(f"/proc/{child['pid']}/fd").iterdir():
                try:
                    links.append(os.readlink(descriptor))
                except FileNotFoundError:
                    pass
            assert str(tmp_path / "state" / "juart" / "memory.json.lock") in links
        # Kill ONLY the retained actual owner root; discovery is still alive.
        process.kill()
        await asyncio.wait_for(process.communicate(), 8)
        assert not ownership._alive(actual_owner) and ownership._alive(child)
        result = await _fresh_probe(package_parent, tmp_path, environment, "memory")
        assert result == b"blocked"
        assert not (tmp_path / "state" / "juart" / "memory.json").exists()
        await terminate_and_reap()
        result = await _fresh_probe(package_parent, tmp_path, environment, "memory")
        assert result == b"acquired"
    finally:
        try:
            if process is not None and process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.communicate(), 8)
            if capture is None and child is None and marker.exists():
                child = json.loads(marker.read_text())
                capture = pin(child)
            await terminate_and_reap()
        finally:
            if sys.platform == "linux":
                assert libc.prctl(36, previous.value, 0, 0, 0) == 0


async def test_real_native_symbols_short_write_binary_read_and_reopen(native_root):
    from juart.backends.quartus import QuartusTransport

    transport = QuartusTransport(str(native_root))
    try:
        await transport.connect(Target("USB-Blaster [fixture]", 1, 0))
        assert await transport.write(b"\x00\xffA", 1.0) == 2
        assert await transport.read(64, 1.0) == b"\x00\xff"
        assert await transport.read(64, 1.0) == b""
        assert await transport.write(b"A", 1.0) == 1
        assert await transport.read(64, 1.0) == b"A"
        await transport.close()
        await transport.close()
        await transport.connect(Target("USB-Blaster [fixture]", 1, 0))
        assert await transport.read(64, 1.0) == b""
    finally:
        await transport.close()


async def test_real_flush_timeout_preserves_acceptance(native_root, monkeypatch):
    from juart.backends.quartus import QuartusTransport

    monkeypatch.setenv("JUART_FIXTURE_FLUSH_DELAY_MS", "5000")
    transport = QuartusTransport(str(native_root), operation_timeout=1.0)
    try:
        await transport.connect(Target("USB-Blaster [fixture]", 1, 0))
        with pytest.raises(TransportError) as error:
            await transport.write(b"ABC", 0.1)
        assert error.value.accepted == 2
        assert error.value.uncertain
    finally:
        await transport.close()


async def test_native_session_direct_buffer_hex_and_real_log(native_root, tmp_path):
    import json

    from juart.backends.quartus import QuartusTransport
    from juart.logging import JsonLogger
    from juart.session import Session

    logger = JsonLogger()
    received = bytearray()
    session = Session(
        QuartusTransport(str(native_root)),
        Target("USB-Blaster [fixture]", 1, 0),
        logger=logger,
        on_rx=received.extend,
    )
    log_path = tmp_path / "communication with spaces.jsonl"
    try:
        assert (await session.execute(f'log start "{log_path}"')).ok
        await session.connect()
        assert session.state == "CONNECTED", session.last_error
        await session.key("a")
        await session.wait_idle()
        assert (await session.execute("buffer")).ok
        await session.paste("bc")
        await session.key("enter")
        await session.wait_idle()
        assert session.buffer == ""
        assert (await session.execute("hex 00 ff")).ok
        await session.wait_idle()
        async with asyncio.timeout(3):
            while len(received) < 5:
                await asyncio.sleep(0.01)
        assert bytes(received) == b"abc\x00\xff"
        await session.disconnect()
        assert session.state == "DISCONNECTED"
        assert (await session.execute("log stop")).ok
        records = [json.loads(line) for line in log_path.read_text().splitlines()]
        assert b"".join(bytes.fromhex(r["data"]) for r in records if r["event"] == "tx") == bytes(
            received
        )
        assert b"".join(bytes.fromhex(r["data"]) for r in records if r["event"] == "rx") == bytes(
            received
        )
        results = [r for r in records if r["event"] == "send_result"]
        assert [r["accepted"] for r in results] == [1, 2, 2]
        assert all(not r["uncertain"] for r in results)
        assert all("hex" not in line and "log start" not in line for line in session.history)
    finally:
        await session.shutdown()
