"""Quartus discovery and bounded, subprocess-isolated JTAG Atlantic transport."""

import asyncio
import json
import math
import os
import platform
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from juart._memory_owner import HardwareLease

from .base import Target, TransportError


@dataclass(frozen=True)
class Installation:
    root: Path
    directory: Path
    client: Path
    atlantic: Path
    jtagconfig: Path
    system: str


def _library_root(base: Path, libraries: str) -> Path | None:
    """Return base, or the installation one level below a version directory."""
    for candidate in (base, base / "quartus", base / "qprogrammer"):
        if (candidate / libraries).is_dir():
            return candidate.resolve()
    return None


def _root_from_path(system: str) -> Path | None:
    """Derive the installation root from the first Quartus tool on PATH that has one."""
    suffix = ".exe" if system == "Windows" else ""
    libraries = "bin64" if system == "Windows" else "linux64"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        # An empty or relative entry is the current directory, which never selects
        # the installation whose libraries the worker loads.
        if not entry or not Path(entry).is_absolute():
            continue
        for name in ("jtagconfig", "quartus_stp"):
            try:
                tool = Path(entry) / (name + suffix)
                if not tool.is_file():
                    continue
                # A link to the tool resolves into the installation; a tool directory
                # that is itself linked is found through the resolved directory.
                for location in (tool.resolve(), Path(entry).resolve() / tool.name):
                    if location.parent.name.lower() not in {"bin64", "linux64", "bin"}:
                        continue
                    # "bin" also names directories of unrelated wrappers; only a parent
                    # that holds the libraries is an installation.
                    if root := _library_root(location.parent.parent, libraries):
                        return root
            except (OSError, ValueError, RuntimeError):
                continue
    return None


def _configured_root(root: str | None) -> str | None:
    return root if root is not None else os.environ.get("QUARTUS_ROOTDIR")


def _installation(root: str | None = None) -> Installation:
    system = platform.system()
    if (
        system not in {"Windows", "Linux"}
        or platform.machine().lower()
        not in {
            "amd64",
            "x86_64",
        }
        or sys.maxsize <= 2**32
    ):
        raise TransportError(
            "Quartus requires native Windows x64 or Linux x64 Python and matching libraries.",
            code="architecture",
        )
    libraries = "bin64" if system == "Windows" else "linux64"
    # Explicit settings win; PATH is consulted only when neither is given.
    if value := _configured_root(root):
        try:
            base = Path(value).expanduser().resolve()
            base = _library_root(base, libraries) or base
        except (OSError, ValueError, RuntimeError) as exc:
            raise TransportError(
                f"Invalid Quartus installation root: {exc}. Set --quartus-root to a readable installation directory.",
                code="installation",
            ) from exc
    else:
        base = _root_from_path(system)
        if base is None:
            raise TransportError(
                "Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; "
                "no Quartus installation was found through jtagconfig or quartus_stp on PATH.",
                code="installation",
            )
    directory = base / libraries
    names = (
        ("jtag_client.dll", "jtag_atlantic.dll", "jtagconfig.exe")
        if system == "Windows"
        else (
            "libjtag_client.so",
            "libjtag_atlantic.so",
            "jtagconfig",
        )
    )
    files = [directory / name for name in names]
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise TransportError(
            "Missing Quartus x64 libraries/tools: "
            + ", ".join(missing)
            + ". Set --quartus-root to the installation containing bin64/linux64"
            " (its quartus and qprogrammer subdirectories are also tried).",
            code="library",
        )
    return Installation(base, directory, *files, system)


def availability(root: str | None = None) -> dict[str, Any]:
    """Inspect installation files only; never load vendor code in the UI process."""
    try:
        installation = _installation(root)
    except TransportError as exc:
        configured = _configured_root(root)
        found = None if configured else _root_from_path(platform.system())
        return {
            "available": False,
            "detail": str(exc),
            "root": configured or (str(found) if found else None),
        }
    return {
        "available": True,
        "detail": "Quartus x64 files found; server, cable driver and native dependencies are checked on connection.",
        "root": str(installation.root),
    }


def _environment(installation: Installation) -> dict[str, str]:
    env = os.environ.copy()
    env["QUARTUS_ROOTDIR"] = str(installation.root)
    if installation.system == "Linux":
        env["LD_LIBRARY_PATH"] = str(installation.directory)
    else:
        # The copy above is a plain dict whose keys Windows upper-cased; only os.environ
        # itself looks names up without regard to case. A relative value would put a
        # directory below the current one on the child's PATH.
        windows = Path(os.environ.get("SystemRoot", ""))
        if not windows.is_absolute():
            windows = Path(r"C:\Windows")
        env["PATH"] = os.pathsep.join(
            map(str, (installation.directory, windows / "System32", windows))
        )
    return env


# Names this process to its UART worker, which ends itself once this process is gone.
WORKER_PARENT_ENV = "JUART_WORKER_PARENT"

_DISCOVERY_OUTPUT_LIMIT = 1024 * 1024
_SPAWN_RELEASE_TIMEOUT = 1.0

_CABLE = re.compile(r"^\s*\d+\)\s+(.+?)\s*$")
_DEVICE = re.compile(r"^ {2}([0-9a-fA-F]{8})\s+[ !]\s*(.*)$")
_NODE = re.compile(r"^(?P<indent>[ \t]*)\+ Node (?P<node>[0-9a-fA-F]{8})(?:\s|$)")
_FAILURE = re.compile(
    r"\berror\b|\bunable\b|\bfailed\b|\bcannot\b|\bcan't\b|no JTAG hardware|"
    r"no devices on chain|not connected|not accessible|cannot be accessed|"
    r"please use latest version|incompatible|permission denied",
    re.I,
)


def _parse_cables(output: str) -> list[str]:
    return [
        match.group(1)
        for line in output.splitlines()
        if (match := _CABLE.match(line)) and not match.group(1).startswith("Remote server ")
    ]


def _parse_nodes(
    output: str, *, cable: str | None = None, device: int | None = None
) -> dict[str, dict[int, list[int] | None]]:
    """Validate only selected sections, preserving devices with an incomplete scan."""
    result: dict[str, dict[int, list[int] | None]] = {}
    devices: dict[int, list[int] | None] | None = None
    number = 0
    for line in output.splitlines():
        if match := _CABLE.match(line):
            name = match.group(1)
            devices = (
                None
                if name.startswith("Remote server ") or (cable is not None and name != cable)
                else result.setdefault(name, {})
            )
            number = 0
        elif devices is not None and _DEVICE.match(line):
            number += 1
            if device is None or number == device:
                devices[number] = None
        elif devices is not None and number in devices and (match := _NODE.match(line)):
            if devices[number] is None:
                devices[number] = []
            node = int(match.group("node"), 16)
            if (node >> 8) & 0x7FF == 110 and (node >> 19) & 0xFF == 128:
                if len(match.group("indent").expandtabs()) > 4:
                    raise TransportError(
                        "Hierarchical JTAG UART nodes cannot be selected safely by device/instance.",
                        code="target",
                    )
                instance = node & 0xFF
                if instance in devices[number]:
                    raise TransportError(
                        "Duplicate JTAG UART instance IDs are ambiguous; hierarchical UART selection is unsupported.",
                        code="target",
                    )
                devices[number].append(instance)
    return result


async def _reap(process: asyncio.subprocess.Process, timeout: float = 1.0) -> None:
    try:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.wait_for(process.wait(), timeout)
    except (TimeoutError, OSError) as exc:
        raise TransportError(
            f"Cannot confirm release of Quartus child PID {process.pid}; kill/reap failed. Retry disconnect before using an external programmer.",
            code="release",
        ) from exc


def _local_discovery_output(output: str, cable: str | None = None) -> str:
    """Drop remote-server sections and, once a cable is selected, other cables' sections."""
    lines = []
    ignored = False
    for line in output.splitlines():
        if match := _CABLE.match(line):
            name = match.group(1)
            ignored = name.startswith("Remote server ") or (cable is not None and name != cable)
        elif line and not line[0].isspace():
            # Unsectioned diagnostics are global, not part of an ignored section.
            ignored = False
        if not ignored:
            lines.append(line)
    return "\n".join(lines)


async def _discover(
    installation: Installation,
    arguments: list[str],
    timeout: float,
    *,
    owner: "QuartusTransport",
    cable: str | None = None,
) -> str:
    """Run jtagconfig; with a cable, only its section and unsectioned lines can fail the run."""
    if owner._discovery_process is not None or owner._discovery_spawn is not None:
        raise TransportError(
            "A Quartus discovery process is still owned; retry disconnect.", code="release"
        )
    temporary = owner._lease is None
    if temporary:
        owner._acquire_lease()
    try:
        return await _discover_owned(installation, arguments, timeout, owner=owner, cable=cable)
    finally:
        if temporary and owner._discovery_process is None and owner._discovery_spawn is None:
            owner._close_lease()


async def _discover_owned(
    installation: Installation,
    arguments: list[str],
    timeout: float,
    *,
    owner: "QuartusTransport",
    cable: str | None = None,
) -> str:
    argv, kwargs = owner._lease.launch_discovery(
        [str(installation.jtagconfig), *arguments], _environment(installation)
    )
    owner._discovery_spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
    )
    try:
        await asyncio.shield(owner._discovery_spawn)
        owner._adopt_spawn(discovery=True)
    except BaseException:
        await owner._resolve_spawn(discovery=True)
        if owner._discovery_process is not None:
            await _reap(owner._discovery_process)
            owner._discovery_process = None
        raise
    process = owner._discovery_process
    captured = 0
    overflow = False

    async def collect(stream: asyncio.StreamReader) -> bytes:
        nonlocal captured, overflow
        data = bytearray()
        while chunk := await stream.read(65536):
            if overflow:
                continue
            captured += len(chunk)
            if captured > _DISCOVERY_OUTPUT_LIMIT:
                overflow = True
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                # Keep draining both pipes so process.wait() can confirm release.
                continue
            data.extend(chunk)
        return bytes(data)

    async def capture() -> tuple[bytes, bytes]:
        async with asyncio.TaskGroup() as group:
            stdout = group.create_task(collect(process.stdout))
            stderr = group.create_task(collect(process.stderr))
            await process.wait()
        return stdout.result(), stderr.result()

    reader = asyncio.create_task(capture())
    try:
        # Timeout/cancellation must leave readers alive until kill/reap finishes.
        stdout, stderr = await asyncio.wait_for(asyncio.shield(reader), timeout)
    except BaseException:
        await _reap(process)
        owner._discovery_process = None
        raise
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
    owner._discovery_process = None
    if overflow:
        raise TransportError(
            f"jtagconfig discovery exceeded the {_DISCOVERY_OUTPUT_LIMIT}-byte output limit.",
            code="discovery",
        )
    output = stdout.decode("utf-8", "replace")
    diagnostic = stderr.decode("utf-8", "replace")
    local_output = _local_discovery_output(output, cable)
    local_diagnostic = _local_discovery_output(diagnostic, cable)
    if process.returncode or _FAILURE.search(local_output + "\n" + local_diagnostic):
        # A selected cable's error never quotes the sections that were left out for it.
        everything = "" if cable is not None else diagnostic.strip() or output.strip()
        raise TransportError(
            "jtagconfig discovery failed: "
            + (
                local_diagnostic.strip()
                or local_output.strip()
                or everything
                or f"exit {process.returncode}"
            )
            + ". Check the JTAG server, cable OS driver, permissions and board power.",
            code="discovery",
        )
    return output


async def list_cables(root: str | None = None, *, timeout: float | None = None) -> list[str]:
    installation = _installation(root)
    owner = QuartusTransport(root, connect_timeout=timeout)
    try:
        return _parse_cables(
            await _discover(installation, ["--listhardware"], owner.connect_timeout, owner=owner)
        )
    except TimeoutError as exc:
        raise TransportError(
            "JTAG cable discovery timed out; check the JTAG server and cable driver.",
            code="timeout",
        ) from exc
    except OSError as exc:
        raise TransportError(
            f"Cannot run jtagconfig: {exc}. Check Quartus native dependencies.", code="library"
        ) from exc
    finally:
        await owner.close()


def _resolve_cable(cable: str | None, cables: list[str]) -> str:
    if cable is not None:
        if cable not in cables:
            raise TransportError(
                f"Requested cable {cable!r} is unavailable; use --list-cables and check its driver.",
                code="target",
            )
        return cable
    if len(cables) == 1:
        return cables[0]
    if not cables:
        raise TransportError(
            "No JTAG cable found. Check the cable, its OS driver and the JTAG server.",
            code="target",
        )
    raise TransportError(
        f"Several JTAG cables found: {', '.join(cables)}. Select one with --cable.",
        code="target",
    )


def _pairs(uarts: list[tuple[int, int]]) -> str:
    return ", ".join(f"device {device} instance {instance}" for device, instance in uarts)


def _no_uart(cable: str, detail: str = "") -> TransportError:
    return TransportError(
        f"No JTAG UART found on {cable}; is the FPGA programmed with a design that contains "
        f"a JTAG UART?{detail}",
        code="target",
    )


def _several_uarts(uarts: list[tuple[int, int]]) -> TransportError:
    return TransportError(
        f"Several JTAG UARTs found: {_pairs(uarts)}. Select one with --device and --instance.",
        code="target",
    )


def _resolve_target(
    target: Target, cables: list[str], nodes: dict[str, dict[int, list[int] | None]] | None
) -> Target:
    if target.device is not None and (type(target.device) is not int or target.device < 1):
        raise TransportError(
            "--device must be a positive device index starting at 1.", code="target"
        )
    if target.instance is not None and (
        type(target.instance) is not int or not 0 <= target.instance <= 255
    ):
        raise TransportError("--instance must be an index from 0 to 255.", code="target")
    cable = _resolve_cable(target.cable, cables)
    if target.device is not None and target.instance is not None:
        return Target(cable, target.device, target.instance)
    devices = (nodes or {}).get(cable, {})
    if not devices:
        raise TransportError(
            f"UART discovery listed no JTAG device on {cable}; check board power, or specify "
            "both --device and --instance.",
            code="target",
        )
    if target.device is None:
        found = [
            (number, instance)
            for number, instances in devices.items()
            for instance in instances or ()
        ]
        # None means no node records; aji_get_nodes may fail even at exit status 0, so a
        # device without them is never ruled out and nothing is selected automatically.
        unscanned = [number for number, instances in devices.items() if instances is None]
        if unscanned and found:
            raise TransportError(
                f"Found JTAG UART {_pairs(found)} on {cable}, but "
                f"{'devices' if len(unscanned) > 1 else 'device'} "
                f"{', '.join(map(str, unscanned))} returned no node records, so it is not "
                "selected automatically; specify --device and --instance.",
                code="target",
            )
        if unscanned:
            raise _no_uart(cable, " To connect anyway, specify --device and --instance.")
        if not found:
            raise _no_uart(cable)
        matching = [uart for uart in found if target.instance is None or uart[1] == target.instance]
        if not matching:
            raise TransportError(
                f"No JTAG UART with instance {target.instance} on {cable}; found "
                f"{_pairs(found)}. Select one with --device and --instance.",
                code="target",
            )
        if len({number for number, _ in matching}) != 1:
            raise _several_uarts(matching)
        device = matching[0][0]
    else:
        device = target.device
    instances = devices.get(device)
    if target.instance is None and len(instances or ()) != 1:
        if instances is None:
            raise _no_uart(
                cable,
                f" Device {device} returned no node records; to connect anyway, specify "
                "--instance as well.",
            )
        if not instances:
            raise _no_uart(cable, f" Device {device} lists none.")
        raise _several_uarts([(device, instance) for instance in instances])
    return Target(cable, device, target.instance if target.instance is not None else instances[0])


class QuartusTransport:
    def __init__(
        self,
        root: str | None = None,
        *,
        operation_timeout: float = 3.0,
        connect_timeout: float | None = None,
    ):
        # connect_timeout bounds discovery, worker start and open together, and cable
        # listing. operation_timeout bounds a close and caps a read; it is the default
        # for connect_timeout, so the two differ only when a caller sets both.
        if connect_timeout is None:
            connect_timeout = operation_timeout
        for name, value in (
            ("operation_timeout", operation_timeout),
            ("connect_timeout", connect_timeout),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        self.root = root
        self.operation_timeout = operation_timeout
        self.connect_timeout = connect_timeout
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._discovery_process: asyncio.subprocess.Process | None = None
        self._worker_spawn: asyncio.Task | None = None
        self._discovery_spawn: asyncio.Task | None = None
        self._lease: HardwareLease | None = None
        self._selected: Target | None = None
        self._connected = False
        self._sequence = 0
        self._connecting: asyncio.Task | None = None
        self._epoch = 0

    def info(self) -> dict[str, Any]:
        return {
            "driver": "quartus",
            "connected": self._connected,
            **asdict(self._selected or Target()),
            "root": self.root,
            "worker_pid": self._process.pid if self._process is not None else None,
            "lease_owned": self._lease is not None,
            "discovery_pid": (
                self._discovery_process.pid if self._discovery_process is not None else None
            ),
        }

    def _acquire_lease(self) -> None:
        lease = HardwareLease()
        lease.acquire()
        self._lease = lease

    def _close_lease(self) -> None:
        if self._lease is not None:
            try:
                self._lease.close()
            except OSError as exc:
                raise TransportError(
                    "Cannot release the Quartus hardware lease; retry disconnect.", code="release"
                ) from exc
            self._lease = None

    def _adopt_spawn(self, *, discovery: bool) -> None:
        attribute = "_discovery_spawn" if discovery else "_worker_spawn"
        task = getattr(self, attribute)
        if task is None:
            return
        failed = task.cancelled() or task.exception() is not None
        process = None if failed else task.result()
        if discovery:
            self._discovery_process = process
        else:
            self._process = process
        try:
            self._lease.spawned(process)
        except OSError as exc:
            raise TransportError(
                "Cannot release Quartus child launch handles; retry disconnect.",
                code="release",
            ) from exc
        # Keep the task until parent launch handles have also been released.
        setattr(self, attribute, None)

    async def _resolve_spawn(self, *, discovery: bool) -> None:
        task = self._discovery_spawn if discovery else self._worker_spawn
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), _SPAWN_RELEASE_TIMEOUT)
        except BaseException as exc:
            if not task.done():
                raise TransportError(
                    "Cannot confirm Quartus process creation; retry disconnect.", code="release"
                ) from exc
            # Failed creation has no child; still close inherited launch duplicates.
        self._adopt_spawn(discovery=discovery)

    async def _stop(self) -> None:
        self._connected = False
        await self._resolve_spawn(discovery=True)
        await self._resolve_spawn(discovery=False)
        discovery = self._discovery_process
        if discovery is not None:
            await _reap(discovery)
            if self._discovery_process is discovery:
                self._discovery_process = None
        process = self._process
        if process is not None:
            await _reap(process)
            if self._process is process:
                self._process = None
        self._close_lease()

    async def _rpc(self, operation: str, *, timeout: float | None = None, **fields: Any) -> Any:
        process = self._process
        if process is None or process.stdin is None or process.stdout is None:
            raise TransportError("Quartus transport is closed.", code="closed")
        self._sequence += 1
        sequence = self._sequence
        accepted = 0
        try:
            async with asyncio.timeout(self.operation_timeout if timeout is None else timeout):
                process.stdin.write(
                    (json.dumps({"id": sequence, "op": operation, **fields}) + "\n").encode()
                )
                await process.stdin.drain()
                while True:
                    line = await process.stdout.readline()
                    if not line:
                        raise TransportError(
                            "Quartus worker exited; check native library architecture/dependencies and JTAG server.",
                            code="worker",
                        )
                    response = json.loads(line)
                    if response.get("id") != sequence:
                        raise ValueError("unexpected RPC response")
                    if response.get("event") == "accepted":
                        count = response.get("accepted")
                        if (
                            operation != "write"
                            or type(count) is not int
                            or not accepted <= count <= fields["length"]
                        ):
                            raise ValueError("invalid write acknowledgement")
                        accepted = count
                        continue
                    if not response.get("ok"):
                        error = response.get("error", {})
                        raise TransportError(
                            error.get("message", "Quartus worker failed"),
                            code=error.get("code", "native"),
                            uncertain=operation == "write",
                            accepted=accepted,
                        )
                    result = response.get("result")
                    if operation == "write" and (type(result) is not int or result != accepted):
                        raise ValueError("invalid final write acknowledgement")
                    return result
        except asyncio.CancelledError as exc:
            try:
                await self._stop()
            except TransportError as release:
                release.accepted = accepted
                release.uncertain = operation == "write"
                raise
            if operation == "write":
                raise TransportError(
                    "Quartus write interrupted; worker killed and reaped.",
                    code="cancelled",
                    uncertain=True,
                    accepted=accepted,
                ) from exc
            raise
        except Exception as exc:
            try:
                await self._stop()
            except TransportError as release:
                release.accepted = accepted
                release.uncertain = operation == "write"
                raise
            if isinstance(exc, TransportError):
                exc.uncertain = exc.uncertain or operation == "write"
                exc.accepted = accepted
                raise
            raise TransportError(
                "Quartus operation timed out; worker killed and reaped."
                if isinstance(exc, TimeoutError)
                else f"Quartus worker communication failed: {exc}",
                code="timeout" if isinstance(exc, TimeoutError) else "worker",
                uncertain=operation == "write",
                accepted=accepted,
            ) from exc

    async def connect(self, target: Target) -> None:
        epoch = self._epoch
        async with self._lock:
            if epoch != self._epoch:
                raise TransportError("Connection interrupted by disconnect.", code="closed")
            self._connecting = asyncio.current_task()
            try:
                await self._stop()
                installation = _installation(self.root)
                self._acquire_lease()
                async with asyncio.timeout(self.connect_timeout):
                    cables = _parse_cables(
                        await _discover(
                            installation, ["--listhardware"], self.connect_timeout, owner=self
                        )
                    )
                    cable = _resolve_cable(target.cable, cables)
                    nodes = None
                    if target.device is None or target.instance is None:
                        try:
                            nodes = _parse_nodes(
                                await _discover(
                                    installation,
                                    ["--nodes"],
                                    self.connect_timeout,
                                    owner=self,
                                    cable=cable,
                                ),
                                cable=cable,
                                device=target.device,
                            )
                        except TransportError as exc:
                            if exc.code == "release":
                                raise
                            raise TransportError(
                                f"{exc} Specify explicit --device and --instance when node discovery is unavailable.",
                                code="target",
                            ) from exc
                    selected = _resolve_target(target, cables, nodes)
                    environment = _environment(installation)
                    environment[WORKER_PARENT_ENV] = str(os.getpid())
                    argv, kwargs = self._lease.launch_worker(environment)
                    self._worker_spawn = asyncio.create_task(
                        asyncio.create_subprocess_exec(
                            *argv,
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL,
                            limit=2 * 1024 * 1024 + 4096,
                            **kwargs,
                        )
                    )
                    await asyncio.shield(self._worker_spawn)
                    self._adopt_spawn(discovery=False)
                    result = await self._rpc(
                        "connect",
                        timeout=self.connect_timeout,
                        root=str(installation.root),
                        target=asdict(selected),
                    )
                    actual = Target(**result)
                    if actual != selected:
                        raise TransportError(
                            f"Quartus opened {actual!r}, not requested {selected!r}.",
                            code="target_mismatch",
                        )
                    self._selected = actual
                    self.root = str(installation.root)
                    self._connected = True
            except BaseException as exc:
                await self._stop()
                if isinstance(exc, TimeoutError):
                    raise TransportError(
                        "Quartus connection timed out; worker and discovery process reaped.",
                        code="timeout",
                    ) from exc
                if isinstance(exc, OSError):
                    raise TransportError(
                        f"Cannot start Quartus tools: {exc}. Check installation and native dependencies.",
                        code="library",
                    ) from exc
                raise
            finally:
                self._connecting = None

    async def read(self, max_bytes: int, timeout: float) -> bytes:
        if type(max_bytes) is not int or not 0 < max_bytes <= 1024 * 1024:
            raise ValueError("max_bytes must be between 1 and 1048576")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        async with self._lock:
            result = await self._rpc(
                "read", timeout=min(timeout, self.operation_timeout), length=max_bytes
            )
            try:
                data = bytes.fromhex(result)
                if len(data) > max_bytes:
                    raise ValueError("oversized read")
                return data
            except (TypeError, ValueError) as exc:
                await self._stop()
                raise TransportError(
                    "Invalid read result from Quartus worker.", code="worker"
                ) from exc

    async def write(self, data: bytes, timeout: float) -> int:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        async with self._lock:
            # The caller's timeout alone bounds a write; operation_timeout does not cap it.
            return await self._rpc("write", timeout=timeout, data=data.hex(), length=len(data))

    async def close(self) -> None:
        self._epoch += 1
        connecting = self._connecting
        if connecting is not None and connecting is not asyncio.current_task():
            connecting.cancel()
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(connecting, return_exceptions=True), 2.0
                )
            except TimeoutError as exc:
                raise TransportError(
                    "Cannot confirm connection/discovery worker release; retry disconnect.",
                    code="release",
                ) from exc
            if isinstance(results[0], TransportError) and results[0].code == "release":
                raise results[0]
        # Do not wait behind a potentially blocked native operation to interrupt it.
        if self._lock.locked():
            await self._stop()
            return
        async with self._lock:
            try:
                if self._process is not None:
                    await self._rpc("close")
            finally:
                await self._stop()
