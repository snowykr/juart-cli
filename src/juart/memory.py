"""External teacher memory tools with exclusive, bounded child ownership."""

from __future__ import annotations

import asyncio
import codecs
import math
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from juart._memory_owner import MemoryOwner, reconcile
from juart.backends.base import Target, TransportError
from juart.backends.quartus import Installation, _environment, _installation

_OUTPUT_LIMIT = 1024 * 1024
_SPAWN_RELEASE_TIMEOUT = 1.0
_GUARD = Path(__file__).with_name("_memory_guard.tcl")


@dataclass(frozen=True)
class MemoryRequest:
    operation: str
    instance: str
    filename: Path
    script: Path
    executable: Path
    installation: Installation


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Wait after identity-safe containment termination; never signal by PID again."""
    try:
        await asyncio.wait_for(process.wait(), 1.0)
    except (TimeoutError, OSError) as exc:
        raise TransportError(
            f"Cannot confirm release of memory child PID {process.pid}; retry disconnect.",
            code="release",
        ) from exc


async def _finish(task: asyncio.Task) -> bool:
    """Finish ownership work even across repeated caller cancellation."""
    cancelled = False
    while True:
        try:
            await asyncio.shield(task)
            return cancelled
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True


class QuartusMemory:
    def __init__(
        self, root: str | None = None, hdl_dir: str | None = None, *, timeout: float = 120.0
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        self.root = root
        self.hdl_dir = hdl_dir if hdl_dir is not None else "/usr/local/lib/hdl"
        self.timeout = timeout
        self._owner: MemoryOwner | None = None
        self._started = False
        self._running: asyncio.Task | None = None
        self._spawn: asyncio.Task | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._release_lock = asyncio.Lock()
        self._temporary: Path | None = None
        self._temporary_identity: tuple[int, int] | None = None

    @property
    def busy(self) -> bool:
        return (
            self._owner is not None
            or self._running is not None
            or self._spawn is not None
            or self._process is not None
            or self._temporary is not None
        )

    @property
    def started(self) -> bool:
        return self._started or (self._owner is not None and self._owner.started)

    def _finish_owner(self) -> None:
        if self._owner is not None:
            self._started = self.started
            self._owner.finish()
            self._owner = None

    def prepare(self, operation: str, instance: str, filename: str) -> MemoryRequest:
        """Validate before UART disconnect. memget never overwrites an existing path."""
        if operation not in {"memeset", "memget"}:
            raise TransportError("Unknown memory operation.", code="memory")
        if not instance or any(char in instance for char in "*?[]\\\x00"):
            raise TransportError(
                "Memory instance must be an exact nonempty name without * ? [ ] or backslash.",
                code="memory",
            )
        try:
            if "\x00" in filename:
                raise ValueError("memory filename contains NUL")
            path = Path(filename).expanduser().absolute()
            if path.suffix not in {".mif", ".hex"}:
                raise ValueError("memory filename must end in lowercase .mif or .hex")
            if operation == "memeset":
                if not path.is_file():
                    raise ValueError("memory source must be an existing readable file")
                with path.open("rb"):
                    pass
            else:
                if not path.parent.is_dir():
                    raise ValueError("memory destination parent must be an existing directory")
                if os.path.lexists(path):
                    raise ValueError("memory destination already exists; choose a new filename")
            script = Path(self.hdl_dir).expanduser().resolve() / (
                "memset.tcl" if operation == "memeset" else "memget.tcl"
            )
            if not script.is_file():
                raise ValueError(f"teacher script not found: {script}; set --hdl-dir")
            with script.open("rb"):
                pass
            installation = _installation(self.root)
            executable = installation.directory / (
                "quartus_stp.exe" if installation.system == "Windows" else "quartus_stp"
            )
            if not executable.is_file():
                raise ValueError(f"Quartus memory tool not found: {executable}")
            with _GUARD.open("rb"):
                pass
        except (OSError, ValueError, RuntimeError) as exc:
            raise TransportError(f"Cannot prepare memory operation: {exc}", code="memory") from exc
        return MemoryRequest(operation, instance, path, script, executable, installation)

    async def _capture(self, notify: Callable[[str], None]) -> None:
        process = self._process
        assert process is not None and process.stdout is not None
        total = 0
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while chunk := await process.stdout.read(65536):
            total += len(chunk)
            if total > _OUTPUT_LIMIT:
                raise TransportError(
                    f"Quartus memory output exceeded the {_OUTPUT_LIMIT}-byte output limit.",
                    code="memory",
                )
            # The terminal's notice consumer escapes control sequences, never ANSI-renders them.
            text = decoder.decode(chunk)
            if text:
                notify(text)
        tail = decoder.decode(b"", final=True)
        if tail:
            notify(tail)
        await process.wait()

    async def _release(self) -> None:
        async with self._release_lock:
            if self._spawn is not None:
                spawn = self._spawn
                done, _ = await asyncio.wait({spawn}, timeout=_SPAWN_RELEASE_TIMEOUT)
                if not done:
                    # Creation may already own a not-yet-returned child. Keep its task.
                    raise TransportError(
                        "Cannot confirm Quartus child creation/release; retry disconnect.",
                        code="release",
                    )
                try:
                    self._process = spawn.result()
                except Exception:
                    # Failed spawning owns no process; run reports the original error.
                    pass
                self._spawn = None
                if self._owner is not None:
                    self._owner.spawned(self._process)
            self._started = self.started
            if self._owner is not None:
                self._owner.terminate()
            if self._process is not None:
                process = self._process
                # Cleanup drains without invoking user callbacks, which may have failed.
                if self._reader is not None:
                    self._reader.cancel()
                    await asyncio.gather(self._reader, return_exceptions=True)
                    self._reader = None
                if process.stdout is not None:

                    async def drain() -> None:
                        while await process.stdout.read(65536):
                            pass

                    self._reader = asyncio.create_task(drain())
                await _reap(process)
                self._process = None
            if self._reader is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self._reader), 1.0)
                except TimeoutError as exc:
                    raise TransportError(
                        "Cannot confirm Quartus output reader release; retry disconnect.",
                        code="release",
                    ) from exc
                self._reader = None
            self._finish_owner()
            try:
                self._clean_temporary()
            except OSError as exc:
                raise TransportError(
                    f"Cannot remove owned memory temporary file: {exc}", code="release"
                ) from exc

    def _clean_temporary(self) -> None:
        path = self._temporary
        if path is None:
            return
        try:
            stat = path.lstat()
            if (stat.st_dev, stat.st_ino) == self._temporary_identity:
                path.unlink()
        except FileNotFoundError:
            pass
        self._temporary = None
        self._temporary_identity = None

    async def run(
        self, request: MemoryRequest, target: Target, notify: Callable[[str], None]
    ) -> None:
        if self.busy:
            raise TransportError(
                "Memory child is still owned; retry disconnect first.", code="release"
            )
        self._started = False
        if target.device is not None and (type(target.device) is not int or target.device != 1):
            raise TransportError(
                "Memory operations require the sole device (device 1).", code="target"
            )
        self._running = asyncio.current_task()
        try:
            owner = MemoryOwner()
            owner.acquire()
            self._owner = owner
            filename = request.filename
            if request.operation == "memget":
                descriptor, name = tempfile.mkstemp(
                    prefix=".juart-memory-", suffix=filename.suffix, dir=filename.parent
                )
                self._temporary = Path(name)
                try:
                    stat = os.fstat(descriptor)
                    self._temporary_identity = (stat.st_dev, stat.st_ino)
                finally:
                    os.close(descriptor)
                filename = self._temporary
            async with asyncio.timeout(self.timeout):
                argv, launch_kwargs = owner.launch(
                    [
                        str(request.executable),
                        "-t",
                        str(_GUARD),
                        str(request.script),
                        request.instance,
                        str(filename),
                        target.cable or "",
                        "" if target.device is None else str(target.device),
                    ],
                    _environment(request.installation),
                )
                self._spawn = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        *argv,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        **launch_kwargs,
                    )
                )
                self._process = await asyncio.shield(self._spawn)
                self._spawn = None
                owner.spawned(self._process)
                self._reader = asyncio.create_task(self._capture(notify))
                await asyncio.shield(self._reader)
                if self._process.returncode != 0:
                    raise TransportError(
                        f"Quartus memory operation failed (exit {self._process.returncode}).",
                        code="memory",
                    )
                self._process = None
                self._reader = None
            if request.operation == "memget":
                assert self._temporary is not None
                stat = self._temporary.lstat()
                if (stat.st_dev, stat.st_ino) != self._temporary_identity:
                    raise TransportError(
                        "Memory output temporary file was replaced.", code="memory"
                    )
                # Atomic no-replace publication on native Windows and Linux. A destination
                # created since prepare() is never clobbered, unlike os.replace/rename.
                os.link(self._temporary, request.filename)
                self._clean_temporary()
        except BaseException as exc:
            cleanup = asyncio.create_task(self._release())
            cancelled = await _finish(cleanup)
            if isinstance(exc, asyncio.CancelledError) or cancelled:
                raise asyncio.CancelledError() from exc
            if isinstance(exc, TransportError):
                raise
            if isinstance(exc, TimeoutError):
                raise TransportError("Quartus memory operation timed out.", code="timeout") from exc
            if isinstance(exc, Exception):
                raise TransportError(
                    f"Quartus memory operation failed: {exc}", code="memory"
                ) from exc
            raise
        else:
            self._finish_owner()
        finally:
            self._started = self.started
            self._running = None

    async def close(self) -> str | None:
        running = self._running
        cancelled = False
        if running is not None and running is not asyncio.current_task():
            running.cancel()

            # Observe run's result without cancelling its shielded ownership cleanup.
            async def observe() -> None:
                await asyncio.gather(running, return_exceptions=True)

            cancelled = await _finish(asyncio.create_task(observe()))
        cancelled = await _finish(asyncio.create_task(self._release())) or cancelled
        if cancelled:
            raise asyncio.CancelledError()
        return reconcile()
