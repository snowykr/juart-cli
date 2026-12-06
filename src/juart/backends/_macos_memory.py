"""Isolated macOS memory tool: Quartus-compatible memory Tcl commands, native JTAG.

Runs as a leased child through the private bootstrap, like ``quartus_stp -t``:

    _macos_memory <timeout> <guard.tcl> <script.tcl> <instance> <file> <cable> <device>

The guard and the memory script are evaluated unchanged in an embedded Tcl
interpreter (Python's ``tkinter``). The ``::quartus::insystem_memory_edit`` and
``::quartus::jtag`` enumeration commands used by memory scripts are provided
here and backed by the first-party USB-Blaster/JTAG/SLD engine. Script output is
written to standard output; the exit status reports success.

``package require ::quartus::insystem_memory_edit`` succeeds and ``post_message``
prints its message, so scripts written for ``quartus_stp`` reach the memory commands.
No other Quartus package, command or variable (such as ``quartus(version)``) exists.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from juart import _memfile

from . import _macos_ismce as ismce

# Longest tool lifetime in seconds; MacOSMemory refuses longer timeouts up front.
MAX_TIMEOUT = 3600.0
_HEX_DIGITS = re.compile(r"[0-9A-Fa-f]+")
# Quartus 25.1 device names for qualified parts; other parts use a generic label.
_DEVICE_NAMES = {0x02B050DD: "5CE(BA4|FA4)"}
_COMMANDS = (
    "get_hardware_names",
    "get_device_names",
    "get_editable_mem_instances",
    "begin_memory_edit",
    "end_memory_edit",
    "read_content_from_memory",
    "write_content_to_memory",
    "save_content_from_memory_to_file",
    "update_content_to_memory_from_file",
)
_TCL_PRELUDE = r"""
proc ::juart_native::call {name arguments} {
    set result [::juart_native::dispatch $name {*}$arguments]
    if {[lindex $result 0] ne "ok"} {
        return -code error [lindex $result 1]
    }
    return [lindex $result 1]
}
foreach ::juart_native::command $::juart_native::commands {
    proc ::$::juart_native::command {args} \
        "::juart_native::call $::juart_native::command \$args"
}
unset ::juart_native::command
proc ::exit {{status 0}} {
    ::juart_native::exit $status
}
# quartus_stp exits 0 for "qexit -success" and 3 for "qexit -error".
proc ::qexit {{option -success}} {
    switch -- $option {
        -success { ::juart_native::exit 0 }
        -error { ::juart_native::exit 3 }
        default { return -code error "qexit: unsupported option $option" }
    }
}
# The memory commands above are this package; no other Quartus package exists here.
package provide ::quartus::insystem_memory_edit 1.0
set ::juart_native::package_unknown [package unknown]
proc ::juart_native::package_missing {name args} {
    if {[string match ::quartus::* $name]} {
        return -code error "package $name is not available in juart's macOS memory tool"
    }
    if {$::juart_native::package_unknown ne ""} {
        uplevel #0 [list {*}$::juart_native::package_unknown $name {*}$args]
    }
}
package unknown ::juart_native::package_missing
# Prints the message: on stderr for -type error, otherwise on stdout.
proc ::post_message {args} {
    set type info
    set words {}
    for {set index 0} {$index < [llength $args]} {incr index} {
        set word [lindex $args $index]
        if {$word eq "-type" && $index + 1 < [llength $args]} {
            set type [lindex $args [incr index]]
        } else {
            lappend words $word
        }
    }
    if {[llength $words] != 1 ||
            $type ni {info extra_info warning critical_warning error}} {
        return -code error "post_message: expected ?-type\
            info|extra_info|warning|critical_warning|error? message"
    }
    puts [expr {$type eq "error" ? "stderr" : "stdout"}] [lindex $words 0]
}
fconfigure stdout -buffering line
fconfigure stderr -buffering line
"""


class ToolError(Exception):
    """A command failure reported to the Tcl script as an ``ERROR:`` result."""


class _Exit(BaseException):
    pass


def _integer(value: str, option: str) -> int:
    text = value.strip()
    try:
        number = int(text, 16) if text[:2].lower() == "0x" else int(text, 10)
    except ValueError:
        raise ToolError(f"Option {option} requires an integer, got '{value}'.") from None
    if number < 0:
        raise ToolError(f"Option {option} must not be negative.")
    return number


def _options(
    command: str, arguments: tuple[str, ...], values: set[str], flags: set[str], required: set[str]
) -> dict[str, str | bool]:
    parsed: dict[str, str | bool] = {}
    index = 0
    while index < len(arguments):
        option = arguments[index]
        name = option[1:] if option.startswith("-") else None
        if name in values:
            if index + 1 >= len(arguments):
                raise ToolError(f"{command}: option -{name} requires a value.")
            parsed[name] = arguments[index + 1]
            index += 2
        elif name in flags:
            parsed[name] = True
            index += 1
        else:
            raise ToolError(f"{command}: unknown option or argument '{option}'.")
    missing = sorted(required - set(parsed))
    if missing:
        raise ToolError(f"{command}: missing required option -{missing[0]}.")
    return parsed


class Native:
    """Hardware state behind the Tcl commands; one cable is open at a time."""

    def __init__(
        self,
        deadline: float,
        *,
        enumerate_cables: Callable[[float], list[str]] | None = None,
        connect: Callable[[str, float], object] | None = None,
    ):
        self.deadline = deadline
        self._enumerate = enumerate_cables or self._native_enumerate
        self._connect = connect or self._native_connect
        self._transport = None
        self._chain = None
        self._hardware: str | None = None
        self._edit: tuple[str, int, list[ismce.MemoryInstance]] | None = None
        # The latest list get_editable_mem_instances returned per (hardware, device):
        # an edit started on that device must see exactly the instances listed.
        self._listed: dict[tuple[str, int], list[ismce.MemoryInstance]] = {}

    # Production hardware hooks -------------------------------------------------
    def _native_enumerate(self, deadline: float) -> list[str]:
        from . import _macos_usbblaster as usb
        from ._macos_worker import cable_id

        names = [
            cable_id(item)
            for item in usb.enumerate_cables(deadline=deadline)
            if item.pid in usb.UsbBlaster._PIDS
        ]
        if len(set(names)) != len(names):
            raise ToolError("Duplicate physical cable identities in discovery.")
        return names

    def _native_connect(self, hardware: str, deadline: float):
        from . import _macos_jtag as jtag
        from . import _macos_usbblaster as usb
        from ._macos_worker import cable_id

        matches = [
            item
            for item in usb.enumerate_cables(deadline=deadline)
            if item.pid in usb.UsbBlaster._PIDS and cable_id(item) == hardware
        ]
        if len(matches) != 1:
            raise ToolError("The specified hardware is not found.")
        self._transport = usb.UsbBlaster(_resolved=matches[0], deadline=deadline)
        if cable_id(self._transport.descriptor) != hardware:
            raise ToolError("Cable identity changed during open.")
        return jtag.JtagChain(self._transport)

    # Helpers -------------------------------------------------------------------
    def _command_deadline(self, timeout_ms: str | bool | None = None) -> float:
        # An explicit -timeout bounds one command; otherwise the operation deadline
        # (the runner's memory timeout) bounds it, so large memories are not cut short.
        now = time.monotonic()
        deadline = self.deadline
        if isinstance(timeout_ms, str):
            deadline = min(deadline, now + _integer(timeout_ms, "-timeout") / 1000)
        if deadline <= now:
            raise ToolError("Memory operation deadline expired.")
        if self._transport is not None:
            self._transport.set_deadline(deadline)
        return deadline

    def close(self) -> None:
        transport, self._transport, self._chain, self._hardware = self._transport, None, None, None
        if transport is not None:
            from . import _macos_jtag as jtag

            jtag.release(transport)
            transport.close()

    def _chain_for(self, hardware: str):
        transport = self._transport
        if transport is not None and getattr(transport, "_opened", True) is False:
            # A failed transfer closes the cable; the next command reconnects.
            self.close()
        if self._hardware != hardware:
            if hardware not in self._enumerate(self._command_deadline()):
                raise ToolError("The specified hardware is not found.")
            self.close()
            self._chain = self._connect(hardware, self._command_deadline())
            self._hardware = hardware
        return self._chain

    def _device_names(self, hardware: str) -> list[str]:
        if self._edit is not None and hardware != self._edit[0]:
            raise ToolError(
                "A memory edit sequence is active on different hardware. End the memory edit first."
            )
        chain = self._chain_for(hardware)
        return [
            f"@{number}: {_DEVICE_NAMES.get(idcode, 'JTAG device')} (0x{idcode:08X})"
            for number, idcode in enumerate(chain.devices, start=1)
        ]

    def _device(self, hardware: str, device: str) -> int:
        names = self._device_names(hardware)
        if device not in names:
            raise ToolError("The specified device is not found.")
        return names.index(device) + 1

    def _scan(self, hardware: str, device: str) -> tuple[int, list[ismce.MemoryInstance]]:
        number = self._device(hardware, device)
        deadline = self._command_deadline()
        access = ismce.MemoryNodeAccess(self._chain, number)
        instances = access.instances()
        if time.monotonic() >= deadline:
            raise ToolError("Memory operation deadline expired.")
        return number, instances

    def _instance(self, value: str | bool) -> tuple[ismce.MemoryNodeAccess, ismce.MemoryInstance]:
        """Resolve an edit's instance; _verified() proves it again right before data scans."""
        if self._edit is None:
            raise ToolError("A memory edit sequence has not been started.")
        index = _integer(str(value), "-instance_index")
        hardware, number, instances = self._edit
        if index >= len(instances):
            raise ToolError("The specified editable memory instance index is invalid.")
        previous = self._chain
        chain = self._chain_for(hardware)
        access = ismce.MemoryNodeAccess(chain, number)
        if chain is not previous:
            # Reconnected after a failed transfer: the edit stays valid only for the
            # same device and memory instances.
            self._command_deadline()
            if len(chain.devices) < number or access.instances() != instances:
                raise ToolError("Editable memory instances changed after reconnecting.")
        instance = instances[index]
        try:
            # One bound, before any data scan, on every read, content string, parsed
            # file and dump a command can build from the device-reported geometry.
            _memfile.check_dump_size(instance.width, instance.depth)
        except _memfile.MemoryFileError as exc:
            raise ToolError(f"The memory instance is too large for this tool: {exc}.") from None
        return access, instance

    def _verified(self, access: ismce.MemoryNodeAccess, instance: ismce.MemoryInstance) -> None:
        # Re-read this node's description (one node, not a full scan) immediately before
        # its data scans, after any input processing: a changed SLD topology must never
        # let a stale index reach a different memory.
        if access.describe(instance.node) != instance:
            raise ToolError(
                f"Editable memory instance {instance.index} changed during the memory edit "
                "sequence."
            )

    def _read_words(
        self, parsed, start: int, count: int, resolved=None
    ) -> tuple[ismce.MemoryInstance, list[int]]:
        access, instance = resolved or self._instance(parsed["instance_index"])
        deadline = self._command_deadline(parsed.get("timeout"))
        self._verified(access, instance)
        return instance, access.read(instance, start, count, deadline=deadline)

    def _write_words(self, parsed, start: int, words: list[int], resolved=None) -> int:
        access, instance = resolved or self._instance(parsed["instance_index"])
        deadline = self._command_deadline(parsed.get("timeout"))
        # Refusals before any data scan are plain errors, not partial writes.
        access.check_write(instance, start, words)
        self._verified(access, instance)
        written = 0

        def progress(count: int) -> None:
            nonlocal written
            written = count

        try:
            return access.write(instance, start, words, deadline=deadline, progress=progress)
        except Exception as exc:
            raise ToolError(
                f"Memory write stopped after {written} of {len(words)} words: {exc}. "
                "Memory may be partially modified."
            ) from exc

    # Tcl commands ----------------------------------------------------------------
    def get_hardware_names(self, *arguments: str):
        _options("get_hardware_names", arguments, set(), set(), set())
        return tuple(self._enumerate(self._command_deadline()))

    def get_device_names(self, *arguments: str):
        parsed = _options(
            "get_device_names", arguments, {"hardware_name"}, set(), {"hardware_name"}
        )
        return tuple(self._device_names(str(parsed["hardware_name"])))

    def get_editable_mem_instances(self, *arguments: str):
        parsed = _options(
            "get_editable_mem_instances",
            arguments,
            {"hardware_name", "device_name"},
            set(),
            {"hardware_name", "device_name"},
        )
        hardware, device = str(parsed["hardware_name"]), str(parsed["device_name"])
        if self._edit is not None and (hardware, self._device(hardware, device)) != (
            self._edit[0],
            self._edit[1],
        ):
            raise ToolError(
                "get_editable_mem_instances is called within a memory edit sequence for a "
                "different device. End the memory edit first."
            )
        number, instances = self._scan(hardware, device)
        self._listed[(hardware, number)] = instances
        return tuple(tuple(item.record()) for item in instances)

    def begin_memory_edit(self, *arguments: str):
        parsed = _options(
            "begin_memory_edit",
            arguments,
            {"hardware_name", "device_name"},
            set(),
            {"hardware_name", "device_name"},
        )
        if self._edit is not None:
            raise ToolError(
                "A memory edit sequence has been started. End it first before starting another one."
            )
        hardware = str(parsed["hardware_name"])
        number, instances = self._scan(hardware, str(parsed["device_name"]))
        listed = self._listed.get((hardware, number))
        if listed is not None and listed != instances:
            # Indexes come from the listing (and the guard approved that listing).
            raise ToolError(
                "Editable memory instances changed since they were listed. List them again "
                "before starting a memory edit."
            )
        self._edit = (hardware, number, instances)
        return ""

    def end_memory_edit(self, *arguments: str):
        _options("end_memory_edit", arguments, set(), set(), set())
        if self._edit is None:
            raise ToolError("A memory edit sequence has not been started.")
        self._edit = None
        return ""

    def read_content_from_memory(self, *arguments: str):
        parsed = _options(
            "read_content_from_memory",
            arguments,
            {"instance_index", "start_address", "word_count", "timeout"},
            {"content_in_hex"},
            {"instance_index", "start_address", "word_count"},
        )
        start = _integer(str(parsed["start_address"]), "-start_address")
        count = _integer(str(parsed["word_count"]), "-word_count")
        instance, words = self._read_words(parsed, start, count)
        width = instance.width
        # Highest address first, MSB first; joined in linear time (no big-integer shifts).
        content = "".join(format(word, f"0{width}b") for word in reversed(words))
        if parsed.get("content_in_hex"):
            return format(int(content, 2), "0{}X".format((len(content) + 3) // 4))
        return content

    def write_content_to_memory(self, *arguments: str):
        parsed = _options(
            "write_content_to_memory",
            arguments,
            {"instance_index", "start_address", "word_count", "content", "timeout"},
            {"content_in_hex"},
            {"instance_index", "start_address", "word_count", "content"},
        )
        start = _integer(str(parsed["start_address"]), "-start_address")
        count = _integer(str(parsed["word_count"]), "-word_count")
        resolved = self._instance(parsed["instance_index"])
        instance = resolved[1]
        width = instance.width
        bits = width * count
        content = str(parsed["content"])
        mismatch = ToolError(
            "Data specified in the string does not match the number of bits to update the "
            "memory of the specified number of words."
        )
        hexadecimal = parsed.get("content_in_hex")
        if hexadecimal:
            if len(content) != (bits + 3) // 4 or not _HEX_DIGITS.fullmatch(content):
                raise mismatch
        elif len(content) != bits or set(content) - {"0", "1"}:
            raise mismatch
        if count == 0:
            raise mismatch
        # Refuse an out-of-range request before building any word list from it.
        ismce.MemoryNodeAccess._range(instance, start, count)
        if hexadecimal:
            value = int(content, 16)
            if value >> bits:
                raise mismatch
            content = format(value, f"0{bits}b")
        # Address start + index holds the index-th width-bit group from the right.
        words = [
            int(content[bits - width * (index + 1) : bits - width * index], 2)
            for index in range(count)
        ]
        return self._write_words(parsed, start, words, resolved)

    def save_content_from_memory_to_file(self, *arguments: str):
        parsed = _options(
            "save_content_from_memory_to_file",
            arguments,
            {"instance_index", "mem_file_path", "mem_file_type", "timeout"},
            set(),
            {"instance_index", "mem_file_path", "mem_file_type"},
        )
        suffix = self._suffix(parsed["mem_file_type"])
        resolved = self._instance(parsed["instance_index"])
        instance = resolved[1]
        _, words = self._read_words(parsed, 0, instance.depth, resolved)
        data = _memfile.serialize(words, suffix, instance.width)
        try:
            Path(str(parsed["mem_file_path"])).write_bytes(data)
        except OSError as exc:
            raise ToolError(f"The specified memory file cannot be written to: {exc}") from exc
        return ""

    def update_content_to_memory_from_file(self, *arguments: str):
        parsed = _options(
            "update_content_to_memory_from_file",
            arguments,
            {"instance_index", "mem_file_path", "mem_file_type", "timeout"},
            set(),
            {"instance_index", "mem_file_path", "mem_file_type"},
        )
        suffix = self._suffix(parsed["mem_file_type"])
        resolved = self._instance(parsed["instance_index"])
        instance = resolved[1]
        # The codec's limit, read when the command runs: one more byte proves the excess.
        limit = _memfile.MAX_FILE_BYTES
        try:
            with open(str(parsed["mem_file_path"]), "rb") as source:
                data = source.read(limit + 1)
        except OSError as exc:
            raise ToolError(f"The specified memory file cannot be opened: {exc}") from exc
        if len(data) > limit:
            raise ToolError("The specified memory file is too large.")
        try:
            words = _memfile.parse(data, suffix, instance.width, instance.depth)
        except _memfile.MemoryFileError as exc:
            raise ToolError(
                "The specified memory file cannot be read because the content is corrupt or the "
                f"configuration does not match the memory to be updated: {exc}"
            ) from exc
        self._write_words(parsed, 0, words, resolved)
        return ""

    @staticmethod
    def _suffix(value: str | bool) -> str:
        kind = str(value).lower()
        if kind not in {"mif", "hex"}:
            raise ToolError("The specified file type is either invalid or unsupported.")
        return "." + kind


class Tool:
    """Evaluate the guard and memory script with native commands installed."""

    def __init__(
        self,
        native: Native,
        tcl_factory: Callable[[], object] | None = None,
        *,
        hard_exit: bool = False,
    ):
        self.native = native
        self.hard_exit = hard_exit
        self.exit_status: int | None = None
        if tcl_factory is None:
            import tkinter

            tcl_factory = tkinter.Tcl
        self.tcl = tcl_factory()
        self.tcl.eval("namespace eval ::juart_native {}")
        self.tcl.createcommand("::juart_native::dispatch", self._dispatch)
        self.tcl.createcommand("::juart_native::exit", self._exit)

    def _dispatch(self, name: str, *arguments: str):
        if self.exit_status is not None:
            return ("error", "The script has exited.")
        if name not in _COMMANDS:
            return ("error", f"Unknown memory command {name}.")
        try:
            return ("ok", getattr(self.native, name)(*arguments))
        except ToolError as exc:
            return ("error", f"ERROR: {exc}")
        except TimeoutError as exc:
            return ("error", f"ERROR: {exc or 'Memory operation timed out.'}")
        except ismce.MemoryNodeError as exc:
            return ("error", f"ERROR: {exc}")
        except ismce.ProtocolError as exc:
            return ("error", f"ERROR: JTAG communication error is detected: {exc}")
        except _memfile.MemoryFileError as exc:
            return ("error", f"ERROR: {exc}")
        except OSError as exc:
            return ("error", f"ERROR: JTAG communication error is detected: {exc}")
        except Exception as exc:  # never surface an empty Tcl error
            return ("error", f"ERROR: {type(exc).__name__}: {exc}")

    def _exit(self, status: str = "0"):
        # Tcl's exit never returns: the first call decides the status, and later
        # output from enclosing catch handlers is discarded.
        if self.exit_status is None:
            try:
                self.exit_status = int(status)
            except ValueError:
                self.exit_status = 1
            if self.hard_exit:
                # Like tclsh/quartus_stp: exit ends the process even inside catch.
                try:
                    self.tcl.eval("flush stdout; flush stderr")
                finally:
                    self.native.close()
                    sys.stdout.flush()
                    os._exit(self.exit_status)
            self.tcl.eval("proc ::puts {args} {}")
        raise _Exit(self.exit_status)

    def run(self, guard: str, arguments: list[str]) -> int:
        tcl = self.tcl
        tcl.call("set", "::juart_native::commands", _COMMANDS)
        tcl.eval(_TCL_PRELUDE)
        tcl.call("set", "::argv0", guard)
        tcl.call("set", "::argv", tuple(arguments))
        tcl.call("set", "::argc", len(arguments))
        try:
            tcl.call("source", guard)
        except Exception as exc:  # TclError, or an error raised from a Python callback
            if self.exit_status is None:
                message = str(exc) or "Tcl evaluation failed."
                tcl.call("puts", "stderr", f"juart memory tool: {message}")
                self.exit_status = 1
        finally:
            try:
                tcl.eval("flush stdout; flush stderr")
            except Exception:
                pass
        return 0 if self.exit_status is None else self.exit_status


def _watch_parent() -> None:
    # The parent keeps stdin open for the tool's lifetime; EOF means it is gone.
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    os._exit(125)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 7:
        print("Usage: _macos_memory <timeout> <guard> <script> <instance> <file> <cable> <device>")
        return 2
    try:
        timeout = float(args[0])
        if not 0 < timeout <= MAX_TIMEOUT:
            raise ValueError
    except ValueError:
        print("Invalid memory tool timeout.")
        return 2
    # Hard stop slightly after the parent's own timeout. A thread, not a signal
    # handler, so it also fires while the main thread is inside Tcl or a ctypes call.
    watchdog = threading.Timer(timeout + 2.0, os._exit, (124,))
    watchdog.daemon = True
    watchdog.start()
    threading.Thread(target=_watch_parent, daemon=True).start()
    native = Native(time.monotonic() + timeout)
    try:
        try:
            tool = Tool(native, hard_exit=True)
        except Exception as exc:  # ImportError, or TclError when Tcl cannot initialize
            print(
                "juart memory tool: this Python has no usable Tcl (tkinter); run juart with a "
                f"Python that includes tkinter, such as a uv-managed Python ({exc})"
            )
            return 3
        status = tool.run(args[1], args[2:])
    finally:
        native.close()
    sys.stdout.flush()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
