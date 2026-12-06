"""Private JSONL worker. This is the only module that calls vendor native code."""

import ctypes
import json
import os
import sys
import threading
import time
from dataclasses import asdict
from typing import Callable

from .base import Target, TransportError
from .quartus import WORKER_PARENT_ENV, _installation

# After the parent is gone, time left for the end-of-input path and the native close.
ORPHAN_GRACE = 5.0
ORPHANED_STATUS = 126

# C++ export names and ABI from jtag_atlantic.h (cdecl on both supported hosts).
_SYMBOLS = {
    "open": ("_Z17jtagatlantic_openPKciiS0_", "?jtagatlantic_open@@YAPEAUJTAGATLANTIC@@PEBDHH0@Z"),
    "read": (
        "_Z17jtagatlantic_readP12JTAGATLANTICPcj",
        "?jtagatlantic_read@@YAHPEAUJTAGATLANTIC@@PEADI@Z",
    ),
    "write": (
        "_Z18jtagatlantic_writeP12JTAGATLANTICPKcj",
        "?jtagatlantic_write@@YAHPEAUJTAGATLANTIC@@PEBDI@Z",
    ),
    "close": (
        "_Z18jtagatlantic_closeP12JTAGATLANTIC",
        "?jtagatlantic_close@@YAXPEAUJTAGATLANTIC@@@Z",
    ),
    "flush": (
        "_Z18jtagatlantic_flushP12JTAGATLANTIC",
        "?jtagatlantic_flush@@YAHPEAUJTAGATLANTIC@@@Z",
    ),
    "get_info": (
        "_Z21jtagatlantic_get_infoP12JTAGATLANTICPPKcPiS4_",
        "?jtagatlantic_get_info@@YAXPEAUJTAGATLANTIC@@PEAPEBDPEAH2@Z",
    ),
    "get_error": (
        "_Z22jtagatlantic_get_errorPPKc",
        "?jtagatlantic_get_error@@YA?AW4JATL_ERROR@@PEAPEBD@Z",
    ),
}
_SIGNATURES = {
    "open": ([ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_char_p], ctypes.c_void_p),
    "read": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], ctypes.c_int),
    "write": ([ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint], ctypes.c_int),
    "close": ([ctypes.c_void_p], None),
    "flush": ([ctypes.c_void_p], ctypes.c_int),
    "get_info": (
        [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_char_p),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ],
        None,
    ),
    "get_error": ([ctypes.POINTER(ctypes.c_char_p)], ctypes.c_int),
}
_ERRORS = {
    -1: (
        "server",
        "Unable to connect to the local JTAG server; start/check the Quartus JTAG server.",
    ),
    -2: ("target", "Multiple cables available; specify an exact --cable."),
    -3: ("driver", "Cable unavailable; check its OS driver, permissions and JTAG server."),
    -4: ("driver", "Cable unplugged; reconnect it and check its OS driver."),
    -5: ("connection", "JTAG board unavailable; check board power and cable connection."),
    -6: ("contention", "UART is already owned by another program"),
    -7: ("target", "Multiple UARTs available; specify --device and --instance."),
    -8: ("target", "No UART matches --device and --instance; check the existing FPGA design."),
    -9: ("library", "UART incompatible with this Quartus library version."),
}


class NativeUART:
    def __init__(self, library, system: str):
        self.functions = {}
        for name, symbols in _SYMBOLS.items():
            function = library[symbols[system == "Windows"]]
            function.argtypes, function.restype = _SIGNATURES[name]
            self.functions[name] = function
        self.handle = None
        self._dependencies = []

    @classmethod
    def load(cls, root: str):
        installation = _installation(root)
        directories = []
        try:
            if installation.system == "Windows":
                directories.append(os.add_dll_directory(str(installation.directory)))
                # LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS.
                options = {"winmode": 0x100 | 0x1000}
            else:
                options = {"mode": ctypes.RTLD_GLOBAL}
            client = ctypes.CDLL(str(installation.client), **options)
            library = ctypes.CDLL(str(installation.atlantic), **options)
            native = cls(library, installation.system)
            native._dependencies = [client, library, *directories]
            return native
        except (OSError, AttributeError, KeyError) as exc:
            for directory in directories:
                directory.close()
            raise TransportError(
                f"Cannot load Quartus x64 native libraries: {exc}. Check matching Python/library architecture and installed native dependencies.",
                code="library",
            ) from exc

    def _require_open(self):
        if self.handle is None:
            raise TransportError("Quartus transport is closed.", code="closed")
        return self.handle

    def connect(self, target: Target) -> dict:
        if not target.cable or target.device is None or target.instance is None:
            raise TransportError(
                "Native open requires a fully resolved cable, device and instance.", code="target"
            )
        self.handle = self.functions["open"](
            target.cable.encode("utf-8"), target.device, target.instance, b"juart"
        )
        if not self.handle:
            self.handle = None
            owner = ctypes.c_char_p()
            number = self.functions["get_error"](ctypes.byref(owner))
            code, message = _ERRORS.get(
                number, ("native", f"JTAG Atlantic open failed with error {number}.")
            )
            if number == -6 and owner.value:
                message += ": " + owner.value.decode("utf-8", "replace")
            raise TransportError(message, code=code)
        try:
            cable = ctypes.c_char_p()
            device, instance = ctypes.c_int(), ctypes.c_int()
            self.functions["get_info"](
                self.handle, ctypes.byref(cable), ctypes.byref(device), ctypes.byref(instance)
            )
            actual = Target(
                cable.value.decode("utf-8", "replace") if cable.value else None,
                device.value,
                instance.value,
            )
            if actual != target:
                raise TransportError(
                    f"Native target {actual!r} does not match requested {target!r}.",
                    code="target_mismatch",
                )
            return asdict(actual)
        except BaseException:
            self.close()
            raise

    def read(self, length: int) -> str:
        handle = self._require_open()
        if type(length) is not int or not 0 < length <= 1024 * 1024:
            raise ValueError("Invalid read length")
        buffer = ctypes.create_string_buffer(length)
        count = self.functions["read"](handle, buffer, length)
        if count < 0:
            raise TransportError("JTAG UART connection broken during read.", code="connection")
        if count > length:
            raise TransportError("Native read returned an invalid byte count.", code="native")
        return buffer.raw[:count].hex()

    def write(self, data: bytes, progress: Callable[[int], None]) -> int:
        handle = self._require_open()
        count = self.functions["write"](handle, data, len(data))
        if not 0 <= count <= len(data):
            raise TransportError(
                "JTAG UART connection broken or invalid native write count.",
                code="connection",
                uncertain=True,
            )
        # Commit the accepted prefix to the parent before a potentially blocking flush.
        progress(count)
        try:
            if count:
                # The header documents waiting for drain, not numeric return semantics.
                self.functions["flush"](handle)
        except Exception as exc:
            raise TransportError(
                f"Quartus flush failed: {exc}", code="native", uncertain=True, accepted=count
            ) from exc
        return count

    def close(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            self.functions["close"](handle)


def serve(input_stream, output_stream) -> None:
    native = None

    def send(response):
        output_stream.write(json.dumps(response) + "\n")
        output_stream.flush()

    try:
        for line in input_stream:
            request = {}
            try:
                request = json.loads(line)
                sequence = request["id"]
                operation = request["op"]
                if operation == "connect":
                    if native is not None:
                        native.close()
                    native = NativeUART.load(request["root"])
                    result = native.connect(Target(**request["target"]))
                elif native is None:
                    raise TransportError("Quartus worker is not connected.", code="closed")
                elif operation == "read":
                    result = native.read(request["length"])
                elif operation == "write":
                    data = bytes.fromhex(request["data"])
                    result = native.write(
                        data,
                        lambda count: send(
                            {"id": sequence, "event": "accepted", "accepted": count}
                        ),
                    )
                elif operation == "close":
                    native.close()
                    send({"id": sequence, "ok": True, "result": None})
                    return
                else:
                    raise ValueError("Unknown worker operation")
                send({"id": sequence, "ok": True, "result": result})
            except Exception as exc:
                send(
                    {
                        "id": request.get("id"),
                        "ok": False,
                        "error": {
                            "message": str(exc),
                            "code": getattr(exc, "code", "native"),
                        },
                    }
                )
    finally:
        if native is not None:
            native.close()


def _watch_parent(parent: int, grace: float = ORPHAN_GRACE, interval: float = 0.2) -> None:
    """End the process soon after its parent is gone, whatever the main thread does.

    The worker runs in its own session, so no terminal signal follows a killed
    parent to it. End of input ends an idle worker; this thread also ends one that
    is blocked inside a native call, which would otherwise keep the UART and the
    hardware lease.
    """
    while os.getppid() == parent:
        time.sleep(interval)
    time.sleep(grace)
    os._exit(ORPHANED_STATUS)


def main() -> None:
    # A reparented process sees a new parent ID only on POSIX; on Windows the
    # worker stays in its console's reach and ends with its input.
    if os.name == "posix" and os.environ.get(WORKER_PARENT_ENV, "").isdecimal():
        threading.Thread(
            target=_watch_parent, args=(int(os.environ[WORKER_PARENT_ENV]),), daemon=True
        ).start()
    # Vendor stdout diagnostics must never corrupt the JSONL protocol channel.
    protocol_fd = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    with os.fdopen(protocol_fd, "w", encoding="utf-8", buffering=1) as output:
        serve(sys.stdin, output)


if __name__ == "__main__":
    main()
