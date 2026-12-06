"""Memory-node scans against a stateful SLD hub model (no hardware)."""

from __future__ import annotations

import random

import pytest

from juart import _memfile
from juart.backends import _macos_ismce as ismce
from juart.backends._macos_atlantic import ProtocolError

HUB_WIDTH = 4  # virtual instruction bits


def node_word(instance, node_type, version, manufacturer=0x6E):
    return (version << 27) | (node_type << 19) | (manufacturer << 8) | instance


class SimMemory:
    """Shift-register model of a runtime-modifiable RAM node."""

    def __init__(self, name, width, depth, *, version=1, instance=0, flags=None, words=None):
        self.name, self.width, self.depth, self.version = name, width, depth, version
        self.instance = instance
        self.flags = 0b0110 if flags is None else flags  # readable + name
        self.words = list(words) if words is not None else [0] * depth
        self.address = 0
        self.instruction = None
        self.info = []
        self.scans = []

    def record(self):
        return node_word(self.instance, 0x03, self.version)

    def _descriptor(self):
        nibbles = [self.flags]
        nibbles += [(self.width >> shift) & 0xF for shift in (0, 4, 8)]
        if not self.flags & 1:
            nibbles += [(self.depth >> (4 * index)) & 0xF for index in range(8)]
        if self.flags & 4:
            raw = int.from_bytes(self.name.encode().ljust(4, b"\x00")[:4], "big")
            nibbles += [(raw >> (4 * index)) & 0xF for index in range(8)]
        if not self.flags & 1 and self.flags & 2 and self.flags & 8:
            nibbles += [0x0, 0x1]
        return nibbles

    def select(self, instruction):
        self.instruction = instruction
        if instruction == 1:
            self.info = self._descriptor()
        return 1  # constant continuity capture

    def dr(self, bits, value):
        self.scans.append((self.instruction, bits))
        if self.instruction == 1:
            assert bits == 4
            return self.info.pop(0) if self.info else 0
        address_bits = max(1, (self.depth - 1).bit_length())
        if self.instruction == 8:
            assert bits == address_bits
            self.address = value
            return 0
        if self.instruction == 2:
            stream = 0
            position = 0
            if self.width == 2:
                position = 2  # two-bit lead
            address = self.address
            while position < bits:
                stream |= self.words[address % self.depth] << position
                address += 1
                position += self.width
            return stream & ((1 << bits) - 1)
        if self.instruction == 4:
            assert bits == self.width
            self.words[self.address] = value
            self.address += 1
            return 0
        raise AssertionError(f"unexpected instruction {self.instruction}")


class SimHubChain:
    """Chain-level model: USER1 selects hub address/instruction, USER0 carries data."""

    def __init__(self, nodes, *, extra=()):
        self.devices = [0x02B050DD]
        self.nodes = list(nodes)
        self.records = [node.record() for node in self.nodes] + list(extra)
        self.ir = None
        self.selected = None
        self.hub_stream = []
        self.ir_values = []
        self.write_batches = []

    def ir_scan(self, device_nr, value):
        assert device_nr == 1
        self.ir_values.append(value)
        self.ir = value

    def dr_scan(self, device_nr, bits, value):
        assert device_nr == 1
        # The hub address field holds node addresses 1..count.
        total = HUB_WIDTH + len(self.records).bit_length()
        if self.ir == 0x0E:
            if bits == 64:
                self.selected = None
                return 0
            assert bits == total
            address, instruction = value >> HUB_WIDTH, value & ((1 << HUB_WIDTH) - 1)
            if address == 0:
                self.selected = None
                return 0
            self.selected = self.nodes_by_address()[address]
            return self.selected.select(instruction)
        assert self.ir == 0x0C
        if self.selected is None:
            if not self.hub_stream:
                hub = (1 << 27) | (len(self.records) << 19) | (0x6E << 8) | HUB_WIDTH
                for word in [hub, *self.records]:
                    self.hub_stream += [(word >> (4 * index)) & 0xF for index in range(8)]
            assert bits == 4
            return self.hub_stream.pop(0)
        return self.selected.dr(bits, value)

    def dr_write_many(self, device_nr, bits, values, progress=None):
        self.write_batches.append(len(values))
        for value in values:
            assert self.dr_scan(device_nr, bits, value) is not None
        if progress is not None:
            progress(len(values))
        return len(values)

    def nodes_by_address(self):
        return {index + 1: node for index, node in enumerate(self.nodes)}


def access(*nodes, extra=()):
    chain = SimHubChain(nodes, extra=extra)
    return chain, ismce.MemoryNodeAccess(chain, 1)


def pattern(width, depth, seed):
    generator = random.Random(seed)
    return [generator.getrandbits(width) for _ in range(depth)]


def test_descriptor_discovery_matches_quartus_record_shape():
    dmem = SimMemory("DMEM", 32, 256)
    rom = SimMemory("AB", 8, 16, instance=1, flags=0b0110, version=2)
    _, memory = access(dmem, rom)
    records = [item.record() for item in memory.instances()]
    assert records == [[0, 256, 32, "RW", "ROM/RAM", "DMEM"], [1, 16, 8, "RW", "ROM/RAM", "AB"]]


def test_unrelated_nodes_are_ignored_but_not_selected():
    uart = node_word(0, 0x80, 1)
    chain, memory = access(SimMemory("DMEM", 32, 256), extra=(uart,))
    assert [item.name for item in memory.instances()] == ["DMEM"]


def test_noncontiguous_instance_indexes_are_rejected():
    _, memory = access(SimMemory("A", 8, 4, instance=0), SimMemory("B", 8, 4, instance=2))
    with pytest.raises(ProtocolError, match="not contiguous"):
        memory.instances()


@pytest.mark.parametrize("version", [0, 3, 31])
def test_unknown_node_version_is_rejected_before_data_scans(version):
    node = SimMemory("DMEM", 32, 256, version=version)
    _, memory = access(node)
    with pytest.raises(ProtocolError, match="unsupported node version"):
        memory.instances()
    assert node.scans == []


@pytest.mark.parametrize(
    ("width", "depth"),
    [(1, 2), (2, 64), (7, 100), (8, 16), (9, 33), (31, 5), (32, 256), (33, 7), (40, 32), (64, 9)],
)
def test_full_read_returns_lowest_address_first(width, depth):
    words = pattern(width, depth, width * 1000 + depth)
    _, memory = access(SimMemory("M", width, depth, words=words))
    (instance,) = memory.instances()
    assert instance.address_bits == max(1, (depth - 1).bit_length())
    assert memory.read(instance, 0, depth) == words


def test_asymmetric_values_detect_byte_word_and_address_errors():
    words = [0x01234567, 0x89ABCDEF, 0x80000001, 0x00FF0102] + [0] * 252
    _, memory = access(SimMemory("DMEM", 32, 256, words=words))
    (instance,) = memory.instances()
    assert memory.read(instance, 0, 4) == [0x01234567, 0x89ABCDEF, 0x80000001, 0x00FF0102]
    assert memory.read(instance, 1, 2) == [0x89ABCDEF, 0x80000001]


@pytest.mark.parametrize("version", [1, 2])
def test_writes_touch_only_the_requested_range(version):
    before = pattern(32, 64, version)
    node = SimMemory("DMEM", 32, 64, version=version, words=before)
    _, memory = access(node)
    (instance,) = memory.instances()
    update = [0xDEADBEEF, 0x00000001, 0x80000000]
    assert memory.write(instance, 10, update) == 3
    assert node.words == before[:10] + update + before[13:]


def test_word_by_word_versions_use_one_scan_per_word():
    node = SimMemory("W7", 7, 100, version=1)
    _, memory = access(node)
    (instance,) = memory.instances()
    node.scans.clear()
    memory.write(instance, 0, list(range(5)))
    assert [scan for scan in node.scans if scan[0] == 4] == [(4, 7)] * 5


def test_word_by_word_writes_are_batched_with_cumulative_progress(monkeypatch):
    monkeypatch.setattr(ismce, "_SCAN_BITS", 70)  # ten 7-bit words per batch
    words = pattern(7, 100, 3)
    node = SimMemory("W7", 7, 100, version=2)
    chain, memory = access(node)
    (instance,) = memory.instances()
    reports = []
    assert memory.write(instance, 0, words, progress=reports.append) == 100
    assert chain.write_batches == [10] * 10
    assert reports == list(range(10, 101, 10))
    assert node.words == words


def test_chunked_scans_reload_the_address(monkeypatch):
    monkeypatch.setattr(ismce, "_SCAN_BITS", 40)  # five 8-bit words per scan
    words = pattern(8, 23, 7)
    node = SimMemory("AB", 8, 23, version=2, words=list(words))
    _, memory = access(node)
    (instance,) = memory.instances()
    assert memory.read(instance, 0, 23) == words
    replacement = pattern(8, 23, 8)
    memory.write(instance, 0, replacement)
    assert node.words == replacement
    assert [bits for op, bits in node.scans if op == 8].count(instance.address_bits) >= 5


@pytest.mark.parametrize(
    "flags, message",
    [(0b1110, "backpressure"), (0b0100, "write-only"), (0b0111, "constant")],
)
def test_unsupported_node_modes_never_scan_data(flags, message):
    node = SimMemory("X", 8, 16, flags=flags)
    _, memory = access(node)
    (instance,) = memory.instances()
    node.scans.clear()
    with pytest.raises(ProtocolError, match=message):
        memory.read(instance, 0, 1)
    assert not [scan for scan in node.scans if scan[0] in {2, 4, 8}]


@pytest.mark.parametrize(("start", "count"), [(255, 2), (-1, 1), (0, 0), (256, 1)])
def test_out_of_range_requests_are_rejected_before_scanning(start, count):
    node = SimMemory("DMEM", 32, 256)
    _, memory = access(node)
    (instance,) = memory.instances()
    node.scans.clear()
    with pytest.raises(ProtocolError):
        memory.read(instance, start, count)
    with pytest.raises(ProtocolError):
        memory.write(instance, start, [0] * max(count, 0))
    assert node.scans == []


def test_oversized_word_is_rejected_before_any_write_scan():
    node = SimMemory("W7", 7, 100)
    _, memory = access(node)
    (instance,) = memory.instances()
    node.scans.clear()
    with pytest.raises(ProtocolError, match="does not fit"):
        memory.write(instance, 0, [1, 128])
    assert node.scans == []


def test_only_hub_user_instructions_are_issued():
    chain, memory = access(SimMemory("DMEM", 32, 256), SimMemory("W2", 2, 64, instance=1))
    for instance in memory.instances():
        memory.write(instance, 0, memory.read(instance, 0, instance.depth))
    assert set(chain.ir_values) == {0x0C, 0x0E}


def test_expired_deadline_stops_before_the_next_scan():
    node = SimMemory("DMEM", 32, 256)
    _, memory = access(node)
    (instance,) = memory.instances()
    node.scans.clear()
    with pytest.raises(TimeoutError):
        memory.read(instance, 0, 256, deadline=0.0)
    assert node.scans == []


def test_short_name_and_padding_follow_c_string_semantics():
    _, memory = access(SimMemory("AB", 8, 16))
    assert memory.instances()[0].name == "AB"


@pytest.mark.parametrize(("width", "depth"), [(0, 8), (8, 0), (8, (1 << 24) + 1)])
def test_invalid_reported_geometry_is_rejected(width, depth):
    node = SimMemory("BAD", width, depth, words=[])
    _, memory = access(node)
    with pytest.raises(ProtocolError, match="invalid geometry"):
        memory.instances()


def test_widest_describable_instance_is_within_the_file_codec_limit():
    # The descriptor's width field is three nibbles; the file codec has its own bound.
    assert ismce.MAX_DESCRIPTOR_WIDTH == 0xFFF <= _memfile.MAX_WIDTH
    words = [(1 << 4095) - 1, 1]
    _, memory = access(SimMemory("WIDE", 0xFFF, 2, words=words))
    (instance,) = memory.instances()
    assert instance.width == 4095
    assert memory.read(instance, 0, 2) == words
    assert not hasattr(ismce, "MAX_WIDTH")


def test_negative_control_reversed_packing_would_not_match_model():
    # A codec that put the first word in the most significant bits would read
    # the model's stream backwards; the asymmetric pattern must expose it.
    words = [1, 2, 3, 4]
    _, memory = access(SimMemory("AB", 8, 4, words=words))
    (instance,) = memory.instances()
    raw = 0
    for index, value in enumerate(words):
        raw |= value << (8 * index)
    reversed_packing = [(raw >> (8 * (3 - index))) & 0xFF for index in range(4)]
    assert memory.read(instance, 0, 4) == words != reversed_packing
