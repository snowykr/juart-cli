"""Exercise real ctypes/IPC against a compiled test-only Atlantic ABI on Linux.

The fixture implements a deterministic loopback, not hardware verification.
"""

import shutil
import subprocess
import sys

import pytest

from juart.backends.base import Target, TransportError

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("g++") is None,
    reason="requires Linux and g++ for the native ABI fixture",
)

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
def native_root(tmp_path):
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
    import asyncio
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
