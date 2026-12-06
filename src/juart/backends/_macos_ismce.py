"""In-system memory node access over the SLD hub (runtime-modifiable RAM/ROM).

Scan sequences follow Quartus 25.1 behaviour for SLD nodes with manufacturer
0x06E and node type 0x03 (``ENABLE_RUNTIME_MOD=YES`` RAM/ROM/constant):

* virtual instruction 1 then separate 4-bit data scans stream the descriptor
  nibbles: flags, width (3 nibbles), depth (8, unless constant), name (8, if
  present) and FIFO size (2, backpressure nodes only); nibbles are little-endian;
* virtual instruction 8 with an ``address_bits`` scan loads the start address;
* virtual instruction 2 streams ``width * count`` bits, lowest address first and
  least significant bit first (width 2 adds a two-bit lead that is discarded);
* virtual instruction 4 writes: node version 0 takes one continuous scan, versions
  1 and 2 take one ``width``-bit scan per word.

Only the hub's USER1 (0x0E) and USER0 (0x0C) instructions are issued; this
module never configures the device.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass

from ._macos_atlantic import ALTERA_MANUFACTURER, Node, ProtocolError, _device_nodes

MEMORY_NODE_TYPE = 0x03
MEMORY_IDCODE = (MEMORY_NODE_TYPE << 11) | ALTERA_MANUFACTURER
# Node versions whose word-by-word write protocol is supported (version 2 is
# hardware-verified; version 1 uses the same scans). Version 0 is refused.
KNOWN_VERSIONS = frozenset({1, 2})
_INFO, _READ, _WRITE, _ADDRESS = 1, 2, 4, 8
_FLAG_CONSTANT, _FLAG_READABLE, _FLAG_NAME, _FLAG_BACKPRESSURE = 1, 2, 4, 8
# Bounded per-scan payloads: each read/write scan stays below 64 Kibit.
_SCAN_BITS = 65536
# Widest instance a descriptor can report: its width field is three nibbles. The file
# codec's own bound, _memfile.MAX_WIDTH, is a separate parser limit that is not below it.
MAX_DESCRIPTOR_WIDTH = 0xFFF
MAX_DEPTH = 1 << 24


class MemoryNodeError(ProtocolError):
    """A memory-node protocol failure with a user-facing message."""

    def __init__(self, message: str):
        super().__init__(-5, message)


@dataclass(frozen=True)
class MemoryInstance:
    """Descriptor of one runtime-modifiable memory node."""

    index: int
    depth: int
    width: int
    name: str
    readable: bool
    constant: bool
    backpressure: bool
    fifo_size: int
    node: Node

    @property
    def address_bits(self) -> int:
        bits = 0
        value = self.depth - 1
        while value > 1:
            bits += 1
            value >>= 1
        return bits + 1

    def record(self) -> list:
        """Quartus ``get_editable_mem_instances`` element order."""
        return [
            self.index,
            self.depth,
            self.width,
            "RW" if self.readable else "W",
            "CONSTANT" if self.constant else "ROM/RAM",
            self.name,
        ]


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("Memory operation deadline expired.")


class MemoryNodeAccess:
    """Scan-level access to one SLD hub's memory nodes on a selected device."""

    def __init__(self, chain, device_nr: int):
        if not 1 <= device_nr <= len(chain.devices):
            raise ProtocolError(-8, f"No JTAG device matches device_nr {device_nr}")
        self.chain = chain
        self.device_nr = device_nr

    def _dr(self, bits: int, value: int = 0) -> int:
        result = self.chain.dr_scan(self.device_nr, bits, value)
        if type(result) is not int or result < 0 or result.bit_length() > bits:
            raise MemoryNodeError(f"Invalid {bits}-bit memory scan response")
        return result

    def _select(self, node: Node, instruction: int) -> None:
        """Select a node's virtual instruction."""
        self.chain.ir_scan(self.device_nr, 0x0E)
        self._dr(node.total_vir_width, (node.address << node.vir_width) | instruction)
        self.chain.ir_scan(self.device_nr, 0x0C)

    def _nibbles(self, count: int) -> int:
        value = 0
        for index in range(count):
            # Separate scans: every nibble must reach UPDATE-DR.
            value |= self._dr(4) << (4 * index)
        return value

    def nodes(self) -> list[Node]:
        try:
            records = _device_nodes(self.chain, self.device_nr, strict=True)
        except ProtocolError as exc:
            raise MemoryNodeError(f"Incomplete SLD scan on device {self.device_nr}: {exc}") from exc
        return [node for node in records if node.idcode == MEMORY_IDCODE]

    def describe(self, node: Node) -> MemoryInstance:
        if node.version not in KNOWN_VERSIONS:
            raise MemoryNodeError(
                f"Memory instance {node.instance_nr} has unsupported node version {node.version}; "
                "supported versions are 1 and 2 (rebuild the design with a current Quartus)"
            )
        self._select(node, _INFO)
        flags = self._nibbles(1)
        width = self._nibbles(3)
        constant = bool(flags & _FLAG_CONSTANT)
        readable = bool(flags & _FLAG_READABLE)
        backpressure = bool(flags & _FLAG_BACKPRESSURE)
        depth = 1 if constant else self._nibbles(8)
        name = ""
        if flags & _FLAG_NAME:
            raw = self._nibbles(8).to_bytes(4, "big")
            raw = raw.split(b"\x00", 1)[0]
            try:
                name = raw.decode("ascii")
            except UnicodeDecodeError as exc:
                raise MemoryNodeError(
                    f"Memory instance {node.instance_nr} reported a non-ASCII name"
                ) from exc
            if not name.isprintable():
                raise MemoryNodeError(
                    f"Memory instance {node.instance_nr} reported an unprintable name"
                )
        fifo_size = 0
        if not constant and readable and backpressure:
            fifo_size = self._nibbles(2)
        if not 1 <= width <= MAX_DESCRIPTOR_WIDTH or not 1 <= depth <= MAX_DEPTH:
            raise MemoryNodeError(
                f"Memory instance {node.instance_nr} reported invalid geometry {width}x{depth}"
            )
        return MemoryInstance(
            node.instance_nr,
            depth,
            width,
            name,
            readable,
            constant,
            backpressure,
            fifo_size,
            node,
        )

    def instances(self) -> list[MemoryInstance]:
        found = sorted((self.describe(node) for node in self.nodes()), key=lambda m: m.index)
        if [item.index for item in found] != list(range(len(found))):
            raise MemoryNodeError(
                "Memory instance indexes are not contiguous; the device design is unsupported"
            )
        return found

    @staticmethod
    def _supported(instance: MemoryInstance, *, write: bool) -> None:
        if instance.constant:
            raise MemoryNodeError(
                f"Memory instance {instance.index} is a constant; constants are unsupported"
            )
        if instance.backpressure:
            raise MemoryNodeError(
                f"Memory instance {instance.index} uses FIFO backpressure, which is unsupported"
            )
        if not write and not instance.readable:
            raise MemoryNodeError(f"Memory instance {instance.index} is write-only")

    @staticmethod
    def _range(instance: MemoryInstance, start: int, count: int) -> None:
        if type(start) is not int or type(count) is not int or start < 0 or count < 1:
            raise MemoryNodeError("Memory start address and word count must be valid")
        if start + count > instance.depth:
            raise MemoryNodeError(
                "The specified word count and the starting address exceed the memory size"
            )

    def _load_address(self, instance: MemoryInstance, address: int) -> None:
        self._select(instance.node, _ADDRESS)
        self._dr(instance.address_bits, address)

    def read(
        self,
        instance: MemoryInstance,
        start: int,
        count: int,
        *,
        deadline: float | None = None,
    ) -> list[int]:
        """Return ``count`` words from ``start``; never writes memory contents."""
        self._supported(instance, write=False)
        self._range(instance, start, count)
        width = instance.width
        mask = (1 << width) - 1
        chunk = max(1, _SCAN_BITS // width)
        words: list[int] = []
        address = start
        while address < start + count:
            _check_deadline(deadline)
            batch = min(chunk, start + count - address)
            self._load_address(instance, address)
            self._select(instance.node, _READ)
            if width == 2:
                raw = self._dr(2 * batch + 2) >> 2
            else:
                raw = self._dr(width * batch)
            words.extend((raw >> (width * index)) & mask for index in range(batch))
            address += batch
        return words

    def check_write(self, instance: MemoryInstance, start: int, words: Sequence[int]) -> None:
        """Raise MemoryNodeError if ``write`` would refuse these words; issues no scans."""
        self._supported(instance, write=True)
        self._range(instance, start, len(words))
        for value in words:
            if type(value) is not int or not 0 <= value < 1 << instance.width:
                raise MemoryNodeError(f"Memory word does not fit {instance.width} bits")

    def write(
        self,
        instance: MemoryInstance,
        start: int,
        words: Sequence[int],
        *,
        deadline: float | None = None,
        progress=None,
    ) -> int:
        """Write words from ``start``; return words handed to completed scans.

        A failure can leave the memory partially modified; callers report the
        returned count and never replay automatically.
        """
        self.check_write(instance, start, words)
        count = len(words)
        width = instance.width
        written = 0
        self._load_address(instance, start)
        self._select(instance.node, _WRITE)
        # One width-bit scan per word; the data scans need no TDO, so they are batched.
        batch = max(1, _SCAN_BITS // width)
        while written < count:
            _check_deadline(deadline)
            values = list(words[written : written + batch])

            def report(sent: int, base: int = written) -> None:
                if progress is not None:
                    progress(base + sent)

            self.chain.dr_write_many(self.device_nr, width, values, report)
            written += len(values)
        return written
