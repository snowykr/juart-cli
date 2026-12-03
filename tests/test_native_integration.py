"""Exercise native leases and IPC, plus a compiled test-only Atlantic ABI on Linux.

The fixtures are deterministic stand-ins, not hardware verification.
"""

import asyncio
import os
import shutil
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
