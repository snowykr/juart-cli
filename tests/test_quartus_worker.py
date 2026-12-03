import ctypes
import io
import json

import pytest

from juart.backends import _quartus_worker as worker
from juart.backends.base import Target, TransportError


class Function:
    def __init__(self, implementation):
        self.implementation = implementation
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.implementation(*args)


class Library:
    def __init__(self, system="Linux", target=Target("USB-Blaster [USB-0]", 1, 0)):
        self.target = target
        self.count = 2
        self.error = -6
        self.owner = b"programmer"
        self.read_data = b"A\x00Z"
        self.functions = {
            "open": Function(lambda *args: 1234),
            "read": Function(self.read),
            "write": Function(lambda handle, data, length: self.count),
            "flush": Function(lambda handle: 0),
            "close": Function(lambda handle: None),
            "get_info": Function(self.info),
            "get_error": Function(self.get_error),
        }
        self.exports = {
            worker._SYMBOLS[name][system == "Windows"]: function
            for name, function in self.functions.items()
        }

    def __getitem__(self, name):
        return self.exports[name]

    def read(self, handle, buffer, length):
        data = self.read_data[:length]
        ctypes.memmove(buffer, data, len(data))
        return len(data)

    def info(self, handle, cable, device, instance):
        ctypes.cast(cable, ctypes.POINTER(ctypes.c_char_p))[0] = self.target.cable.encode()
        ctypes.cast(device, ctypes.POINTER(ctypes.c_int))[0] = self.target.device
        ctypes.cast(instance, ctypes.POINTER(ctypes.c_int))[0] = self.target.instance

    def get_error(self, owner):
        ctypes.cast(owner, ctypes.POINTER(ctypes.c_char_p))[0] = self.owner
        return self.error


@pytest.fixture
def native():
    library = Library()
    uart = worker.NativeUART(library, "Linux")
    uart.connect(library.target)
    return uart, library


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_cdecl_signatures_and_native_open_arguments(system):
    library = Library(system)
    uart = worker.NativeUART(library, system)
    assert uart.connect(library.target) == {
        "cable": "USB-Blaster [USB-0]",
        "device": 1,
        "instance": 0,
    }
    assert library.functions["open"].calls == [(b"USB-Blaster [USB-0]", 1, 0, b"juart")]
    assert library.functions["open"].restype is ctypes.c_void_p
    assert library.functions["flush"].restype is ctypes.c_int
    assert library.functions["get_info"].restype is None
    assert library.functions["close"].restype is None


def test_read_uses_returned_count_and_preserves_nul(native):
    uart, library = native
    assert bytes.fromhex(uart.read(32)) == b"A\x00Z"
    library.read_data = b""
    assert uart.read(32) == ""
    library.functions["read"].implementation = lambda *args: -1
    with pytest.raises(TransportError, match="connection broken"):
        uart.read(10)


@pytest.mark.parametrize("count", [0, 1, 2])
def test_write_count_progress_precedes_flush(native, count):
    uart, library = native
    library.count = count
    events = []
    library.functions["flush"].implementation = lambda handle: events.append("flush") or -123
    assert uart.write(b"A\x00", lambda n: events.append(n)) == count
    assert events == ([count, "flush"] if count else [0])
    assert library.functions["write"].calls[-1][1:] == (b"A\x00", 2)


def test_flush_failure_retains_accepted_prefix(native):
    uart, library = native

    def fail(handle):
        raise OSError("flush failed")

    library.functions["flush"].implementation = fail
    progress = []
    with pytest.raises(TransportError) as error:
        uart.write(b"abc", progress.append)
    assert progress == [2]
    assert error.value.accepted == 2
    assert error.value.uncertain


@pytest.mark.parametrize("count", [-1, 10])
def test_write_broken_or_invalid_count_is_uncertain(native, count):
    uart, library = native
    library.count = count
    with pytest.raises(TransportError) as error:
        uart.write(b"abc", lambda count: pytest.fail("invalid count acknowledged"))
    assert error.value.uncertain
    assert not library.functions["flush"].calls


def test_close_idempotent_and_closed_io(native):
    uart, library = native
    uart.close()
    uart.close()
    assert library.functions["close"].calls == [(1234,)]
    with pytest.raises(TransportError) as read_error:
        uart.read(1)
    with pytest.raises(TransportError) as write_error:
        uart.write(b"a", lambda count: None)
    assert read_error.value.code == write_error.value.code == "closed"


def test_get_info_mismatch_releases_handle():
    library = Library()
    uart = worker.NativeUART(library, "Linux")
    with pytest.raises(TransportError) as error:
        uart.connect(Target(library.target.cable, 2, 0))
    assert error.value.code == "target_mismatch"
    assert uart.handle is None
    assert library.functions["close"].calls == [(1234,)]


@pytest.mark.parametrize(
    "number,code",
    [(-1, "server"), (-3, "driver"), (-6, "contention"), (-9, "library"), (-99, "native")],
)
def test_native_open_errors_include_owner_and_guidance(number, code):
    library = Library()
    library.functions["open"].implementation = lambda *args: None
    library.error = number
    uart = worker.NativeUART(library, "Linux")
    with pytest.raises(TransportError) as error:
        uart.connect(library.target)
    assert error.value.code == code
    if number == -6:
        assert "programmer" in str(error.value)


def test_worker_jsonl_accepted_before_completion(monkeypatch, native):
    uart, library = native
    monkeypatch.setattr(worker.NativeUART, "load", lambda root: uart)
    requests = [
        {
            "id": 1,
            "op": "connect",
            "root": "unused",
            "target": {"cable": library.target.cable, "device": 1, "instance": 0},
        },
        {"id": 2, "op": "write", "data": "616263"},
        {"id": 3, "op": "read", "length": 10},
        {"id": 4, "op": "close"},
    ]
    output = io.StringIO()
    worker.serve(io.StringIO("".join(json.dumps(request) + "\n" for request in requests)), output)
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[1] == {"id": 2, "event": "accepted", "accepted": 2}
    assert messages[2] == {"id": 2, "ok": True, "result": 2}
    assert messages[3]["result"] == "41005a"
    assert len(library.functions["close"].calls) == 1


def test_loader_uses_absolute_installation_paths_and_global_client_first(monkeypatch, tmp_path):
    from juart.backends.quartus import Installation

    installation = Installation(
        tmp_path,
        tmp_path / "linux64",
        tmp_path / "linux64/libjtag_client.so",
        tmp_path / "linux64/libjtag_atlantic.so",
        tmp_path / "linux64/jtagconfig",
        "Linux",
    )
    monkeypatch.setattr(worker, "_installation", lambda root: installation)
    library = Library()
    calls = []

    def load(path, **options):
        calls.append((path, options))
        return library

    monkeypatch.setattr(ctypes, "CDLL", load)
    worker.NativeUART.load(str(tmp_path))
    assert [path for path, options in calls] == [
        str(installation.client),
        str(installation.atlantic),
    ]
    assert all(options["mode"] == ctypes.RTLD_GLOBAL for path, options in calls)


def test_loader_reports_architecture_and_dependency_failure(monkeypatch, tmp_path):
    from juart.backends.quartus import Installation

    installation = Installation(
        tmp_path, tmp_path, tmp_path / "client", tmp_path / "atlantic", tmp_path / "config", "Linux"
    )
    monkeypatch.setattr(worker, "_installation", lambda root: installation)

    def fail(*args, **kwargs):
        raise OSError("wrong ELF class")

    monkeypatch.setattr(ctypes, "CDLL", fail)
    with pytest.raises(TransportError, match="architecture") as error:
        worker.NativeUART.load(str(tmp_path))
    assert error.value.code == "library"
