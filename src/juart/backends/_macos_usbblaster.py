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

"""Native USB-Blaster I byte transport using the public libftdi1 C API.

Loading this module does not load libraries, enumerate USB, or open a cable.
Only the original 09fb:6001/6002/6003 FTDI-based adapters are supported.
"""

import ctypes
import errno
import hashlib
import math
import os
import platform
import stat
import tempfile
import threading
import time
from collections import namedtuple


class CableError(OSError):
    """Cable failure with the corresponding jtag_atlantic error code.

    ``category`` names the juart error code where one integer covers several
    causes; the worker otherwise derives it from the integer.
    """

    def __init__(self, code, message, category=None):
        self.code = code
        self.category = category
        super().__init__(code, message)

    def __str__(self):
        # The integer is not an errno, so the "[Errno N]" prefix is left out.
        return self.strerror


class _ContextPrefix(ctypes.Structure):
    # Public libftdi1/ftdi.h ABI, used only after checking major version == 1.
    _fields_ = [
        ("usb_ctx", ctypes.c_void_p),
        ("usb_dev", ctypes.c_void_p),
        ("usb_read_timeout", ctypes.c_int),
        ("usb_write_timeout", ctypes.c_int),
    ]


class _Version(ctypes.Structure):
    _fields_ = [
        ("major", ctypes.c_int),
        ("minor", ctypes.c_int),
        ("micro", ctypes.c_int),
        ("version_str", ctypes.c_char_p),
        ("snapshot_str", ctypes.c_char_p),
    ]


class _DeviceList(ctypes.Structure):
    pass


_DeviceList._fields_ = [("next", ctypes.POINTER(_DeviceList)), ("dev", ctypes.c_void_p)]


# Each variable replaces one default path with an absolute path to that dylib,
# for libraries outside the default Homebrew prefixes. They are the user's own
# environment naming code to load into the user's own process: the same trust as
# PATH. The worker inherits them, so preflight and loading use the same files.
LIBRARY_VARIABLES = ("JUART_LIBFTDI", "JUART_LIBUSB")


def library_paths():
    """Return the two absolute dylib paths after file-only preflight.

    The matching Homebrew locations are the default. No library search, load,
    or USB access occurs here. The OS loader remains authoritative for the
    dylib's architecture and transitive dependencies.
    """
    machine = platform.machine()
    prefixes = {"arm64": "/opt/homebrew", "x86_64": "/usr/local"}
    if machine not in prefixes or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise CableError(-4, "macOS USB-Blaster requires 64-bit arm64 or x86_64 Python", "library")
    prefix = prefixes[machine]
    defaults = (
        prefix + "/opt/libftdi/lib/libftdi1.dylib",
        prefix + "/opt/libusb/lib/libusb-1.0.dylib",
    )
    paths = []
    for variable, default in zip(LIBRARY_VARIABLES, defaults):
        path = os.environ.get(variable) or default
        # The macOS rule, whichever host runs this file-only preflight.
        if not path.startswith("/"):
            raise CableError(
                -4,
                "{} must be an absolute path to the library file, not {!r}".format(variable, path),
                "library",
            )
        if not os.path.isfile(path):
            raise CableError(
                -4,
                "Missing native library {}; run brew install libftdi libusb "
                "with Homebrew matching the Python architecture ({}), or set {} "
                "to the absolute paths of the two libraries".format(
                    path, machine, " and ".join(LIBRARY_VARIABLES)
                ),
                "library",
            )
        paths.append(path)
    return tuple(paths)


def _load_library(name):
    names = {"ftdi1": 0, "usb-1.0": 1}
    path = library_paths()[names[name]]
    try:
        return ctypes.CDLL(path)
    except OSError as exc:
        raise CableError(
            -4,
            "Cannot load {}: {}; check matching Python/Homebrew "
            "architecture and libftdi/libusb dependencies".format(path, exc),
            "library",
        ) from exc


def _validate_deadline(deadline):
    if deadline is not None and (
        isinstance(deadline, bool)
        or not isinstance(deadline, (int, float))
        or not math.isfinite(deadline)
    ):
        raise ValueError("deadline must be a finite absolute monotonic time or None")
    return deadline


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise CableError(-4, "USB-Blaster operation timed out", "timeout")


def _set_native_timeout(prefix, deadline):
    remaining = 0.1 if deadline is None else min(0.1, deadline - time.monotonic())
    # Native timeouts are integer milliseconds; never round beyond the budget.
    if remaining < 0.001:
        raise CableError(-4, "USB-Blaster operation timed out", "timeout")
    timeout = min(100, int(remaining * 1000))
    prefix.usb_read_timeout = timeout
    prefix.usb_write_timeout = timeout


# See https://www.intra2net.com/en/developer/libftdi/documentation/ftdi_8c_source.html
# libftdi src/ftdi.c passes these fields to bulk transfers and to FTDI control
# transfers (reset, latency, bitbang and purge). This is not a whole-API bound:
# purge_buffers performs two controls, and open_dev includes timed controls plus
# untimed open/configuration/claim steps. Enumeration, strings, release and free
# also lack an outer deadline argument. Checks detect expiry only after return;
# the isolated worker must contain native hangs/overruns.
def _bind(library, name, result, arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _libraries():
    ftdi = _load_library("ftdi1")
    usb = _load_library("usb-1.0")
    pointer = ctypes.c_void_p
    integer = ctypes.c_int
    byte_pointer = ctypes.POINTER(ctypes.c_ubyte)
    list_pointer = ctypes.POINTER(ctypes.POINTER(_DeviceList))
    _bind(ftdi, "ftdi_get_library_version", _Version, [])
    if ftdi.ftdi_get_library_version().major != 1:
        raise CableError(
            -4, "Unsupported libftdi ABI; libftdi1 major version 1 is required", "library"
        )
    _bind(ftdi, "ftdi_new", pointer, [])
    _bind(ftdi, "ftdi_free", None, [pointer])
    _bind(ftdi, "ftdi_usb_find_all", integer, [pointer, list_pointer, integer, integer])
    _bind(ftdi, "ftdi_list_free", None, [list_pointer])
    _bind(
        ftdi,
        "ftdi_usb_get_strings",
        integer,
        [
            pointer,
            pointer,
            ctypes.c_char_p,
            integer,
            ctypes.c_char_p,
            integer,
            ctypes.c_char_p,
            integer,
        ],
    )
    _bind(ftdi, "ftdi_usb_open_dev", integer, [pointer, pointer])
    for name in (
        "ftdi_usb_close",
        "ftdi_usb_reset",
        "ftdi_disable_bitbang",
        "ftdi_usb_purge_buffers",
    ):
        _bind(ftdi, name, integer, [pointer])
    _bind(ftdi, "ftdi_set_latency_timer", integer, [pointer, ctypes.c_ubyte])
    for name in ("ftdi_read_data", "ftdi_write_data"):
        _bind(ftdi, name, integer, [pointer, byte_pointer, integer])
    _bind(ftdi, "ftdi_get_error_string", ctypes.c_char_p, [pointer])
    _bind(usb, "libusb_get_bus_number", ctypes.c_ubyte, [pointer])
    _bind(usb, "libusb_get_device_address", ctypes.c_ubyte, [pointer])
    return ftdi, usb


_PIDS = (0x6001, 0x6002, 0x6003)
_UNSUPPORTED_PIDS = (0x6010, 0x6810)


class CableDescriptor(namedtuple("CableDescriptorBase", "pid bus address description serial")):
    """Stable value descriptor, never a borrowed libusb device pointer."""

    __slots__ = ()

    @property
    def identity(self):
        return self.pid, self.bus, self.address

    @property
    def cable_name(self):
        return "USB-Blaster [09fb:{:04x} {}usb={:03d}:{:03d}]".format(
            self.pid,
            "serial={} ".format(self.serial) if self.serial else "",
            self.bus,
            self.address,
        )


def _enumerate_devices(ftdi, usb, context, lists, deadline=None):
    prefix = ctypes.cast(context, ctypes.POINTER(_ContextPrefix)).contents
    candidates = []
    for pid in _PIDS + _UNSUPPORTED_PIDS:
        devices = ctypes.POINTER(_DeviceList)()
        lists.append(devices)
        _set_native_timeout(prefix, deadline)
        status = ftdi.ftdi_usb_find_all(context, ctypes.byref(devices), 0x09FB, pid)
        _check_deadline(deadline)
        if status < 0:
            raise CableError(-4, "Cannot enumerate USB-Blaster cables")
        node = devices
        while node:
            dev = node.contents.dev
            manufacturer = ctypes.create_string_buffer(256)
            description = ctypes.create_string_buffer(256)
            serial = ctypes.create_string_buffer(256)
            _set_native_timeout(prefix, deadline)
            result = ftdi.ftdi_usb_get_strings(
                context, dev, manufacturer, 256, description, 256, serial, 256
            )
            _check_deadline(deadline)
            if result < 0:
                description.value = serial.value = b""
            _check_deadline(deadline)
            bus = usb.libusb_get_bus_number(dev)
            _check_deadline(deadline)
            address = usb.libusb_get_device_address(dev)
            _check_deadline(deadline)
            descriptor = CableDescriptor(
                pid,
                bus,
                address,
                description.value.decode("utf-8", "replace"),
                serial.value.decode("utf-8", "replace"),
            )
            candidates.append((descriptor, dev))
            node = node.contents.next
    return candidates


def enumerate_cables(*, deadline=None):
    """Enumerate descriptors without claiming/resetting/opening a transport.

    libftdi may transiently open an unclaimed libusb handle to read strings;
    no ftdi_usb_open_dev, interface claim, configuration, or reset is performed.
    Strings can be unavailable for an already claimed cable; physical
    PID/bus/address identity remains available in that case.
    """
    deadline = _validate_deadline(deadline)
    _check_deadline(deadline)
    ftdi, usb = _libraries()
    _check_deadline(deadline)
    context = ftdi.ftdi_new()
    if not context:
        raise CableError(-4, "libftdi could not allocate a USB context")
    lists = []
    try:
        descriptors = [
            descriptor
            for descriptor, dev in _enumerate_devices(ftdi, usb, context, lists, deadline)
        ]
    finally:
        try:
            for devices in lists:
                if devices:
                    ftdi.ftdi_list_free(ctypes.byref(devices))
        finally:
            ftdi.ftdi_free(context)
    _check_deadline(deadline)
    return descriptors


def resolve_cable(cable_name, descriptors, cached=()):
    """Resolve only current physical devices, supplementing missing metadata.

    Cached strings are used only for exact physical identity. A changed known
    serial is a different device and must never inherit the old metadata.
    """
    if isinstance(cable_name, bytes):
        cable_name = cable_name.decode("utf-8")
    if cable_name is not None and not isinstance(cable_name, str):
        raise TypeError("cable_name must be text, UTF-8 bytes, or None")
    old = {item.identity: item for item in cached}
    candidates = []
    current_names = {}
    for item in descriptors:
        current_names[item.identity] = item.cable_name
        previous = old.get(item.identity)
        if previous is not None:
            if item.serial and previous.serial and item.serial != previous.serial:
                raise CableError(-4, "USB-Blaster identity changed at {}".format(item.identity))
            item = item._replace(
                description=item.description or previous.description,
                serial=item.serial or previous.serial,
            )
        candidates.append(item)
    if cable_name is None:
        matches = [item for item in candidates if item.pid in _PIDS]
    else:
        matches = [
            item
            for item in candidates
            if item.cable_name == cable_name or current_names[item.identity] == cable_name
        ]
        if not matches:
            matches = [
                item for item in candidates if item.description and item.description == cable_name
            ]
    if not matches:
        raise CableError(-3, "No matching USB-Blaster I (09fb:6001/6002/6003) cable")
    if len(matches) != 1:
        raise CableError(
            -2,
            "Ambiguous USB-Blaster cable; use a canonical name: "
            + ", ".join(item.cable_name for item in matches),
        )
    if matches[0].pid not in _PIDS:
        raise CableError(-3, "USB-Blaster II is unsupported; only USB-Blaster I is supported")
    return matches[0]


class UsbBlaster:
    """Exclusive, exact-I/O connection to one original USB-Blaster.

    Names are ``USB-Blaster [09fb:PPPP serial=SERIAL usb=BBB:AAA]``;
    serial is omitted when unavailable. A unique USB product description is
    also accepted. A missing name selects a cable only when exactly one
    supported cable exists. Names may be UTF-8 bytes or text.
    """

    _TIMEOUT = 2.0
    _PIDS = _PIDS
    _UNSUPPORTED_PIDS = _UNSUPPORTED_PIDS  # USB-Blaster II, never opened.

    def __init__(self, cable_name=None, *, _resolved=None, deadline=None):
        if isinstance(cable_name, bytes):
            cable_name = cable_name.decode("utf-8")
        if cable_name is not None and not isinstance(cable_name, str):
            raise TypeError("cable_name must be text, UTF-8 bytes, or None")
        self.cable_name = ""
        self._ctx = None
        self._opened = False
        self._lock_fd = None
        self._mutex = threading.RLock()
        self._deadline = _validate_deadline(deadline)
        _check_deadline(self._deadline)
        self._ftdi, self._usb = _libraries()
        lists = []
        try:
            _check_deadline(self._deadline)
            self._ctx = self._ftdi.ftdi_new()
            if not self._ctx:
                raise CableError(-4, "libftdi could not allocate a USB context")
            self._prefix = ctypes.cast(self._ctx, ctypes.POINTER(_ContextPrefix)).contents
            _set_native_timeout(self._prefix, self._deadline)
            candidates = _enumerate_devices(self._ftdi, self._usb, self._ctx, lists, self._deadline)
            descriptors = [item for item, dev in candidates]
            if _resolved is None:
                selected = resolve_cable(cable_name, descriptors)
            else:
                # Re-enumerate, never reuse a borrowed pointer or substitute a
                # different physical cable after selection/open races.
                present = [item for item in descriptors if item.identity == _resolved.identity]
                if len(present) != 1:
                    raise CableError(-4, "Selected USB-Blaster disappeared before open")
                selected = resolve_cable(None, present, [_resolved])
            device = next(dev for item, dev in candidates if item.identity == selected.identity)
            self.descriptor = selected
            self.cable_name = selected.cable_name
            try:
                self._acquire_lock(selected.pid, selected.bus, selected.address)
            except CableError:
                raise
            except OSError as exc:
                raise CableError(-6, "Cannot lock USB-Blaster cable: {}".format(exc)) from exc
            _set_native_timeout(self._prefix, self._deadline)
            self._check(self._ftdi.ftdi_usb_open_dev(self._ctx, device), "open cable")
            self._opened = True
            _check_deadline(self._deadline)
            for operation, args in (
                ("ftdi_usb_reset", ()),
                ("ftdi_set_latency_timer", (2,)),
                ("ftdi_disable_bitbang", ()),
                ("ftdi_usb_purge_buffers", ()),
            ):
                _set_native_timeout(self._prefix, self._deadline)
                self._check(getattr(self._ftdi, operation)(self._ctx, *args), operation)
                _check_deadline(self._deadline)
        except BaseException:
            # Device references must be released before destroying usb_ctx.
            try:
                for devices in lists:
                    if devices:
                        self._ftdi.ftdi_list_free(ctypes.byref(devices))
            finally:
                lists = []
                self.close()
            raise
        finally:
            try:
                for devices in lists:
                    if devices:
                        self._ftdi.ftdi_list_free(ctypes.byref(devices))
                if self._opened:
                    _check_deadline(self._deadline)
            except BaseException:
                self.close()
                raise

    def _acquire_lock(self, pid, bus, address):
        import fcntl

        # Never unlink a lock file: a waiter may already hold the old inode.
        key = "09fb:{:04x}:{:03d}:{:03d}".format(pid, bus, address)
        digest = hashlib.sha256(key.encode("ascii")).hexdigest()
        directory = os.path.join(tempfile.gettempdir(), "intel-jtag-uart-{}".format(os.getuid()))
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise CableError(-6, "Unsafe USB-Blaster lock directory: " + directory)
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        path = os.path.join(directory, digest + ".lock")
        self._lock_fd = os.open(path, flags, 0o600)
        info = os.fstat(self._lock_fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise CableError(-6, "Unsafe USB-Blaster lock file: " + path)
        try:
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise CableError(-6, "USB-Blaster cable is already in use: " + self.cable_name)
            raise
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise CableError(-6, "USB-Blaster lock inode changed: " + path)

    def _check(self, result, operation, category=None):
        if result >= 0:
            return result
        message = self._ftdi.ftdi_get_error_string(self._ctx)
        message = message.decode("utf-8", "replace") if message else "unknown USB error"
        busy = any(
            word in message.lower() for word in ("busy", "claim", "in use", "access", "permission")
        )
        if busy:
            raise CableError(-6, "Cannot {}: {}".format(operation, message))
        raise CableError(-4, "Cannot {}: {}".format(operation, message), category)

    def set_deadline(self, deadline):
        """Set the next outer operation's absolute monotonic deadline.

        The worker sets this before discovery/setup or an Atlantic exchange;
        constituent JTAG scans cannot renew the outer operation's budget.
        """
        deadline = _validate_deadline(deadline)
        with self._mutex:
            self._deadline = deadline

    def exchange(self, commands, read_count, *, deadline=None):
        """Write every command byte and read exactly read_count payload bytes.

        libftdi strips FTDI modem status bytes. Write/read share a two-second
        deadline clamped to the outer operation. Expiry is checked after native
        return, not a guarantee against native hangs (the worker contains those).
        Incomplete exchanges close so stale bytes cannot contaminate later I/O.
        """
        if not isinstance(commands, bytes):
            raise TypeError("commands must be bytes")
        if not isinstance(read_count, int) or isinstance(read_count, bool) or read_count < 0:
            raise ValueError("read_count must be a nonnegative integer")
        deadline = _validate_deadline(deadline)
        with self._mutex:
            if not self._opened:
                raise CableError(
                    -4, "USB-Blaster connection is closed or disconnected", "connection"
                )
            deadlines = [time.monotonic() + self._TIMEOUT]
            deadlines.extend(value for value in (self._deadline, deadline) if value is not None)
            deadline = min(deadlines)
            try:
                _check_deadline(deadline)
                self._transfer(commands, len(commands), False, deadline)
                result = self._transfer(None, read_count, True, deadline)
                _check_deadline(deadline)
                return result
            except BaseException:
                self.close()
                raise

    def _transfer(self, data, count, reading, deadline):
        output = bytearray()
        offset = 0
        while offset < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CableError(
                    -4,
                    "USB-Blaster {} timed out after {}/{} bytes".format(
                        "read" if reading else "write", offset, count
                    ),
                    "timeout",
                )
            _set_native_timeout(self._prefix, deadline)
            # ftdi_read_data may perform multiple bulk reads to fill a
            # request. Ask for one payload byte so a trickling device cannot
            # reset the native timeout repeatedly inside a single C call.
            # Its internal read-ahead buffer still amortizes USB transfers.
            size = 1 if reading else min(count - offset, 4096)
            buffer = (ctypes.c_ubyte * size)()
            if not reading:
                buffer[:] = data[offset : offset + size]
            function = self._ftdi.ftdi_read_data if reading else self._ftdi.ftdi_write_data
            # A failed transfer on an open cable is a broken link, not a missing one.
            transferred = self._check(
                function(self._ctx, buffer, size),
                "read cable" if reading else "write cable",
                "connection",
            )
            _check_deadline(deadline)
            if transferred > size:
                raise CableError(-4, "libftdi returned an invalid transfer length")
            if reading:
                output.extend(bytes(buffer[:transferred]))
            offset += transferred
            if transferred == 0:
                time.sleep(min(0.001, max(0, deadline - time.monotonic())))
        return bytes(output)

    def close(self):
        """Release the native claim and process lock, including after errors."""
        with self._mutex:
            context, opened = self._ctx, self._opened
            self._ctx = None
            self._opened = False
            try:
                if context:
                    try:
                        if opened:
                            self._ftdi.ftdi_usb_close(context)
                    finally:
                        self._ftdi.ftdi_free(context)
            finally:
                if self._lock_fd is not None:
                    descriptor, self._lock_fd = self._lock_fd, None
                    os.close(descriptor)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def __del__(self):
        if getattr(self, "_ctx", None) or getattr(self, "_lock_fd", None) is not None:
            try:
                self.close()
            except Exception:
                pass
