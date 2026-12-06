# Copyright 2021 Tom Verbeure
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this
# software and associated documentation files (the "Software"), to deal in the Software
# without restriction, including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software, and to permit
# persons to whom the Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or
# substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR
# PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE
# FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
# OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.

"""First-party source-port wire tests: fake native functions only, never USB.

Adapted from authored fork 8829025caa5b7f2a8fdde598bc311479d48296cd:
tests/test_usbblaster.py, tests/test_jtag.py, tests/test_atlantic_protocol.py.
The independent TAP decoder and queued SLD vectors are retained from those tests.
"""

import ctypes
import hashlib
import os
import runpy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from juart.backends import _macos_atlantic as atlantic
from juart.backends import _macos_jtag as jtag
from juart.backends import _macos_usbblaster as usb


@pytest.fixture(autouse=True)
def forbid_native_load(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unit tests must not load native libraries")

    monkeypatch.setattr(ctypes, "CDLL", forbidden)
    for variable in usb.LIBRARY_VARIABLES:
        monkeypatch.delenv(variable, raising=False)


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


class FakeFtdi:
    """Authored fake context/list ABI; all native traffic remains in Python."""

    def __init__(self, devices=None):
        self.devices = (
            devices if devices is not None else [(11, 0x6001, b"USB-Blaster", b"FIRST", 1, 2)]
        )
        self.prefix = usb._ContextPrefix()
        self.nodes = []
        self.events = []
        self.writes = bytearray()
        self.write_plan = []
        self.read_plan = []
        self.io_calls = []
        self.error = b"device disconnected"
        self.fail_operation = None
        self.open_result = 0
        self.tick = lambda: None
        self.ftdi_new = MagicMock(return_value=ctypes.addressof(self.prefix))
        self.ftdi_free = MagicMock(side_effect=lambda ctx: self.events.append("free"))
        self.ftdi_usb_close = MagicMock(side_effect=self.close)
        self.ftdi_get_error_string = MagicMock(side_effect=lambda ctx: self.error)
        self.ftdi_usb_open_dev = MagicMock(side_effect=self.open)
        for operation in (
            "ftdi_usb_reset",
            "ftdi_set_latency_timer",
            "ftdi_disable_bitbang",
            "ftdi_usb_purge_buffers",
        ):
            setattr(self, operation, MagicMock(side_effect=self.configure(operation)))

    def configure(self, name):
        def operation(*args):
            self.events.append(name)
            self.tick()
            return -1 if self.fail_operation == name else 0

        return operation

    def open(self, ctx, device):
        self.events.append(("open", device))
        if self.open_result == 0:
            self.prefix.usb_dev = device
        return self.open_result

    def close(self, ctx):
        self.events.append("close")
        self.prefix.usb_dev = None
        return 0

    def ftdi_usb_find_all(self, ctx, output, vid, pid):
        assert vid == 0x09FB
        self.tick()
        matches = [item for item in self.devices if item[1] == pid]
        nodes = [usb._DeviceList() for item in matches]
        for index, item in enumerate(matches):
            nodes[index].dev = item[0]
            if index + 1 < len(nodes):
                nodes[index].next = ctypes.pointer(nodes[index + 1])
        self.nodes.extend(nodes)
        pointer = ctypes.cast(output, ctypes.POINTER(ctypes.POINTER(usb._DeviceList)))
        pointer[0] = ctypes.pointer(nodes[0]) if nodes else ctypes.POINTER(usb._DeviceList)()
        return len(nodes)

    def ftdi_list_free(self, output):
        self.events.append("list_free")

    def ftdi_usb_get_strings(self, ctx, dev, manufacturer, ml, description, dl, serial, sl):
        item = next(item for item in self.devices if item[0] == dev)
        manufacturer.value = b"Intel"
        description.value = item[2]
        serial.value = item[3]
        return 0

    def libusb_get_bus_number(self, dev):
        return next(item[4] for item in self.devices if item[0] == dev)

    def libusb_get_device_address(self, dev):
        return next(item[5] for item in self.devices if item[0] == dev)

    def ftdi_write_data(self, ctx, buffer, size):
        self.io_calls.append(("write", size, self.prefix.usb_write_timeout))
        self.tick()
        count = min(size, self.write_plan.pop(0)) if self.write_plan else size
        if count > 0:
            self.writes.extend(bytes(buffer[:count]))
        return count

    def ftdi_read_data(self, ctx, buffer, size):
        self.io_calls.append(("read", size, self.prefix.usb_read_timeout))
        self.tick()
        item = self.read_plan.pop(0) if self.read_plan else 0
        if isinstance(item, int):
            return item
        part = item[:size]
        if len(item) > size:
            self.read_plan.insert(0, item[size:])
        buffer[: len(part)] = part
        return len(part)


def descriptor_of(device):
    _, pid, description, serial, bus, address = device
    return usb.CableDescriptor(pid, bus, address, description.decode(), serial.decode())


# The descriptor of the default FakeFtdi cable.
FIRST = usb.CableDescriptor(0x6001, 1, 2, "USB-Blaster", "FIRST")


@pytest.fixture
def open_cable(monkeypatch):
    cables = []

    def connect(fake=None, index=0, *, lock=False, **kwargs):
        fake = fake or FakeFtdi()
        with monkeypatch.context() as patch:
            patch.setattr(usb, "_libraries", lambda: (fake, fake))
            if not lock:
                patch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
            cable = usb.UsbBlaster(_resolved=descriptor_of(fake.devices[index]), **kwargs)
        cables.append(cable)
        return cable, fake

    yield connect
    for cable in cables:
        cable.close()


def test_module_import_is_native_free():
    # Do not reload package modules: workers may retain their exception classes.
    for module in (usb, jtag, atlantic):
        runpy.run_path(module.__file__)


@pytest.mark.parametrize("machine,prefix", [("arm64", "/opt/homebrew"), ("x86_64", "/usr/local")])
def test_absolute_architecture_specific_loader(monkeypatch, machine, prefix):
    monkeypatch.setattr(usb.platform, "machine", lambda: machine)
    seen = []
    monkeypatch.setattr(usb.os.path, "isfile", lambda path: seen.append(path) or True)
    loaded = []
    handles = [object(), object()]

    def load(path):
        loaded.append(path)
        return handles[len(loaded) - 1]

    monkeypatch.setattr(ctypes, "CDLL", load)
    expected = (
        prefix + "/opt/libftdi/lib/libftdi1.dylib",
        prefix + "/opt/libusb/lib/libusb-1.0.dylib",
    )
    assert usb.library_paths() == expected
    assert not loaded
    assert usb._load_library("ftdi1") is handles[0]
    assert usb._load_library("usb-1.0") is handles[1]
    assert loaded == list(expected)
    assert set(seen) == set(expected)


@pytest.mark.parametrize(
    "overrides",
    [
        {"JUART_LIBFTDI": "/opt/local/lib/libftdi1.dylib"},
        {"JUART_LIBUSB": "/nix/store/x-libusb/lib/libusb-1.0.dylib"},
        {"JUART_LIBFTDI": "/custom/libftdi1.2.dylib", "JUART_LIBUSB": "/custom/libusb.dylib"},
        {"JUART_LIBFTDI": "", "JUART_LIBUSB": ""},
    ],
)
def test_environment_variables_replace_the_default_library_paths(monkeypatch, overrides):
    monkeypatch.setattr(usb.platform, "machine", lambda: "arm64")
    for variable, value in overrides.items():
        monkeypatch.setenv(variable, value)
    seen = []
    monkeypatch.setattr(usb.os.path, "isfile", lambda path: seen.append(path) or True)
    loaded = []
    monkeypatch.setattr(ctypes, "CDLL", lambda path: loaded.append(path) or object())
    expected = (
        overrides.get("JUART_LIBFTDI") or "/opt/homebrew/opt/libftdi/lib/libftdi1.dylib",
        overrides.get("JUART_LIBUSB") or "/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib",
    )
    # File-only preflight: the same paths are loaded later, in the worker only.
    assert usb.library_paths() == expected
    assert seen == list(expected) and not loaded
    usb._load_library("ftdi1")
    usb._load_library("usb-1.0")
    assert loaded == list(expected)


@pytest.mark.parametrize("variable", ["JUART_LIBFTDI", "JUART_LIBUSB"])
@pytest.mark.parametrize("value", ["libftdi1.dylib", "./lib/libusb-1.0.dylib", "~/lib/x.dylib"])
def test_relative_library_override_is_rejected_without_file_access(monkeypatch, variable, value):
    monkeypatch.setattr(usb.platform, "machine", lambda: "arm64")
    monkeypatch.setenv(variable, value)
    monkeypatch.setattr(usb.os.path, "isfile", lambda path: path.startswith("/opt/homebrew/"))
    with pytest.raises(usb.CableError) as raised:
        usb.library_paths()
    assert str(raised.value) == (
        "{} must be an absolute path to the library file, not {!r}".format(variable, value)
    )
    assert raised.value.category == "library"
    with pytest.raises(usb.CableError, match="must be an absolute path"):
        usb._load_library("ftdi1")


def test_missing_library_message_names_the_override_variables(monkeypatch):
    monkeypatch.setattr(usb.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("JUART_LIBUSB", "/elsewhere/libusb-1.0.dylib")
    monkeypatch.setattr(usb.os.path, "isfile", lambda path: path.startswith("/usr/local/"))
    with pytest.raises(usb.CableError) as raised:
        usb.library_paths()
    assert str(raised.value) == (
        "Missing native library /elsewhere/libusb-1.0.dylib; run brew install libftdi libusb "
        "with Homebrew matching the Python architecture (x86_64), or set JUART_LIBFTDI and "
        "JUART_LIBUSB to the absolute paths of the two libraries"
    )


@pytest.mark.parametrize("machine", ["aarch64", "i386", "AMD64", "unknown"])
def test_loader_rejects_unsupported_architecture_without_loading(monkeypatch, machine):
    monkeypatch.setattr(usb.platform, "machine", lambda: machine)
    with pytest.raises(usb.CableError, match="64-bit"):
        usb.library_paths()


@pytest.mark.parametrize("missing", ["libftdi1.dylib", "libusb-1.0.dylib"])
def test_missing_library_fails_file_preflight_without_loading(monkeypatch, missing):
    monkeypatch.setattr(usb.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(usb.os.path, "isfile", lambda path: not path.endswith(missing))
    with pytest.raises(usb.CableError, match="brew install libftdi libusb") as raised:
        usb.library_paths()
    assert raised.value.category == "library"
    assert str(raised.value).startswith("Missing native library /opt/homebrew/")


def test_loader_dependency_or_wrong_slice_error_has_actionable_diagnostic(monkeypatch):
    monkeypatch.setattr(usb, "library_paths", lambda: ("/ftdi", "/usb"))

    def load(path):
        raise OSError("incompatible architecture / missing dependency")

    monkeypatch.setattr(ctypes, "CDLL", load)
    with pytest.raises(usb.CableError, match="Python/Homebrew") as raised:
        usb._load_library("ftdi1")
    assert raised.value.code == -4 and raised.value.category == "library"
    assert str(raised.value).startswith("Cannot load /ftdi: ")
    assert isinstance(raised.value.__cause__, OSError)


def test_both_libraries_are_retained_with_exact_typed_abi(monkeypatch):
    ftdi, libusb = MagicMock(), MagicMock()
    ftdi.ftdi_get_library_version.return_value = SimpleNamespace(major=1)
    loader = MagicMock(side_effect=[ftdi, libusb])
    monkeypatch.setattr(usb, "_load_library", loader)
    assert usb._libraries() == (ftdi, libusb)
    assert loader.call_args_list[0].args == ("ftdi1",)
    assert loader.call_args_list[1].args == ("usb-1.0",)
    assert ftdi.ftdi_new.restype is ctypes.c_void_p
    assert ftdi.ftdi_free.restype is None
    assert ftdi.ftdi_usb_open_dev.argtypes == [ctypes.c_void_p, ctypes.c_void_p]
    assert ftdi.ftdi_set_latency_timer.argtypes == [ctypes.c_void_p, ctypes.c_ubyte]
    assert ftdi.ftdi_write_data.argtypes == [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_int,
    ]
    assert ftdi.ftdi_read_data.argtypes == ftdi.ftdi_write_data.argtypes
    assert ftdi.ftdi_get_library_version.restype is usb._Version
    assert libusb.libusb_get_bus_number.restype is ctypes.c_ubyte
    assert libusb.libusb_get_device_address.argtypes == [ctypes.c_void_p]


def test_unknown_abi_is_rejected_before_context_access(monkeypatch):
    ftdi = MagicMock()
    ftdi.ftdi_get_library_version.return_value = SimpleNamespace(major=2)
    monkeypatch.setattr(usb, "_load_library", MagicMock(side_effect=[ftdi, MagicMock()]))
    with pytest.raises(usb.CableError, match="ABI"):
        usb._libraries()
    ftdi.ftdi_new.assert_not_called()


def test_partial_zero_and_one_byte_read_ahead_io(open_cable):
    cable, fake = open_cable()
    fake.write_plan = [1, 0, 2]
    fake.read_plan = [b"a", 0, b"bc", b"de"]
    assert cable.exchange(b"hello", 5) == b"abcde"
    assert fake.writes == b"hello"
    assert all(size == 1 for kind, size, _ in fake.io_calls if kind == "read")
    assert all(1 <= timeout <= 100 for _, _, timeout in fake.io_calls)
    assert cable._ftdi is fake and cable._usb is fake


def test_large_command_writes_are_bounded_and_exact(open_cable):
    cable, fake = open_cable()
    data = b"x" * 10000
    assert cable.exchange(data, 0) == b""
    assert bytes(fake.writes) == data
    assert [size for _, size, _ in fake.io_calls] == [4096, 4096, 1808]


def test_empty_exchange_issues_no_io(open_cable):
    cable, fake = open_cable()
    assert cable.exchange(b"", 0) == b""
    assert not fake.io_calls


def use_clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(usb.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(usb.time, "sleep", clock.sleep)
    return clock


def test_shared_two_second_budget_cannot_be_renewed_between_write_and_read(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.4)
    fake.write_plan = [1, 1]
    fake.read_plan = [b"a", b"b", b"c", b"d"]
    with pytest.raises(usb.CableError, match="timed out"):
        cable.exchange(b"xy", 4)
    assert bytes(fake.writes) == b"xy"
    assert clock.now <= 2.4
    assert not cable._opened
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()


def test_trickling_single_byte_reads_share_the_exchange_budget(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.08)
    fake.read_plan = [b"a"] * 100
    with pytest.raises(usb.CableError, match="timed out"):
        cable.exchange(b"", 100)
    assert clock.now < 2.1
    assert len(fake.io_calls) < 100
    assert all(size == 1 for _, size, _ in fake.io_calls)
    assert not cable._opened


def test_outer_deadline_is_shared_across_multiple_exchanges(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    cable.set_deadline(0.025)
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.01)
    assert cable.exchange(b"a", 0) == b""
    assert cable.exchange(b"b", 0) == b""
    with pytest.raises(usb.CableError, match="timed out"):
        cable.exchange(b"c", 0)
    assert [timeout for _, _, timeout in fake.io_calls] == [25, 15, 5]
    assert not cable._opened


def test_submillisecond_budget_does_not_round_up_into_native_call(monkeypatch, open_cable):
    cable, fake = open_cable()
    use_clock(monkeypatch)
    cable.set_deadline(0.0005)
    with pytest.raises(usb.CableError, match="timed out"):
        cable.exchange(b"a", 0)
    assert not fake.io_calls
    assert not cable._opened


def test_zero_progress_write_timeout_fail_closes(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    fake.write_plan = [0] * 100
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.01)
    cable.set_deadline(0.035)
    with pytest.raises(usb.CableError, match="timed out") as raised:
        cable.exchange(b"a", 0)
    assert raised.value.category == "timeout"
    assert not fake.writes
    assert not cable._opened
    with pytest.raises(usb.CableError, match="closed"):
        cable.exchange(b"", 0)


@pytest.mark.parametrize("reading,returned", [(True, -1), (False, -1), (True, 2), (False, 2)])
def test_native_error_or_impossible_count_fail_closes(open_cable, reading, returned):
    cable, fake = open_cable()
    if reading:
        fake.read_plan = [returned]
    else:
        fake.ftdi_write_data = lambda *args: returned
    with pytest.raises(usb.CableError) as raised:
        cable.exchange(b"" if reading else b"a", 1 if reading else 0)
    assert raised.value.code == -4
    # A failed transfer is a broken link; an impossible count is a driver fault.
    assert raised.value.category == ("connection" if returned < 0 else None)
    assert "Errno" not in str(raised.value)
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()


@pytest.mark.parametrize("deadline", [True, "1", float("nan"), float("inf")])
def test_invalid_deadline_rejected_without_disturbing_live_cable(open_cable, deadline):
    cable, fake = open_cable()
    with pytest.raises(ValueError):
        cable.set_deadline(deadline)
    assert cable._deadline is None
    assert cable._opened
    assert not fake.io_calls


@pytest.mark.parametrize(
    "commands,count,error",
    [(bytearray(b"a"), 0, TypeError), (b"", -1, ValueError), (b"", True, ValueError)],
)
def test_argument_errors_do_not_close_live_connection(open_cable, commands, count, error):
    cable, fake = open_cable()
    with pytest.raises(error):
        cable.exchange(commands, count)
    assert cable._opened
    fake.ftdi_usb_close.assert_not_called()


def test_enumeration_only_returns_values_and_frees_lists_before_context(monkeypatch):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    descriptors = usb.enumerate_cables()
    assert descriptors == [usb.CableDescriptor(0x6001, 1, 2, "USB-Blaster", "FIRST")]
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_usb_reset.assert_not_called()
    fake.ftdi_usb_close.assert_not_called()
    fake.ftdi_free.assert_called_once()
    assert fake.events.index("list_free") < fake.events.index("free")


def test_enumeration_outer_expiry_frees_context_and_lists_without_open(monkeypatch):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    clock = use_clock(monkeypatch)
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.02)
    with pytest.raises(usb.CableError, match="timed out"):
        usb.enumerate_cables(deadline=0.01)
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_free.assert_called_once()
    assert fake.events.index("list_free") < fake.events.index("free")


@pytest.mark.parametrize(
    "operation",
    ["ftdi_usb_reset", "ftdi_set_latency_timer", "ftdi_disable_bitbang", "ftdi_usb_purge_buffers"],
)
def test_configuration_failure_closes_then_frees(monkeypatch, operation):
    fake = FakeFtdi()
    fake.fail_operation = operation
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    with pytest.raises(usb.CableError):
        usb.UsbBlaster(_resolved=FIRST)
    assert fake.events.index("close") < fake.events.index("free")
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()


def test_null_context_never_freed(monkeypatch):
    fake = FakeFtdi()
    fake.ftdi_new.return_value = None
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    with pytest.raises(usb.CableError, match="allocate"):
        usb.UsbBlaster(_resolved=FIRST)
    fake.ftdi_free.assert_not_called()


@pytest.mark.parametrize(
    "operation",
    ["ftdi_usb_reset", "ftdi_set_latency_timer", "ftdi_disable_bitbang", "ftdi_usb_purge_buffers"],
)
def test_configuration_control_timeout_fields_follow_outer_budget(monkeypatch, operation):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    clock = use_clock(monkeypatch)
    seen = []

    def configure(*args):
        seen.append((fake.prefix.usb_read_timeout, fake.prefix.usb_write_timeout))
        clock.now += 0.001
        return 0

    getattr(fake, operation).side_effect = configure
    cable = usb.UsbBlaster(_resolved=FIRST, deadline=0.025)
    try:
        assert seen == [(25, 25)]
    finally:
        cable.close()


@pytest.mark.parametrize("cleanup", ["list", "context"])
def test_enumeration_cannot_report_success_after_cleanup_exhausts_deadline(monkeypatch, cleanup):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    clock = use_clock(monkeypatch)
    original = fake.ftdi_list_free if cleanup == "list" else fake.ftdi_free

    def finish(*args):
        original(*args)
        clock.now = 0.06

    if cleanup == "list":
        fake.ftdi_list_free = finish
    else:
        fake.ftdi_free = MagicMock(side_effect=finish)
    with pytest.raises(usb.CableError, match="timed out"):
        usb.enumerate_cables(deadline=0.05)
    fake.ftdi_free.assert_called_once()
    fake.ftdi_usb_open_dev.assert_not_called()


@pytest.mark.parametrize("failure", ["deadline", "exception"])
def test_constructor_final_list_cleanup_failure_releases_open_cable(monkeypatch, failure):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    clock = use_clock(monkeypatch)

    def cleanup(*args):
        if failure == "exception":
            raise RuntimeError("list cleanup failed")
        clock.now = 0.06

    fake.ftdi_list_free = cleanup
    error = RuntimeError if failure == "exception" else usb.CableError
    with pytest.raises(error):
        usb.UsbBlaster(_resolved=FIRST, deadline=0.05)
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()


def test_configuration_deadline_overrun_fail_closes_after_native_return(monkeypatch):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    clock = use_clock(monkeypatch)
    fake.ftdi_usb_reset.side_effect = lambda *args: setattr(clock, "now", 1.0) or 0
    with pytest.raises(usb.CableError, match="timed out"):
        usb.UsbBlaster(_resolved=FIRST, deadline=0.05)
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()
    fake.ftdi_set_latency_timer.assert_not_called()


def test_native_claim_failure_is_busy_and_does_not_leak(monkeypatch):
    fake = FakeFtdi()
    fake.open_result = -5
    fake.error = b"unable to claim usb device"
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
    with pytest.raises(usb.CableError) as raised:
        usb.UsbBlaster(_resolved=FIRST)
    assert raised.value.code == -6
    assert str(raised.value) == "Cannot open cable: unable to claim usb device"
    fake.ftdi_free.assert_called_once()


def test_close_is_idempotent_even_after_native_close_raises(open_cable):
    cable, fake = open_cable()
    fake.ftdi_usb_close.side_effect = RuntimeError("close failed")
    with pytest.raises(RuntimeError, match="close failed"):
        cable.close()
    cable.close()
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()
    assert not cable._opened


def test_selected_cable_is_opened_among_several_with_a_canonical_utf8_name(open_cable):
    fake = FakeFtdi(
        [(11, 0x6001, b"USB-Blaster", b"A", 1, 2), (12, 0x6002, "Bláster".encode(), b"B", 1, 3)]
    )
    cable, _ = open_cable(fake, 1)
    assert cable.descriptor == usb.CableDescriptor(0x6002, 1, 3, "Bláster", "B")
    assert cable.cable_name == "USB-Blaster [09fb:6002 serial=B usb=001:003]"
    assert [event for event in fake.events if event[0] == "open"] == [("open", 12)]
    assert FIRST._replace(serial="").cable_name == "USB-Blaster [09fb:6001 usb=001:002]"


@pytest.mark.parametrize("changes", [{"address": 3}, {"bus": 2}, {"pid": 0x6002}])
def test_stale_identity_is_never_retargeted_to_another_cable(monkeypatch, changes):
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    with pytest.raises(usb.CableError, match="disappeared before open") as raised:
        usb.UsbBlaster(_resolved=FIRST._replace(**changes))
    assert raised.value.code == -4
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_free.assert_called_once()


def test_unreadable_current_strings_keep_the_selected_metadata(open_cable, monkeypatch):
    # Strings are unavailable while another process holds the cable.
    fake = FakeFtdi([(11, 0x6001, b"", b"", 1, 2)])
    with monkeypatch.context() as patch:
        patch.setattr(usb, "_libraries", lambda: (fake, fake))
        patch.setattr(usb.UsbBlaster, "_acquire_lock", lambda *args: None)
        cable = usb.UsbBlaster(_resolved=FIRST)
    try:
        assert cable.descriptor == FIRST
        assert cable.cable_name == "USB-Blaster [09fb:6001 serial=FIRST usb=001:002]"
    finally:
        cable.close()


@pytest.mark.parametrize("pid", [0x6010, 0x6810])
def test_usb_blaster_ii_is_never_opened(monkeypatch, pid):
    fake = FakeFtdi([(11, pid, b"USB-Blaster II", b"II", 1, 2)])
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    with pytest.raises(usb.CableError, match="Only USB-Blaster I") as raised:
        usb.UsbBlaster(_resolved=descriptor_of(fake.devices[0]))
    assert raised.value.code == -3
    fake.ftdi_new.assert_not_called()
    fake.ftdi_usb_open_dev.assert_not_called()


def test_removed_selection_and_context_manager_interfaces_are_gone():
    # Callers pass a descriptor from enumerate_cables and close explicitly.
    assert not hasattr(usb, "resolve_cable")
    assert not hasattr(usb.UsbBlaster, "__enter__") and not hasattr(usb.UsbBlaster, "__exit__")
    assert not hasattr(atlantic, "discover_nodes")
    with pytest.raises(TypeError):
        usb.UsbBlaster()
    with pytest.raises(TypeError):
        usb.UsbBlaster("USB-Blaster", _resolved=FIRST)


def test_private_resolved_descriptor_revalidates_serial_before_native_open(monkeypatch):
    expected = usb.CableDescriptor(0x6001, 1, 2, "USB-Blaster", "OLD")
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    with pytest.raises(usb.CableError) as raised:
        usb.UsbBlaster(_resolved=expected)
    assert raised.value.code == -4
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_free.assert_called_once()


@pytest.mark.skipif(os.name != "posix", reason="source cable flock is POSIX-only")
def test_source_lock_key_serial_independence_and_persistent_inode(
    monkeypatch, tmp_path, open_cable
):
    import fcntl

    monkeypatch.setattr(usb.tempfile, "gettempdir", lambda: str(tmp_path))
    cable, fake = open_cable(lock=True)
    digest = hashlib.sha256(b"09fb:6001:001:002").hexdigest()
    path = tmp_path / ("intel-jtag-uart-{}".format(os.getuid())) / (digest + ".lock")
    inode = path.stat().st_ino
    assert not os.get_inheritable(cable._lock_fd)
    # A source-compatible consumer uses only the cable lock, no juart lease.
    with path.open("r+") as contender:
        with pytest.raises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    changed = FakeFtdi([(11, 0x6001, b"USB-Blaster", b"DIFFERENT", 1, 2)])
    with pytest.raises(usb.CableError) as raised:
        open_cable(changed, lock=True)
    assert raised.value.code == -6
    changed.ftdi_usb_open_dev.assert_not_called()
    cable.close()
    assert path.stat().st_ino == inode
    replacement, _ = open_cable(changed, lock=True)
    assert path.stat().st_ino == inode
    replacement.close()
    with path.open("r+") as contender:
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fake.ftdi_free.assert_called_once()


@pytest.mark.skipif(os.name != "posix", reason="source cable flock is POSIX-only")
@pytest.mark.parametrize("unsafe", ["directory", "symlink", "permissions", "hardlink"])
def test_unsafe_lock_path_fails_before_native_open(monkeypatch, tmp_path, unsafe):
    monkeypatch.setattr(usb.tempfile, "gettempdir", lambda: str(tmp_path))
    directory = tmp_path / ("intel-jtag-uart-{}".format(os.getuid()))
    directory.mkdir(mode=0o700)
    digest = hashlib.sha256(b"09fb:6001:001:002").hexdigest()
    path = directory / (digest + ".lock")
    if unsafe == "directory":
        directory.chmod(0o777)
    elif unsafe == "symlink":
        path.symlink_to(tmp_path / "elsewhere")
    elif unsafe == "permissions":
        path.touch(mode=0o666)
        path.chmod(0o666)
    else:
        other = tmp_path / "other"
        other.touch(mode=0o600)
        os.link(other, path)
    fake = FakeFtdi()
    monkeypatch.setattr(usb, "_libraries", lambda: (fake, fake))
    with pytest.raises(usb.CableError) as raised:
        usb.UsbBlaster(_resolved=FIRST)
    assert raised.value.code == -6
    fake.ftdi_usb_open_dev.assert_not_called()
    fake.ftdi_free.assert_called_once()


class TapTransport:
    """Authored independent TAP state machine and USB-Blaster decoder."""

    TRANSITIONS = {
        "reset": ("idle", "reset"),
        "idle": ("idle", "select_dr"),
        "select_dr": ("capture_dr", "select_ir"),
        "capture_dr": ("shift_dr", "exit1_dr"),
        "shift_dr": ("shift_dr", "exit1_dr"),
        "exit1_dr": ("pause_dr", "update_dr"),
        "pause_dr": ("pause_dr", "exit2_dr"),
        "exit2_dr": ("shift_dr", "update_dr"),
        "update_dr": ("idle", "select_dr"),
        "select_ir": ("capture_ir", "reset"),
        "capture_ir": ("shift_ir", "exit1_ir"),
        "shift_ir": ("shift_ir", "exit1_ir"),
        "exit1_ir": ("pause_ir", "update_ir"),
        "pause_ir": ("pause_ir", "exit2_ir"),
        "exit2_ir": ("shift_ir", "update_ir"),
        "update_ir": ("idle", "select_dr"),
    }

    def __init__(self, ids=None, lengths=None, captures=None):
        self.ids = [0x02B050DD] if ids is None else ids
        self.lengths = [10] * len(self.ids) if lengths is None else lengths
        self.captures = [1] * len(self.ids) if captures is None else captures
        self.instructions = [None] * len(self.ids)
        self.data = {}
        self.state = "reset"
        self.tck = 0
        self.tms = 1
        self.register = []
        self.scans = []
        self.current = None
        self.calls = []
        self.edges = []
        self.byte_headers = []
        self.deadlines = []
        self.released = False

    def set_deadline(self, deadline):
        self.deadlines.append(deadline)

    @staticmethod
    def unpack(value, width):
        return [(value >> index) & 1 for index in range(width)]

    @staticmethod
    def pack(bits):
        return sum(bit << index for index, bit in enumerate(bits))

    def clock(self, tms, tdi):
        old = self.state
        sample = self.register[0] if self.register else tdi
        if old in ("shift_ir", "shift_dr"):
            if self.register:
                self.register = self.register[1:] + [tdi]
            self.current["in"].append(tdi)
            self.current["out"].append(sample)
            self.current["tms"].append(tms)
        elif old in ("capture_ir", "capture_dr"):
            self.register = []
            if old == "capture_ir":
                for length, capture in zip(self.lengths, self.captures):
                    self.register.extend(self.unpack(capture, length))
            else:
                for index, instruction in enumerate(self.instructions):
                    if instruction is None:
                        self.register.extend(self.unpack(self.ids[index], 32))
                    elif instruction == (1 << self.lengths[index]) - 1:
                        self.register.append(0)
                    else:
                        width, value = self.data.get(index, (1, 0))
                        self.register.extend(self.unpack(value, width))
            self.current = {"kind": old[-2:], "in": [], "out": [], "tms": []}
        self.state = self.TRANSITIONS[old][tms]
        self.edges.append((old, self.state, tms, tdi))
        if self.state == "reset":
            self.instructions = [None] * len(self.ids)
        if self.state in ("update_ir", "update_dr"):
            if self.state == "update_ir":
                offset = 0
                for index, width in enumerate(self.lengths):
                    self.instructions[index] = self.pack(self.register[offset : offset + width])
                    offset += width
            self.scans.append(self.current)
            self.current = None
        return sample

    def exchange(self, commands, read_count):
        self.calls.append((commands, read_count))
        reply = bytearray()
        index = 0
        while index < len(commands):
            if self.released:
                raise AssertionError("no command may follow the release of the outputs")
            command = commands[index]
            index += 1
            if command & 0x80:
                count = command & 0x3F
                if not count or self.tck:
                    raise AssertionError("byte shifts require 1..63 bytes and TCK low")
                self.byte_headers.append(command)
                payload = commands[index : index + count]
                if len(payload) != count:
                    raise AssertionError("truncated byte shift")
                index += count
                for byte in payload:
                    captured = 0
                    for bit in range(8):
                        captured |= self.clock(self.tms, (byte >> bit) & 1) << bit
                    if command & 0x40:
                        reply.append(captured)
            else:
                if command & 0x0C != 0x0C:
                    raise AssertionError("programming pins must remain deasserted")
                if not command & 0x20:
                    # Outputs disabled: only as a byte that changes no other level.
                    if command != 0x0C or self.tck or self.tms:
                        raise AssertionError("the release byte must keep TCK, TMS and TDI low")
                    self.released = True
                    continue
                high = command & 1
                rising = high and not self.tck
                self.tms = (command >> 1) & 1
                sample = self.clock(self.tms, (command >> 4) & 1) if rising else 0
                self.tck = high
                if command & 0x40:
                    if not rising:
                        raise AssertionError("bitbang samples require rising TCK")
                    reply.append(0xA0 | sample)
        if len(reply) != read_count:
            raise AssertionError("read count does not match encoded samples")
        return bytes(reply)


def test_tap_discovery_and_bypass_order_nearest_tdo():
    ids = [0x02B050DD, 0x031820DD, 0x020F40DD]
    transport = TapTransport(ids)
    chain = jtag.JtagChain(transport)
    assert chain.devices == ids
    assert chain.ir_lengths == [10, 10, 10]
    chain.ir_scan(2, 0x0E)
    assert transport.instructions == [1023, 0x0E, 1023]
    scan = transport.scans[-1]
    assert TapTransport.pack(scan["in"]) == 1023 | (0x0E << 10) | (1023 << 20)
    assert scan["tms"] == [0] * 29 + [1]
    for device in (1, 2, 3):
        chain.ir_scan(device, 0x0C)
        transport.data[device - 1] = (13, 0x1A65)
        assert chain.dr_scan(device, 13, 0x1234) == 0x1A65
        scan = transport.scans[-1]
        assert TapTransport.pack(scan["in"]) == 0x1234 << (device - 1)
        assert scan["tms"] == [0] * 14 + [1]
    assert transport.state == "idle"


@pytest.mark.parametrize("ids", [[], [0], [2], [0x12345679], [0x02B050DD] * 17])
def test_invalid_or_oversized_chain_is_rejected(ids):
    with pytest.raises(jtag.JtagError):
        jtag.JtagChain(TapTransport(ids))


@pytest.mark.parametrize("level,name", [(0x00, "low"), (0xFF, "high")])
def test_stuck_tdo_says_that_no_device_answered(level, name):
    class StuckTransport:
        def exchange(self, commands, read_count):
            return bytes([level]) * read_count

    with pytest.raises(jtag.JtagError) as raised:
        jtag.JtagChain(StuckTransport())
    assert str(raised.value) == (
        "No JTAG device answered (TDO stuck {}); check that the board is powered "
        "and the cable is connected to it".format(name)
    )
    assert raised.value.category == "connection"


def test_other_invalid_chains_keep_their_own_diagnostic():
    with pytest.raises(jtag.JtagError, match="Invalid IDCODE chain") as raised:
        jtag.JtagChain(TapTransport([0]))
    assert raised.value.category == "target"
    with pytest.raises(jtag.JtagError, match="non-Intel/Altera TAP") as raised:
        jtag.JtagChain(TapTransport([0x12345679]))
    assert raised.value.category == "target"


@pytest.mark.parametrize(
    "lengths,captures,diagnostic",
    [
        ([5], [1], "IR chain length 5"),
        ([8], [1], "IR chain length 8"),
        ([11], [1], "IR chain length 11"),
        ([170], [1], "within 160"),
        ([10], [0], "alignment"),
        ([10], [2], "alignment"),
        ([10], [3], "alignment"),
        ([9, 11], [1, 1], "alignment"),
    ],
)
def test_corrupted_ir_measurement_and_capture_are_not_guessed(lengths, captures, diagnostic):
    ids = [0x02B050DD] * len(lengths)
    transport = TapTransport(ids, lengths, captures)
    with pytest.raises(jtag.JtagError, match=diagnostic):
        jtag.JtagChain(transport)
    if lengths == [170]:
        assert transport.state == "shift_ir"
        assert transport.instructions == [None]


@pytest.mark.parametrize("width", [1, 7, 8, 9, 15, 16, 17, 504, 505, 512, 1017])
def test_exact_lsb_scan_vectors_and_last_bit_tms(width):
    transport = TapTransport(captures=[0x2A9])
    chain = jtag.JtagChain(transport)
    chain.ir_scan(1, 0x0C)
    mask = (1 << width) - 1
    incoming = int("a563" * ((width + 15) // 16), 16) & mask
    outgoing = int("d29e" * ((width + 15) // 16), 16) & mask
    transport.data[0] = (width, outgoing)
    assert chain.dr_scan(1, width, incoming) == outgoing
    scan = transport.scans[-1]
    assert TapTransport.pack(scan["in"]) == incoming
    assert len(scan["in"]) == width
    assert scan["tms"] == [0] * (width - 1) + [1]
    assert transport.state == "idle" and transport.tck == 0
    assert all(1 <= (header & 63) <= 63 for header in transport.byte_headers)


def test_reset_invalidates_selected_instruction_and_wrong_device_is_rejected():
    transport = TapTransport([0x02B050DD, 0x031820DD])
    chain = jtag.JtagChain(transport)
    with pytest.raises(jtag.JtagError, match="requires ir_scan"):
        chain.dr_scan(1, 1, 0)
    chain.ir_scan(1, 0x0C)
    with pytest.raises(jtag.JtagError, match="same device"):
        chain.dr_scan(2, 1, 0)
    chain.reset()
    assert transport.instructions == [None, None]
    with pytest.raises(jtag.JtagError):
        chain.dr_scan(1, 1, 0)


@pytest.mark.parametrize(
    "device,bits,value",
    [
        (0, 1, 0),
        (True, 1, 0),
        (2, 1, 0),
        (1, 0, 0),
        (1, True, 0),
        (1, 2, 4),
        (1, 2, -1),
        (1, 2, True),
    ],
)
def test_invalid_scan_arguments_issue_no_commands(device, bits, value):
    transport = TapTransport()
    chain = jtag.JtagChain(transport)
    count = len(transport.calls)
    with pytest.raises(ValueError):
        chain.dr_scan(device, bits, value)
    assert len(transport.calls) == count


def test_short_native_reply_is_not_scan_data():
    class ShortTransport:
        def exchange(self, commands, read_count):
            return b"" if not read_count else bytes(read_count - 1)

    with pytest.raises(jtag.JtagError, match="incomplete"):
        jtag.JtagChain(ShortTransport())


class FakeChain:
    """Authored queued wire vectors; unexpected scans fail independently."""

    def __init__(self, devices=None):
        self.devices = [0x020F30DD] if devices is None else devices
        self.pending = []
        self.calls = []

    def ir_scan(self, device_nr, value):
        self.calls.append(("ir", device_nr, value))

    def dr_scan(self, device_nr, bits, value):
        self.calls.append(("dr", device_nr, bits, value))
        assert self.pending, "Unexpected DR scan"
        device, expected_bits, expected_value, response = self.pending.pop(0)
        assert (device_nr, bits) == (device, expected_bits)
        assert expected_value is None or value == expected_value
        if isinstance(response, Exception):
            raise response
        return response

    def expect(self, device, bits, value, response=0):
        self.pending.append((device, bits, value, response))

    def word(self, device, word):
        for offset in range(0, 32, 4):
            self.expect(device, 4, 0, (word >> offset) & 15)

    def hub(self, records, width=5, manufacturer=0x6E, version=1, device=1):
        self.expect(device, 64, 0)
        self.word(device, (version << 27) | (len(records) << 19) | (manufacturer << 8) | width)
        for record in records:
            self.word(device, record)


def node_record(instance=0, node_type=0x80, manufacturer=0x6E, version=1):
    return (version << 27) | (node_type << 19) | (manufacturer << 8) | instance


def endpoint():
    return atlantic.Node(1, 47, 2, 5, 7, 1, 0x4006E)


def queue_setup(chain, fifo=0x44, delay=3):
    chain.expect(1, 7, 64)
    chain.expect(1, 128, 9, 1 << delay)
    chain.expect(1, 7, 65)
    chain.expect(1, 8 + delay - 1, 0, fifo << (delay - 1))
    chain.expect(1, 7, 64)


def ready_link(fifo=0x44, delay=3):
    chain = FakeChain()
    link = atlantic.AtlanticLink(chain, endpoint())
    queue_setup(chain, fifo, delay)
    link.setup()
    chain.calls.clear()
    return chain, link


def queue_exchange(chain, slots, responses=None, delay=3, status=0, marker=True):
    chain.expect(1, 7, 64)
    response = int(marker)
    for index, slot in enumerate([0] * slots if responses is None else responses):
        response |= slot << (1 + 10 * index)
    chain.expect(1, 1 + 10 * slots + delay, None, response << delay)
    if marker:
        chain.expect(1, delay + 4, 9, (status << (delay + 1)) | (1 << delay))


def data_scan(chain):
    return [call for call in chain.calls if call[0] == "dr"][1]


def test_sld_nibble_discovery_runtime_id_is_not_hub_address():
    chain = FakeChain([0x123, 0x456])
    chain.hub([node_record(instance=9, node_type=8), node_record(instance=47)])
    chain.hub([node_record(instance=0), node_record(instance=5)], device=2)
    nodes = atlantic._device_nodes(chain, 1, strict=True)
    nodes += atlantic._device_nodes(chain, 2, strict=True)
    assert nodes[1] == endpoint()
    assert [(node.device_nr, node.instance_nr, node.address) for node in nodes] == [
        (1, 9, 1),
        (1, 47, 2),
        (2, 0, 1),
        (2, 5, 2),
    ]
    assert nodes[0].manufacturer == 0x6E and nodes[0].node_type == 0x08
    assert nodes[1].manufacturer == 0x6E and nodes[1].node_type == 0x80
    assert chain.calls[:3] == [("ir", 1, 0x0E), ("dr", 1, 64, 0), ("ir", 1, 0x0C)]
    assert all(call[2:] == (4, 0) for call in chain.calls[3:27])
    assert not chain.pending


@pytest.mark.parametrize("word", [0x0C006E00, 0x0C006E01])
def test_physical_runtime_ids_not_requested_hdl_ids(word):
    chain = FakeChain()
    chain.hub([word], width=4)
    assert atlantic._device_nodes(chain, 1, strict=True) == [
        atlantic.Node(1, word & 255, 1, 4, 5, 1, 0x4006E)
    ]


@pytest.mark.parametrize("strict", [False, True])
def test_valid_empty_hub_is_distinct_from_a_blank_or_foreign_hub_word(strict):
    chain = FakeChain()
    chain.hub([], width=5)
    assert atlantic._device_nodes(chain, 1, strict=strict) == []
    assert not chain.pending
    assert len(chain.calls) == 11
    chain = FakeChain()
    chain.hub([], manufacturer=0x6F)
    with pytest.raises(atlantic.ProtocolError) as foreign:
        atlantic._device_nodes(chain, 1, strict=strict)
    assert foreign.value.code == -9 and not isinstance(foreign.value, atlantic.NoHubError)
    for blank in (0, 0xFFFFFFFF):
        chain = FakeChain()
        chain.expect(1, 64, 0)
        chain.word(1, blank)
        with pytest.raises(atlantic.NoHubError) as missing:
            atlantic._device_nodes(chain, 1, strict=strict)
        assert missing.value.code == -9
        assert str(missing.value) == "Device 1 has no valid Altera SLD hub"


@pytest.mark.parametrize("version", [0, 2, 31])
@pytest.mark.parametrize("populated", [False, True])
def test_strict_hub_rejects_unsupported_root_version_before_node_scans(version, populated):
    chain = FakeChain()
    chain.hub([node_record()] if populated else [], version=version)
    with pytest.raises(atlantic.ProtocolError, match="unsupported SLD hub version") as raised:
        atlantic._device_nodes(chain, 1, strict=True)
    assert raised.value.code == -9
    assert len(chain.calls) == 11
    assert len(chain.pending) == (8 if populated else 0)


@pytest.mark.parametrize("width", [0, 65, 255])
def test_strict_hub_rejects_invalid_empty_hub_width(width):
    chain = FakeChain()
    chain.hub([], width=width)
    with pytest.raises(atlantic.ProtocolError, match="invalid SLD instruction widths") as raised:
        atlantic._device_nodes(chain, 1, strict=True)
    assert raised.value.code == -9
    assert not chain.pending
    assert len(chain.calls) == 11


@pytest.mark.parametrize("width", [1, 64])
def test_strict_version_one_empty_hub_accepts_valid_width_boundaries(width):
    chain = FakeChain()
    chain.hub([], width=width)
    assert atlantic._device_nodes(chain, 1, strict=True) == []
    assert not chain.pending


def test_strict_populated_hub_checks_total_width_not_only_virtual_width():
    chain = FakeChain()
    chain.hub([node_record()], width=64)
    with pytest.raises(atlantic.ProtocolError, match="invalid SLD instruction widths"):
        atlantic._device_nodes(chain, 1, strict=True)
    assert len(chain.calls) == 11
    assert len(chain.pending) == 8


def test_strict_version_one_populated_hub_preserves_node_metadata():
    chain = FakeChain()
    chain.hub([node_record(instance=9, node_type=8), node_record(instance=47)])
    nodes = atlantic._device_nodes(chain, 1, strict=True)
    assert nodes[1] == endpoint()
    assert nodes[0].node_type == 8
    assert not chain.pending


@pytest.mark.parametrize("width", [0, 65, 255])
def test_nonstrict_source_empty_hub_still_returns_before_width_validation(width):
    chain = FakeChain()
    chain.hub([], width=width)
    assert atlantic._device_nodes(chain, 1) == []
    assert not chain.pending


@pytest.mark.parametrize("version", [0, 2, 31])
def test_nonstrict_source_discovery_retains_root_version_semantics(version):
    chain = FakeChain()
    chain.hub([node_record(instance=47)], version=version)
    (node,) = atlantic._device_nodes(chain, 1)
    assert (node.instance_nr, node.address, node.version) == (47, 1, 1)
    assert not chain.pending


def test_source_device_nodes_exposes_unsupported_and_duplicate_records_for_worker_validation():
    chain = FakeChain()
    chain.hub(
        [
            node_record(instance=7),
            node_record(instance=7),
            node_record(instance=9, version=2),
            node_record(instance=3, node_type=8),
        ]
    )
    nodes = atlantic._device_nodes(chain, 1)
    assert [(node.instance_nr, node.address, node.version, node.node_type) for node in nodes] == [
        (7, 1, 1, 0x80),
        (7, 2, 1, 0x80),
        (9, 3, 2, 0x80),
        (3, 4, 1, 8),
    ]
    assert not chain.pending


def test_device_scan_addresses_only_the_requested_device():
    chain = FakeChain([0x123, 0x456])
    chain.hub([node_record(instance=7), node_record(instance=47)], device=2)
    nodes = atlantic._device_nodes(chain, 2, strict=True)
    assert [(node.instance_nr, node.address) for node in nodes] == [(7, 1), (47, 2)]
    assert all(call[1] == 2 for call in chain.calls)


@pytest.mark.parametrize("record", [0, 0xFFFFFFFF])
@pytest.mark.parametrize("strict", [False, True])
def test_blank_node_record_fails_the_device_scan(record, strict):
    chain = FakeChain()
    chain.hub([node_record(instance=3), record])
    with pytest.raises(atlantic.ProtocolError, match="invalid SLD node record") as raised:
        atlantic._device_nodes(chain, 1, strict=strict)
    assert raised.value.code == -9
    assert raised.value.message == str(raised.value)
    assert not chain.pending


@pytest.mark.parametrize("width", [0, 64, 255])
@pytest.mark.parametrize("strict", [False, True])
def test_invalid_hub_width_stops_before_node_scan(width, strict):
    chain = FakeChain()
    chain.expect(1, 64, 0)
    chain.word(1, (1 << 27) | (1 << 19) | (0x6E << 8) | width)
    with pytest.raises(atlantic.ProtocolError) as raised:
        atlantic._device_nodes(chain, 1, strict=strict)
    assert raised.value.code == -9
    assert not chain.pending


@pytest.mark.parametrize("response", [-1, 16, True, None])
@pytest.mark.parametrize("strict", [False, True])
def test_corrupt_sld_nibble_is_not_accepted(response, strict):
    chain = FakeChain()
    chain.expect(1, 64, 0)
    chain.expect(1, 4, 0, response)
    with pytest.raises(atlantic.ProtocolError) as raised:
        atlantic._device_nodes(chain, 1, strict=strict)
    assert raised.value.code == -9


def test_transport_error_during_a_device_scan_is_raised_unchanged():
    chain = FakeChain([0x123, 0x456])
    error = atlantic.ProtocolError(-5, "Transport disconnected")
    chain.expect(1, 64, 0, error)
    with pytest.raises(atlantic.ProtocolError) as raised:
        atlantic._device_nodes(chain, 1, strict=True)
    assert raised.value is error
    assert not any(call[1] == 2 for call in chain.calls)


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"idcode": 0x406E},
        {"address": 0},
        {"address": 4},
        {"vir_width": 0},
        {"total_vir_width": 65},
        {"total_vir_width": 5},
        {"device_nr": 2},
    ],
)
def test_invalid_link_node_does_not_clock(changes):
    chain = FakeChain()
    with pytest.raises(atlantic.ProtocolError):
        atlantic.AtlanticLink(chain, replace(endpoint(), **changes))
    assert not chain.calls


def test_link_constructor_and_uninitialized_exchange_do_not_clock():
    chain = FakeChain()
    link = atlantic.AtlanticLink(chain, endpoint())
    assert not chain.calls
    with pytest.raises(atlantic.ProtocolError):
        link.exchange(b"a", 1)
    assert not chain.calls


@pytest.mark.parametrize("raw,tx,rx", [(0xCC, 64, 64), (0x8A, 32, 16), (0xCE, 128, 64)])
def test_pipeline_correction_matches_authored_physical_descriptor_vectors(raw, tx, rx):
    chain = FakeChain()
    link = atlantic.AtlanticLink(chain, endpoint())
    chain.expect(1, 7, 64)
    chain.expect(1, 128, 9, 1 << 2)
    chain.expect(1, 7, 65)
    chain.expect(1, 9, 0, raw)
    chain.expect(1, 7, 64)
    link.setup()
    assert (link.tx_fifo_size, link.rx_fifo_size, link.delay) == (tx, rx, 2)
    assert not chain.pending
    assert chain.calls[-1] == ("ir", 1, 0x0C)


@pytest.mark.parametrize("delay", [1, 2, 5, 9, 127])
def test_delay_minus_one_scan_width_preserves_high_fifo_bit(delay):
    chain, link = ready_link(fifo=0xE3, delay=delay)
    assert (link.tx_fifo_size, link.rx_fifo_size, link.delay) == (8, 1 << 14, delay)
    queue_exchange(chain, 1, delay=delay)
    assert link.exchange(b"", 0) == (0, b"")
    assert not chain.pending


@pytest.mark.parametrize("exponent", range(16))
def test_independent_directional_fifo_nibbles(exponent):
    _, link = ready_link(fifo=((15 - exponent) << 4) | exponent)
    assert link.tx_fifo_size == 1 << exponent
    assert link.rx_fifo_size == 1 << (15 - exponent)


@pytest.mark.parametrize("marker", [0, 1, 1 << 128, -1, True])
def test_invalid_delay_training_cannot_mark_link_ready(marker):
    chain = FakeChain()
    link = atlantic.AtlanticLink(chain, endpoint())
    chain.expect(1, 7, 64)
    chain.expect(1, 128, 9, marker)
    with pytest.raises(atlantic.ProtocolError) as raised:
        link.setup()
    assert raised.value.code == -5
    assert not link.setup_done
    assert link.delay is None
    assert (link.tx_fifo_size, link.rx_fifo_size) == (0, 0)


def test_failed_retraining_clears_old_fifo_and_ready_state():
    chain, link = ready_link()
    chain.expect(1, 7, 64)
    chain.expect(1, 128, 9, 0)
    with pytest.raises(atlantic.ProtocolError):
        link.setup()
    assert not link.setup_done
    assert (link.tx_fifo_size, link.rx_fifo_size) == (0, 0)
    with pytest.raises(atlantic.ProtocolError):
        link.exchange(b"a", 0)


def test_first_tx_last_rx_slots_binary_and_zero_padding():
    chain, link = ready_link()
    queue_exchange(chain, 3, responses=[1 | (0xAA << 2), 1 | (0xBB << 2), 1], status=5)
    assert link.exchange(b"\x00\xff\x80", 1) == (3, b"\x00")
    _, _, bits, outgoing = data_scan(chain)
    assert bits == 34
    assert [(outgoing >> (1 + 10 * i)) & 0x3FF for i in range(3)] == [
        2,
        2 | (255 << 2),
        3 | (128 << 2),
    ]
    assert outgoing & 1 and outgoing >> 31 == 0
    assert link.last_status == 5
    assert not chain.pending


def test_invalid_rx_slots_do_not_become_null_bytes():
    chain, link = ready_link()
    queue_exchange(chain, 3, responses=[0xFF << 2, 1, 0x80 << 2])
    assert link.exchange(b"", 3) == (0, b"\x00")


@pytest.mark.parametrize("length", [0, 1, 255, 256, 257])
def test_independent_tx_at_zero_rx_credit_and_256_slot_limit(length):
    chain, link = ready_link(fifo=0xFF)
    slots = max(1, min(length, 256))
    queue_exchange(chain, slots, responses=[1 | (65 << 2)] * slots)
    assert link.exchange(b"A" * length, 0) == (min(length, 256), b"")
    _, _, bits, outgoing = data_scan(chain)
    assert bits == 1 + 10 * slots + link.delay
    assert all(not ((outgoing >> (1 + 10 * i)) & 1) for i in range(slots))
    assert not chain.pending


@pytest.mark.parametrize("capacity", [0, 1, 255, 256, 257])
def test_independent_rx_capacity_and_256_slot_limit(capacity):
    chain, link = ready_link(fifo=0xFF)
    slots = max(1, min(capacity, 256))
    queue_exchange(chain, slots, responses=[1 | (255 << 2)] * slots)
    assert link.exchange(b"", capacity) == (0, b"\xff" * min(capacity, 256))
    assert data_scan(chain)[2] == 1 + 10 * slots + link.delay


def test_each_direction_uses_its_own_fifo_limit():
    chain, link = ready_link(fifo=0x12)
    queue_exchange(chain, 4, responses=[0, 0, 1 | (65 << 2), 1 | (66 << 2)])
    assert link.exchange(b"abcdef", 9) == (4, b"AB")
    outgoing = data_scan(chain)[3]
    assert [(outgoing >> (1 + 10 * i)) & 1 for i in range(4)] == [0, 0, 1, 1]


def test_authored_delay_two_exact_write_and_read_vectors():
    chain, link = ready_link(fifo=0x66, delay=2)
    chain.expect(1, 7, 64)
    chain.expect(1, 13, 0x20D, 0x9 << 2)
    chain.expect(1, 6, 9, 5 << 3)
    assert link.exchange(b"A", 0) == (1, b"")
    chain.expect(1, 7, 64)
    chain.expect(1, 13, 3, 0x20B << 2)
    chain.expect(1, 6, 9, 4 << 3)
    assert link.exchange(b"", 1) == (0, b"A")
    assert not chain.pending


@pytest.mark.parametrize("marker_index,expected", [(1, 0), (2, 1), (3, 2), (None, 3)])
def test_overflow_preserves_confirmed_prefix_and_rx(marker_index, expected):
    chain, link = ready_link()
    slots = [0, 0, 0, 1 | (65 << 2)]
    if marker_index is not None:
        slots[marker_index] |= 2
    queue_exchange(chain, 4, responses=slots, status=2)
    assert link.exchange(b"abcd", 1) == (expected, b"A")
    assert link.last_status == 2


def test_first_overflow_marker_wins_not_slot_zero():
    chain, link = ready_link()
    queue_exchange(chain, 4, responses=[2, 0, 2, 2], status=2)
    assert link.exchange(b"abcd", 0) == (1, b"")


def test_zero_credit_backpressured_peer_returns_zero_not_false_acceptance():
    chain, link = ready_link()
    queue_exchange(chain, 1, status=2)
    assert link.exchange(b"a", 0) == (0, b"")


@pytest.mark.parametrize("status", range(8))
def test_status_bits_do_not_manufacture_errors_or_negative_acceptance(status):
    chain, link = ready_link()
    queue_exchange(chain, 1, status=status)
    assert link.exchange(b"", 0) == (0, b"")
    assert link.last_status == status


def test_corrupt_framing_has_no_current_batch_acceptance_fallback():
    chain, link = ready_link()
    queue_exchange(chain, 1, marker=False)
    with pytest.raises(atlantic.ProtocolError) as raised:
        link.exchange(b"a", 0)
    assert raised.value.code == -5
    assert not hasattr(raised.value, "accepted")
    assert link.last_status is None
    assert not chain.pending


def test_confirmed_overflow_suffix_retries_as_exact_binary_suffix():
    chain, link = ready_link()
    data = b"\x00\xffAB"
    queue_exchange(chain, 4, responses=[0, 0, 2, 0], status=2)
    accepted, received = link.exchange(data, 0)
    assert (accepted, received) == (1, b"")
    chain.calls.clear()
    queue_exchange(chain, 3)
    assert link.exchange(data[accepted:], 0) == (3, b"")
    outgoing = data_scan(chain)[3]
    assert [(outgoing >> (3 + 10 * i)) & 255 for i in range(3)] == [255, 65, 66]


def test_invalid_status_width_does_not_return_unvalidated_prefix():
    chain, link = ready_link()
    chain.expect(1, 7, 64)
    chain.expect(1, 14, None, 1 << 3)
    chain.expect(1, 7, 9, 1 << 7)
    with pytest.raises(atlantic.ProtocolError) as raised:
        link.exchange(b"a", 0)
    assert raised.value.code == -5
    assert not hasattr(raised.value, "accepted")
    assert link.last_status is None


@pytest.mark.parametrize(
    "data,capacity,error",
    [
        ("a", 1, TypeError),
        (bytearray(b"a"), 1, TypeError),
        (b"", True, TypeError),
        (b"", 1.5, TypeError),
        (b"", -1, ValueError),
    ],
)
def test_invalid_exchange_arguments_do_not_scan(data, capacity, error):
    chain, link = ready_link()
    with pytest.raises(error):
        link.exchange(data, capacity)
    assert not chain.calls


@pytest.mark.parametrize("width", [1, 2, 7, 8, 32, 40, 505])
def test_batched_write_scans_equal_individual_scans_in_one_cable_write(width):
    ids = [0x02B050DD, 0x031820DD, 0x020F40DD]
    transport = TapTransport(ids)
    chain = jtag.JtagChain(transport)
    chain.ir_scan(2, 0x0C)
    values = [(0x5A5A5A5A * (index + 3)) & ((1 << width) - 1) for index in range(40)]
    before_calls, before_scans = len(transport.calls), len(transport.scans)
    reports = []
    assert chain.dr_write_many(2, width, values, reports.append) == len(values)
    calls = transport.calls[before_calls:]
    assert len(calls) <= 1 + 40 * (width + 8) // jtag.JtagChain._BATCH_BYTES
    assert all(read_count == 0 for _, read_count in calls)
    scans = transport.scans[before_scans:]
    assert [TapTransport.pack(scan["in"]) for scan in scans] == [value << 1 for value in values]
    assert all(scan["tms"] == [0] * (width + 1) + [1] for scan in scans)
    assert reports[-1] == len(values) and reports == sorted(reports)
    assert transport.state == "idle" and transport.tck == 0
    # Later reads are unaffected by the batching state.
    transport.data[1] = (9, 0x155)
    assert chain.dr_scan(2, 9, 0) == 0x155


def test_batched_write_flushes_in_bounded_writes_with_progress(monkeypatch):
    monkeypatch.setattr(jtag.JtagChain, "_BATCH_BYTES", 64)
    transport = TapTransport()
    chain = jtag.JtagChain(transport)
    chain.ir_scan(1, 0x0C)
    before = len(transport.calls)
    reports = []
    assert chain.dr_write_many(1, 32, list(range(50)), reports.append) == 50
    writes = transport.calls[before:]
    assert len(writes) == len(reports) > 3
    assert reports == sorted(reports) and reports[-1] == 50
    assert all(len(commands) < 64 + 64 for commands, _ in writes)


def test_batched_write_failure_reports_only_completed_cable_writes(monkeypatch):
    monkeypatch.setattr(jtag.JtagChain, "_BATCH_BYTES", 64)
    transport = TapTransport()
    chain = jtag.JtagChain(transport)
    chain.ir_scan(1, 0x0C)
    original = transport.exchange
    writes = []

    def failing(commands, read_count):
        writes.append(read_count)
        if len(writes) == 3:
            raise OSError("cable unplugged")
        return original(commands, read_count)

    transport.exchange = failing
    reports = []
    with pytest.raises(OSError, match="unplugged"):
        chain.dr_write_many(1, 32, list(range(50)), reports.append)
    assert len(reports) == 2 and reports[-1] < 50
    assert chain._queue is None


def test_batched_write_validates_before_any_command():
    transport = TapTransport()
    chain = jtag.JtagChain(transport)
    count = len(transport.calls)
    with pytest.raises(jtag.JtagError, match="requires ir_scan"):
        chain.dr_write_many(1, 8, [1])
    chain.ir_scan(1, 0x0C)
    count = len(transport.calls)
    with pytest.raises(ValueError):
        chain.dr_write_many(1, 8, [1, 256])
    assert len(transport.calls) == count


def _released_after(last):
    transport = TapTransport([0x02B050DD, 0x031820DD])
    chain = jtag.JtagChain(transport)
    if last != "open":
        chain.ir_scan(2, 0x0C)
    if last == "dr_scan":
        transport.data[1] = (13, 0x1A65)
        assert chain.dr_scan(2, 13, 0x1234) == 0x1A65
    elif last == "dr_write_many":
        assert chain.dr_write_many(2, 32, list(range(5))) == 5
    return transport


def test_release_byte_is_the_idle_level_with_only_the_output_enable_cleared():
    assert jtag.JtagChain._BASE == 0x2C
    assert jtag._RELEASE == b"\x0c" == bytes([jtag.JtagChain._BASE & ~0x20])


@pytest.mark.parametrize("last", ["open", "ir_scan", "dr_scan", "dr_write_many"])
def test_release_sends_one_final_byte_and_no_tck_edge(monkeypatch, last):
    clock = use_clock(monkeypatch)
    clock.now = 50.0
    transport = _released_after(last)
    # Every completed operation leaves the TAP in RUN-TEST/IDLE with TCK and TMS low.
    assert (transport.state, transport.tck, transport.tms) == ("idle", 0, 0)
    calls, edges, scans = len(transport.calls), len(transport.edges), len(transport.scans)
    instructions = list(transport.instructions)
    assert jtag.release(transport) is None
    assert transport.calls[calls:] == [(b"\x0c", 0)]
    assert transport.released
    # No clock edge: the TAP, its instructions and the design's SLD state stay as they were.
    assert len(transport.edges) == edges and len(transport.scans) == scans
    assert (transport.state, transport.tck, transport.tms) == ("idle", 0, 0)
    assert transport.instructions == instructions
    assert transport.deadlines == [50.0 + jtag.RELEASE_TIMEOUT] and jtag.RELEASE_TIMEOUT == 0.1


def test_release_leaves_a_tap_parked_in_shift_ir_where_it_is():
    transport = TapTransport([0x02B050DD], [170], [1])
    with pytest.raises(jtag.JtagError, match="within 160"):
        jtag.JtagChain(transport)
    assert (transport.state, transport.tck, transport.tms) == ("shift_ir", 0, 0)
    edges = len(transport.edges)
    jtag.release(transport)
    # Leaving SHIFT-IR passes UPDATE-IR, which an unverified chain must never reach.
    assert transport.calls[-1] == (b"\x0c", 0) and transport.released
    assert transport.state == "shift_ir" and len(transport.edges) == edges
    assert transport.instructions == [None]


def test_simulator_rejects_any_other_release_or_a_command_after_it():
    for byte in (0x00, 0x04, 0x08, 0x0D, 0x0E, 0x1C, 0x4C):
        transport = _released_after("ir_scan")
        with pytest.raises(AssertionError):
            transport.exchange(bytes([byte]), 1 if byte & 0x40 else 0)
    transport = _released_after("ir_scan")
    jtag.release(transport)
    with pytest.raises(AssertionError, match="no command may follow"):
        transport.exchange(b"\x2c", 0)


@pytest.mark.parametrize("failing", ["set_deadline", "exchange"])
def test_release_failure_is_never_raised(failing):
    transport = _released_after("ir_scan")

    def fail(*args):
        raise usb.CableError(-4, "Cannot write cable: device disconnected", "connection")

    setattr(transport, failing, fail)
    assert jtag.release(transport) is None
    assert not transport.released


def _record_writes(fake):
    write = fake.ftdi_write_data

    def recorded(ctx, buffer, size):
        fake.events.append(("write", bytes(buffer[:size])))
        return write(ctx, buffer, size)

    fake.ftdi_write_data = recorded


def test_release_writes_its_byte_before_the_device_is_closed(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    clock.now = 20.0
    _record_writes(fake)
    # The deadline of the last operation has passed; the release has its own.
    cable.set_deadline(10.0)
    before = len(fake.events)
    jtag.release(cable)
    assert bytes(fake.writes) == b"\x0c"
    assert fake.io_calls == [("write", 1, 100)]
    assert cable._opened and fake.events[before:] == [("write", b"\x0c")]
    cable.close()
    assert fake.events[before:] == [("write", b"\x0c"), "close", "free"]


@pytest.mark.skipif(os.name != "posix", reason="source cable flock is POSIX-only")
@pytest.mark.parametrize("returned", [-1, 2])
def test_failed_release_write_closes_the_device_once_and_raises_nothing(
    monkeypatch, tmp_path, open_cable, returned
):
    monkeypatch.setattr(usb.tempfile, "gettempdir", lambda: str(tmp_path))
    cable, fake = open_cable(lock=True)
    lock = cable._lock_fd
    calls = []
    fake.ftdi_write_data = lambda *args: calls.append(args[2]) or returned
    assert jtag.release(cable) is None
    # One attempt of the one byte; the failure path sends nothing more.
    assert calls == [1]
    assert not cable._opened and cable._lock_fd is None
    with pytest.raises(OSError):
        os.fstat(lock)
    cable.close()
    fake.ftdi_usb_close.assert_called_once()
    fake.ftdi_free.assert_called_once()


def test_stalled_release_write_ends_within_its_own_deadline(monkeypatch, open_cable):
    cable, fake = open_cable()
    clock = use_clock(monkeypatch)
    clock.now = 20.0
    fake.write_plan = [0] * 1000
    fake.tick = lambda: setattr(clock, "now", clock.now + 0.01)
    cable.set_deadline(3600.0)
    assert jtag.release(cable) is None
    assert clock.now - 20.0 == pytest.approx(jtag.RELEASE_TIMEOUT, abs=0.02)
    assert not fake.writes and not cable._opened
    assert all(timeout <= 100 for _, _, timeout in fake.io_calls)
    fake.ftdi_usb_close.assert_called_once()


def test_release_of_a_closed_cable_issues_no_io(open_cable):
    cable, fake = open_cable()
    cable.close()
    assert jtag.release(cable) is None
    assert not fake.io_calls and not fake.writes
    fake.ftdi_usb_close.assert_called_once()
