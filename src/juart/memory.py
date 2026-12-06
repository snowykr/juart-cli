"""Memory tools (Quartus or native macOS) with exclusive, bounded child ownership."""

from __future__ import annotations

import asyncio
import codecs
import math
import os
import platform
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from juart import _memfile
from juart._memory_owner import LeasedToolOwner, MemoryOwner, reconcile
from juart._private_temp import private_temporary_directory
from juart.backends.base import Target, TransportError
from juart.backends.quartus import Installation, _environment, _installation

_OUTPUT_LIMIT = 1024 * 1024
_COPY_CHUNK_SIZE = 65536
_SPAWN_RELEASE_TIMEOUT = 1.0
_GUARD = Path(__file__).with_name("_memory_guard.tcl")


@dataclass(frozen=True)
class MemoryRequest:
    operation: str
    instance: str
    filename: Path
    input_filename: Path
    script: Path
    executable: Path
    installation: Installation | None
    # POSIX permission bits for a published memget dump; None leaves the file as created.
    mode: int | None = None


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
        self.hdl_dir = (
            hdl_dir
            if hdl_dir is not None
            else Path(__file__).resolve().parent / "examples" / "scripts"
        )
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
        self._output_directory: tempfile.TemporaryDirectory | None = None
        self._output_directory_identity: tuple[int, int] | None = None
        self._publication: Path | None = None
        self._publication_identity: tuple[int, int] | None = None
        self._prepared: MemoryRequest | None = None
        self._snapshot: tempfile.TemporaryDirectory | None = None

    @property
    def busy(self) -> bool:
        return (
            self._owner is not None
            or self._running is not None
            or self._spawn is not None
            or self._process is not None
            or self._temporary is not None
            or self._output_directory is not None
            or self._publication is not None
        )

    @property
    def started(self) -> bool:
        return self._started or (self._owner is not None and self._owner.started)

    def _finish_owner(self) -> None:
        if self._owner is not None:
            self._started = self.started
            self._owner.finish()
            self._owner = None

    def _tool(self) -> tuple[Path, Installation | None]:
        """Resolve the native memory tool; raise ValueError when it is unavailable."""
        if platform.system() == "Darwin":
            raise TransportError(
                "Quartus memory tools are unsupported on macOS; UART remains connected. "
                "Use the macos driver for native memory access.",
                code="unsupported",
            )
        installation = _installation(self.root)
        executable = installation.directory / (
            "quartus_stp.exe" if installation.system == "Windows" else "quartus_stp"
        )
        if not executable.is_file():
            raise ValueError(f"Quartus memory tool not found: {executable}")
        return executable, installation

    def _new_owner(self):
        return MemoryOwner()

    def _command(
        self, request: MemoryRequest, filename: Path, target: Target
    ) -> tuple[list[str], dict]:
        assert request.installation is not None
        return (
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

    # Quartus never reads stdin; the macOS tool treats stdin EOF as owner loss.
    _STDIN = asyncio.subprocess.DEVNULL
    _LABEL = "Quartus memory"
    TOOL_NAME = "Quartus memory tool"
    # Largest dump published and largest memeset input snapshotted, in bytes; None
    # leaves the vendor tool's files unbounded.
    _PUBLISH_LIMIT: int | None = None
    _INPUT_LIMIT: int | None = None

    def prepare(self, operation: str, instance: str, filename: str) -> MemoryRequest:
        """Capture input before UART disconnect; never overwrite a memget destination."""
        if self.busy:
            raise TransportError(
                "Memory child is still owned; retry disconnect first.", code="release"
            )
        if self._prepared is not None or self._snapshot is not None:
            raise TransportError(
                "A memory request is already prepared; discard it first.", code="memory"
            )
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
            if operation == "memget":
                if not path.parent.is_dir():
                    raise ValueError("memory destination parent must be an existing directory")
                if os.path.lexists(path):
                    raise ValueError("memory destination already exists; choose a new filename")
            script = Path(self.hdl_dir).expanduser().resolve() / (
                "memset.tcl" if operation == "memeset" else "memget.tcl"
            )
            if not script.is_file():
                raise ValueError(
                    f"memory script not found: {script}; check installation or --hdl-dir"
                )
            with script.open("rb"):
                pass
            executable, installation = self._tool()
            with _GUARD.open("rb"):
                pass
            input_filename = path
            mode = None
            if operation == "memeset":
                input_filename = self._snapshot_input(path)
            else:
                mode = self._probe_destination(path.parent)
            request = MemoryRequest(
                operation, instance, path, input_filename, script, executable, installation, mode
            )
        except BaseException as exc:
            self._clean_snapshot()
            if isinstance(exc, (OSError, ValueError, RuntimeError)):
                raise TransportError(
                    f"Cannot prepare memory operation: {exc}", code="memory"
                ) from exc
            raise
        self._prepared = request
        return request

    def _probe_destination(self, directory: Path) -> int | None:
        """Prove before the hardware read that a dump can be published in ``directory``.

        Publication hard-links a temporary file to the destination name inside this
        directory, so the probe links two private names there and removes both. The
        probe file is created as a tool would create its output, so its mode is the
        umask default that the published dump is given; the umask itself is never changed.
        """
        source = directory / f".juart-memory-{os.urandom(8).hex()}.probe"
        link = source.with_suffix(".probe-link")
        try:
            descriptor = os.open(
                source,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                0o666,
            )
        except OSError as exc:
            raise ValueError(
                f"cannot create files in memory destination directory {directory}: "
                f"{exc.strerror or exc}"
            ) from exc
        identity = None
        linked = False
        try:
            try:
                current = os.fstat(descriptor)
                identity = (current.st_dev, current.st_ino)
                try:
                    # As in publication: the source is still open and symlinks are not followed.
                    os.link(source, link, follow_symlinks=False)
                    linked = True
                except OSError as exc:
                    raise ValueError(
                        f"cannot create a hard link in memory destination directory "
                        f"{directory} ({exc.strerror or exc}); its filesystem must support "
                        "hard links"
                    ) from exc
            finally:
                os.close(descriptor)
        finally:
            # Remove only our own entries; a failed link created none under that name.
            for path in (link, source) if linked else (source,):
                if self._matches_file(path, identity):
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
        return None if os.name == "nt" else current.st_mode & 0o777

    def _snapshot_input(self, path: Path) -> Path:
        # Open once, then validate the opened object rather than a prior pathname lookup.
        # Nonblocking open lets us reject FIFOs without waiting for a writer.
        try:
            descriptor = os.open(
                path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            )
        except OSError as exc:
            raise ValueError(f"memory source must be an existing readable file: {exc}") from exc
        with os.fdopen(descriptor, "rb", buffering=0) as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("memory source must be an existing readable regular file")
            limit = self._INPUT_LIMIT
            if limit is not None and before.st_size > limit:
                # Refused before any copy; the copy below never exceeds st_size.
                raise ValueError(
                    f"memory source is {before.st_size} bytes; the limit is {limit} bytes"
                )
            # GC/atexit cannot prove native release; only explicit cleanup may delete input.
            self._snapshot = private_temporary_directory(prefix="juart-memory-input-")
            descriptor, name = tempfile.mkstemp(dir=self._snapshot.name, suffix=path.suffix)
            with os.fdopen(descriptor, "wb") as destination:
                copied = 0
                while copied < before.st_size:
                    chunk = source.read(min(_COPY_CHUNK_SIZE, before.st_size - copied))
                    if not chunk:
                        break
                    destination.write(chunk)
                    copied += len(chunk)
            after = os.fstat(source.fileno())
            current = path.stat()
            fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
            # Windows pathname stat may report creation time where fstat reports change
            # time. Descriptor ctime remains comparable before/after on every platform.
            path_fields = fields[:-1] if os.name == "nt" else fields
            if (
                copied != before.st_size
                or any(getattr(before, field) != getattr(after, field) for field in fields)
                or any(getattr(before, field) != getattr(current, field) for field in path_fields)
            ):
                raise ValueError("memory source changed while preparing its input snapshot")
        return Path(name)

    def _clean_snapshot(self) -> None:
        if self._snapshot is not None:
            self._snapshot.cleanup()
            self._snapshot = None

    def discard(self, request: MemoryRequest) -> None:
        """Clean this input after confirmed release, never beneath a live child.

        Explicit cleanup covers normal failures/cancellation; SIGKILL may leave private files.
        """
        if request is not self._prepared or self.busy:
            return
        try:
            self._clean_snapshot()
        except OSError as exc:
            raise TransportError(
                f"Cannot remove owned memory input snapshot: {exc}", code="release"
            ) from exc
        self._prepared = None

    async def _capture(self, notify: Callable[[str], None]) -> None:
        process = self._process
        assert process is not None and process.stdout is not None
        total = 0
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while chunk := await process.stdout.read(65536):
            total += len(chunk)
            if total > _OUTPUT_LIMIT:
                raise TransportError(
                    f"{self._LABEL} output exceeded the {_OUTPUT_LIMIT}-byte output limit.",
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

    @staticmethod
    def _matches_file(path: Path, identity: tuple[int, int] | None) -> bool:
        try:
            current = path.lstat()
        except FileNotFoundError:
            return False
        return stat.S_ISREG(current.st_mode) and (current.st_dev, current.st_ino) == identity

    def _clean_publication(self) -> None:
        if self._publication is not None:
            if self._matches_file(self._publication, self._publication_identity):
                try:
                    self._publication.unlink()
                except FileNotFoundError:
                    pass
            self._publication = None
            self._publication_identity = None

    def _clean_temporary(self) -> None:
        self._clean_publication()
        path = self._temporary
        if path is not None:
            if self._matches_file(path, self._temporary_identity):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            elif os.path.lexists(path):
                # A replacement is not ours. Leave it and its containing directory alone.
                self._output_directory = None
                self._output_directory_identity = None
            self._temporary = None
            self._temporary_identity = None
        if self._output_directory is not None:
            # Never recursively delete unexpected entries or remove a replaced directory.
            directory = Path(self._output_directory.name)
            try:
                current = directory.lstat()
                if (
                    stat.S_ISDIR(current.st_mode)
                    and (current.st_dev, current.st_ino) == self._output_directory_identity
                ):
                    directory.rmdir()
            except FileNotFoundError:
                pass
            self._output_directory = None
            self._output_directory_identity = None

    @staticmethod
    def _oversized(limit: int) -> TransportError:
        return TransportError(
            f"Memory dump exceeds the {limit}-byte limit; nothing was published.",
            code="memory",
        )

    def _publish_output(self, destination: Path, mode: int | None = None) -> str | None:
        """Publish the dump; return a notice when it keeps the private mode."""
        assert self._temporary is not None
        if not self._matches_file(self._temporary, self._temporary_identity):
            raise TransportError("Memory output temporary file was replaced.", code="memory")
        descriptor = os.open(
            self._temporary,
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        with os.fdopen(descriptor, "rb", buffering=0) as source:
            current = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(current.st_mode)
                or (current.st_dev, current.st_ino) != self._temporary_identity
                or not self._matches_file(self._temporary, self._temporary_identity)
            ):
                raise TransportError("Memory output temporary file was replaced.", code="memory")
            limit = self._PUBLISH_LIMIT
            if limit is not None and current.st_size > limit:
                raise self._oversized(limit)
            descriptor, name = tempfile.mkstemp(
                prefix=".juart-memory-", suffix=destination.suffix, dir=destination.parent
            )
            self._publication = Path(name)
            try:
                # Keep the original mkstemp FD open: a shared-directory replacement must
                # never redirect writes, including on another filesystem or Windows drive.
                with os.fdopen(descriptor, "wb") as output:
                    current = os.fstat(output.fileno())
                    self._publication_identity = (current.st_dev, current.st_ino)
                    copied = 0
                    while chunk := source.read(_COPY_CHUNK_SIZE):
                        copied += len(chunk)
                        if limit is not None and copied > limit:
                            raise self._oversized(limit)
                        output.write(chunk)
                    output.flush()
                    if not self._matches_file(self._temporary, self._temporary_identity):
                        raise TransportError(
                            "Memory output temporary file was replaced.", code="memory"
                        )
                    current = os.fstat(output.fileno())
                    if (
                        current.st_dev,
                        current.st_ino,
                    ) != self._publication_identity or not self._matches_file(
                        self._publication, self._publication_identity
                    ):
                        raise TransportError(
                            "Memory output publication temporary file was replaced.", code="memory"
                        )
                    # Same-destination-filesystem, atomic no-overwrite publication. Do not
                    # follow a symlink substituted between validation and link creation.
                    os.link(self._publication, destination, follow_symlinks=False)
                    if not self._matches_file(destination, self._publication_identity):
                        # The linked entry may belong to the attacker. Never unlink it.
                        raise TransportError(
                            "Memory output publication was replaced.", code="memory"
                        )
                    if mode is not None:
                        # The staging file stays private until it is published under its
                        # final name: a failed publication never exposes the dump. The
                        # mode is applied through the descriptor that wrote the content.
                        try:
                            os.fchmod(output.fileno(), mode)
                        except OSError as exc:
                            return (
                                f"Memory dump {destination} is readable by its owner only; "
                                f"its permissions could not be changed: {exc}"
                            )
            finally:
                self._clean_publication()
        return None

    async def run(
        self, request: MemoryRequest, target: Target, notify: Callable[[str], None]
    ) -> None:
        if self.busy:
            raise TransportError(
                "Memory child is still owned; retry disconnect first.", code="release"
            )
        if request is not self._prepared:
            raise TransportError("Memory request is not prepared by this runner.", code="memory")
        self._started = False
        self._running = asyncio.current_task()
        try:
            if target.device is not None and (type(target.device) is not int or target.device != 1):
                raise TransportError(
                    "Memory operations require the sole device (device 1).", code="target"
                )
            owner = self._new_owner()
            owner.acquire()
            self._owner = owner
            filename = request.input_filename
            if request.operation == "memget":
                # Only the private directory is exposed to the native pathname writer.
                # GC/atexit cannot prove release of an unconfirmed spawn or retained child.
                self._output_directory = private_temporary_directory(prefix="juart-memory-output-")
                directory_stat = Path(self._output_directory.name).lstat()
                self._output_directory_identity = (directory_stat.st_dev, directory_stat.st_ino)
                descriptor, name = tempfile.mkstemp(
                    dir=self._output_directory.name, suffix=filename.suffix
                )
                self._temporary = Path(name)
                try:
                    stat = os.fstat(descriptor)
                    self._temporary_identity = (stat.st_dev, stat.st_ino)
                finally:
                    os.close(descriptor)
                filename = self._temporary
            async with asyncio.timeout(self.timeout):
                argv, launch_kwargs = owner.launch(*self._command(request, filename, target))
                self._spawn = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        *argv,
                        stdin=self._STDIN,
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
                        f"{self._LABEL} operation failed (exit {self._process.returncode}).",
                        code="memory",
                    )
                self._process = None
                self._reader = None
            if request.operation == "memget":
                try:
                    notice = self._publish_output(request.filename, request.mode)
                except OSError as exc:
                    raise TransportError(
                        f"Cannot publish memory dump to {request.filename}: {exc}", code="memory"
                    ) from exc
                if notice is not None:
                    notify(notice)
        except BaseException as exc:
            cleanup = asyncio.create_task(self._release())
            cancelled = await _finish(cleanup)
            if isinstance(exc, asyncio.CancelledError) or cancelled:
                raise asyncio.CancelledError() from exc
            if isinstance(exc, TransportError):
                raise
            if isinstance(exc, TimeoutError):
                raise TransportError(f"{self._LABEL} operation timed out.", code="timeout") from exc
            if isinstance(exc, Exception):
                raise TransportError(
                    f"{self._LABEL} operation failed: {exc}", code="memory"
                ) from exc
            raise
        else:
            self._finish_owner()
            try:
                self._clean_temporary()
            except OSError as exc:
                raise TransportError(
                    f"Cannot remove owned memory temporary file: {exc}", code="release"
                ) from exc
        finally:
            self._started = self.started
            self._running = None
            self.discard(request)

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
        if self._prepared is not None:
            self.discard(self._prepared)
        else:
            self._clean_snapshot()
        if cancelled:
            raise asyncio.CancelledError()
        return reconcile()


_TCL_PROBE: bool | None = None


def _embedded_tcl_available() -> bool:
    """Probe tkinter's Tcl in an isolated child; the CLI process never loads Tcl."""
    global _TCL_PROBE
    if _TCL_PROBE is None:
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-c", "import tkinter; tkinter.Tcl()"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            _TCL_PROBE = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _TCL_PROBE = False
    return _TCL_PROBE


class MacOSMemory(QuartusMemory):
    """Native macOS memory access with the same scripts, guard and lifecycle.

    The guard and memory scripts run unchanged in an embedded Tcl interpreter in
    a leased first-party child, which provides the memory-edit Tcl commands over
    the native USB-Blaster engine.
    """

    _MODULE = "juart.backends._macos_memory"
    _STDIN = asyncio.subprocess.PIPE
    _LABEL = "Memory tool"
    TOOL_NAME = "memory tool"
    # The tool child accepts at most one hour; refuse longer values up front.
    MAX_TIMEOUT = 3600.0
    _PUBLISH_LIMIT = _memfile.MAX_FILE_BYTES
    _INPUT_LIMIT = _memfile.MAX_FILE_BYTES

    def __init__(self, hdl_dir: str | None = None, *, timeout: float = 120.0) -> None:
        if math.isfinite(timeout) and timeout > self.MAX_TIMEOUT:
            raise ValueError(f"timeout must be at most {self.MAX_TIMEOUT:g} seconds on macOS")
        super().__init__(None, hdl_dir, timeout=timeout)

    def _tool(self) -> tuple[Path, Installation | None]:
        if platform.system() != "Darwin":
            raise ValueError("native macOS memory access requires macOS")
        if not _embedded_tcl_available():
            raise ValueError(
                "this Python has no Tcl (tkinter) for memory scripts; run juart with a "
                "Python that includes tkinter, such as a uv-managed Python"
            )
        return Path(sys.executable), None

    def _new_owner(self):
        return LeasedToolOwner()

    def _command(
        self, request: MemoryRequest, filename: Path, target: Target
    ) -> tuple[list[str], dict]:
        env = os.environ.copy()
        env["JUART_RUN_HARDWARE"] = "0"
        return (
            [
                self._MODULE,
                repr(self.timeout),
                str(_GUARD),
                str(request.script),
                request.instance,
                str(filename),
                target.cable or "",
                "" if target.device is None else str(target.device),
            ],
            env,
        )
