"""Pure-Python codec for Quartus in-system memory files (``.mif`` and ``.hex``).

``parse`` accepts the Memory Initialization File and Intel HEX layouts that Quartus
``update_content_to_memory_from_file`` accepts for an in-system memory instance of a
known word ``width`` (bits) and ``depth`` (words). ``serialize`` writes dumps in the
layout of Quartus ``save_content_from_memory_to_file`` without Altera's copyright text.

Input semantics follow what Quartus 25.1std did with the same files on hardware:

* addresses the file does not mention are written as 0 (:data:`UNSPECIFIED_FILL`);
* a later assignment to an address replaces an earlier one;
* MIF ``ADDRESS_RADIX`` and ``DATA_RADIX`` default to ``HEX``; ``WIDTH`` and ``DEPTH``
  are required, and ``WIDTH`` must equal the instance width;
* MIF ``DEPTH`` may differ from the instance depth: a smaller file leaves the rest 0,
  a larger file contributes its first words; addresses must lie within the file DEPTH;
* MIF ``DEC`` is signed (``-1`` is all ones); ``[a..b] : v0 v1 ...;`` repeats the list;
* text after MIF ``END;`` and records after the Intel HEX end-of-file record are ignored;
* Intel HEX keeps the low ``width`` bits of each word, ignores words beyond the depth,
  and for byte-multiple widths accepts several consecutive words in one data record.

Where Quartus behaviour was not observed, the parser rejects rather than guesses
(for example multi-word records for widths that are not a multiple of 8, which
Quartus decodes in a way that matches neither byte order). A leading UTF-8
byte-order mark is ignored. Dumps use CRLF line endings, collapse runs of two or more
equal words into ``[a..b]`` ranges, and write type 04 records above word 0xFFFF.

Parsing has fixed resource limits: at most :data:`MAX_FILE_BYTES` of input, instances
of up to :data:`MAX_DEPTH` words and :data:`MAX_WIDTH` bits, and at most
:data:`MAX_WORD_WRITES` words written by all assignments together. Every assignment
counts each word it writes, so a file that rewrites the same addresses many times is
refused at that total even when its later assignments repeat earlier values.

Intel HEX cannot carry words wider than :data:`MAX_HEX_WIDTH` bits (a record holds at
most 255 data bytes), so ``.hex`` is refused for wider memories. A ``.hex`` line longer
than the longest record (:data:`MAX_HEX_LINE` characters before its line ending) is
refused. ``serialize`` refuses a geometry whose dump could exceed :data:`MAX_FILE_BYTES`
(see :func:`dump_bound`), so every dump it writes is one that ``parse`` accepts.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 1 << 24
MAX_WIDTH = 4096
# Upper bound on word writes while parsing (range fills are not bounded by file size).
MAX_WORD_WRITES = 4 * MAX_DEPTH
# One word per Intel HEX record and at most 255 data bytes per record.
MAX_HEX_WIDTH = 255 * 8
# Longest Intel HEX record: ":" and two digits for each of 255 data bytes, the count,
# address, type and checksum bytes.
MAX_HEX_LINE = 1 + 2 * (255 + 5)

# Value Quartus writes to addresses that the file does not mention.
UNSPECIFIED_FILL = 0
# Shortest run of equal words written as an [a..b] range (as in Quartus dumps).
MIN_COLLAPSED_RUN = 2

DUMP_COMMENT = "-- juart memory dump"
_EOL = "\r\n"
_HEX_EOF_RECORD = ":00000001FF"

_SUFFIXES = (".mif", ".hex")
_RADIX_DIGITS = {
    "BIN": (2, re.compile(r"[01]+")),
    "OCT": (8, re.compile(r"[0-7]+")),
    "DEC": (10, re.compile(r"-?[0-9]+")),
    "UNS": (10, re.compile(r"[0-9]+")),
    "HEX": (16, re.compile(r"[0-9A-Fa-f]+")),
}
# Longest digit string (after leading zeros) that can denote a value below 2**MAX_WIDTH.
_MAX_DIGITS = {
    2: MAX_WIDTH,
    8: -(-MAX_WIDTH // 3),
    10: len(str(1 << MAX_WIDTH)),
    16: MAX_WIDTH // 4,
}

_MIF_TOKEN = re.compile(
    r"(?P<ws>[ \t\r\n\f\v]+)"
    r"|(?P<line_comment>--[^\n]*)"
    r"|(?P<block_comment>%[^%]*%)"
    r"|(?P<dots>\.\.)"
    r"|(?P<punct>[=;:\[\]])"
    r"|(?P<word>-?[A-Za-z0-9_]+)"
    r"|(?P<bad>.)",
    re.DOTALL,
)
_HEX_RECORD = re.compile(r":((?:[0-9A-Fa-f]{2})+)")
_HEADER_KEYS = ("WIDTH", "DEPTH", "ADDRESS_RADIX", "DATA_RADIX")


class MemoryFileError(ValueError):
    """A memory file cannot be read or written; the message is user-facing."""


def parse(data: bytes, suffix: str, width: int, depth: int) -> list[int]:
    """Return exactly ``depth`` words (each ``< 2**width``) described by ``data``."""
    _check_geometry(width, depth)
    kind = _check_suffix(suffix)
    if len(data) > MAX_FILE_BYTES:
        raise MemoryFileError(
            f"memory file is {len(data)} bytes; the limit is {MAX_FILE_BYTES} bytes"
        )
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    # latin-1 never fails; any non-ASCII byte outside a MIF comment is rejected later.
    text = data.decode("latin-1")
    if kind == ".mif":
        return _MifParser(text, width, depth).parse()
    return _parse_hex(text, width, depth)


def dump_bound(width: int, depth: int, suffix: str) -> int:
    """Largest ``serialize`` output in bytes for any contents of this geometry."""
    _check_geometry(width, depth)
    kind = _check_suffix(suffix)
    eol = len(_EOL)
    if kind == ".mif":
        # One line per word is the longest layout: a collapsed [a..b] line is shorter
        # than the two or more single-word lines it replaces.
        header = sum(len(line) + eol for line in _mif_header(width, depth))
        line = len("\t") + _address_digits(depth) + len("  :   ") + width + len(";") + eol
        return header + depth * line + len("END;") + eol
    word_bytes = _check_hex_width(width)
    records = depth * (1 + 2 * (word_bytes + 5) + eol)
    extended = ((depth - 1) >> 16) * (1 + 2 * 7 + eol)
    return records + extended + len(_HEX_EOF_RECORD) + eol


def check_dump_size(width: int, depth: int, suffix: str | None = None) -> None:
    """Refuse a geometry whose dump could exceed :data:`MAX_FILE_BYTES`.

    ``suffix=None`` checks every format this width can use. The limit keeps every dump
    readable by :func:`parse` and bounds the memory used to read and encode it, whatever
    geometry a device reports.
    """
    if suffix is None:
        suffixes = _SUFFIXES if width <= MAX_HEX_WIDTH else (".mif",)
    else:
        suffixes = (suffix,)
    for kind in suffixes:
        bound = dump_bound(width, depth, kind)
        if bound > MAX_FILE_BYTES:
            raise MemoryFileError(
                f"a {kind} dump of {depth} words of {width} bits can reach {bound} bytes; "
                f"the limit is {MAX_FILE_BYTES} bytes"
            )


def serialize(words: Sequence[int], suffix: str, width: int) -> bytes:
    """Encode ``words`` (address 0 first) as a Quartus-style ``.mif`` or ``.hex`` dump.

    Geometries whose dump could exceed :data:`MAX_FILE_BYTES` are refused up front.
    """
    depth = len(words)
    kind = _check_suffix(suffix)
    check_dump_size(width, depth, kind)
    limit = 1 << width
    for address, word in enumerate(words):
        if not isinstance(word, int) or isinstance(word, bool) or not 0 <= word < limit:
            raise MemoryFileError(f"word {address} is not a {width}-bit unsigned value")
    if kind == ".mif":
        return _serialize_mif(words, width)
    return _serialize_hex(words, width)


# --------------------------------------------------------------------------- shared


def _check_geometry(width: int, depth: int) -> None:
    if not 1 <= width <= MAX_WIDTH:
        raise MemoryFileError(f"memory width must be 1..{MAX_WIDTH} bits, not {width}")
    if not 1 <= depth <= MAX_DEPTH:
        raise MemoryFileError(f"memory depth must be 1..{MAX_DEPTH} words, not {depth}")


def _check_suffix(suffix: str) -> str:
    if suffix not in _SUFFIXES:
        raise MemoryFileError("memory file name must end in lowercase .mif or .hex")
    return suffix


class _Memory:
    """Destination words plus the single place that defines overlap semantics.

    Only the first ``size`` words are kept (the words that reach the instance); an
    assignment beyond them still counts against :data:`MAX_WORD_WRITES`.
    """

    def __init__(self, size: int) -> None:
        self.words = [UNSPECIFIED_FILL] * size
        self._writes = 0

    def store(self, first: int, values: Sequence[int], count: int, where: str) -> None:
        """Write ``count`` words from ``first``, repeating ``values`` cyclically."""
        self._writes += count
        if self._writes > MAX_WORD_WRITES:
            raise MemoryFileError(
                f"{where}: the file's assignments write more than {MAX_WORD_WRITES} words "
                "in total (overlapping assignments count every time)"
            )
        kept = min(count, len(self.words) - first)
        if kept <= 0:
            return
        # A later assignment to an address replaces an earlier one, as in Quartus.
        if len(values) == 1:
            self.words[first : first + kept] = [values[0]] * kept
        else:
            repeats = -(-kept // len(values))
            self.words[first : first + kept] = (list(values) * repeats)[:kept]


# ------------------------------------------------------------------------------ MIF


class _MifParser:
    def __init__(self, text: str, width: int, depth: int) -> None:
        self._width = width
        self._instance_depth = depth
        # Entries are checked against the file's own DEPTH once the header is read.
        self._depth = depth
        # Tokens are produced lazily with one token of lookahead so memory stays bounded.
        self._tokens = self._tokenize(text)
        self._current = next(self._tokens)

    @staticmethod
    def _tokenize(text: str) -> Iterator[tuple[str, str, int]]:
        line = 1
        position = 0
        for match in _MIF_TOKEN.finditer(text):
            line += text.count("\n", position, match.start())
            position = match.start()
            kind = match.lastgroup
            value = match.group()
            if kind == "bad":
                if value == "%":
                    raise MemoryFileError(f"MIF line {line}: unterminated % comment")
                raise MemoryFileError(f"MIF line {line}: unexpected character {value!r}")
            if kind in ("word", "punct", "dots"):
                yield kind, value, line
        line += text.count("\n", position)
        while True:
            yield "eof", "", line

    # token helpers
    def _peek(self) -> tuple[str, str, int]:
        return self._current

    def _next(self) -> tuple[str, str, int]:
        token = self._current
        self._current = next(self._tokens)
        return token

    def _expect(self, value: str, context: str) -> int:
        kind, text, line = self._next()
        if kind == "eof":
            raise MemoryFileError(f"MIF line {line}: file ends before {value!r} {context}")
        if text.upper() != value:
            raise MemoryFileError(f"MIF line {line}: expected {value!r} {context}, got {text!r}")
        return line

    def _word(self, context: str) -> tuple[str, int]:
        kind, text, line = self._next()
        if kind != "word":
            found = "end of file" if kind == "eof" else repr(text)
            raise MemoryFileError(f"MIF line {line}: expected {context}, got {found}")
        return text, line

    def parse(self) -> list[int]:
        header = self._parse_header()
        address_radix = header["ADDRESS_RADIX"]
        data_radix = header["DATA_RADIX"]
        self._depth = int(header["DEPTH"])
        # Words past the instance depth are never used, so they are never allocated.
        memory = _Memory(min(self._depth, self._instance_depth))
        while True:
            kind, text, line = self._peek()
            if kind == "word" and text.upper() == "END":
                self._next()
                # Check the terminator without advancing: nothing after 'END;' is lexed.
                kind, text, line = self._peek()
                if kind == "eof":
                    raise MemoryFileError(f"MIF line {line}: file ends before ';' after END")
                if text != ";":
                    raise MemoryFileError(f"MIF line {line}: expected ';' after END, got {text!r}")
                break
            if kind == "eof":
                raise MemoryFileError(f"MIF line {line}: missing 'END;' after CONTENT BEGIN")
            self._parse_entry(memory, address_radix, data_radix)
        # Quartus ignores anything after 'END;'. A file DEPTH smaller than the instance
        # leaves the remaining words 0; a larger one contributes only the first words.
        words = memory.words[: self._instance_depth]
        return words + [UNSPECIFIED_FILL] * (self._instance_depth - len(words))

    def _parse_header(self) -> dict[str, str]:
        header: dict[str, str] = {}
        lines: dict[str, int] = {}
        while True:
            key, line = self._word("a header assignment or CONTENT")
            upper = key.upper()
            if upper == "CONTENT":
                self._expect("BEGIN", "after CONTENT")
                break
            if upper not in _HEADER_KEYS:
                raise MemoryFileError(f"MIF line {line}: unknown header keyword {key!r}")
            if upper in header:
                raise MemoryFileError(f"MIF line {line}: {upper} is specified twice")
            self._expect("=", f"after {upper}")
            value, value_line = self._word(f"a value for {upper}")
            self._expect(";", f"after the {upper} value")
            header[upper] = value.upper()
            lines[upper] = value_line
        for key in ("WIDTH", "DEPTH"):
            if key not in header:
                raise MemoryFileError(f"MIF header is missing the required {key} assignment")
        for key in ("ADDRESS_RADIX", "DATA_RADIX"):
            header.setdefault(key, "HEX")
            lines.setdefault(key, 0)
        for key in ("ADDRESS_RADIX", "DATA_RADIX"):
            if header[key] not in _RADIX_DIGITS:
                raise MemoryFileError(
                    f"MIF line {lines[key]}: {key} must be BIN, OCT, DEC, HEX or UNS, "
                    f"not {header[key]}"
                )
        for key in ("WIDTH", "DEPTH"):
            if not re.fullmatch(r"[0-9]{1,9}", header[key]):
                raise MemoryFileError(
                    f"MIF line {lines[key]}: {key} must be a decimal number, not {header[key]}"
                )
        width = int(header["WIDTH"])
        if width != self._width:
            raise MemoryFileError(
                f"MIF line {lines['WIDTH']}: file WIDTH={width} does not match the memory "
                f"instance width {self._width}"
            )
        if not 1 <= int(header["DEPTH"]) <= MAX_DEPTH:
            raise MemoryFileError(
                f"MIF line {lines['DEPTH']}: DEPTH must be 1..{MAX_DEPTH}, not {header['DEPTH']}"
            )
        return header

    def _parse_entry(self, memory: _Memory, address_radix: str, data_radix: str) -> None:
        kind, text, line = self._peek()
        if kind == "punct" and text == "[":
            self._next()
            first_text, _ = self._word("a range start address")
            first = self._address(first_text, address_radix, line)
            dots_kind, dots_text, dots_line = self._next()
            if dots_kind != "dots":
                found = "end of file" if dots_kind == "eof" else repr(dots_text)
                raise MemoryFileError(f"MIF line {dots_line}: expected '..' in range, got {found}")
            last_text, _ = self._word("a range end address")
            last = self._address(last_text, address_radix, line)
            self._expect("]", "to close the address range")
            if last < first:
                raise MemoryFileError(
                    f"MIF line {line}: address range [{first_text}..{last_text}] is reversed"
                )
            is_range = True
        else:
            first_text, _ = self._word("an address, '[' or END")
            first = last = self._address(first_text, address_radix, line)
            is_range = False
        self._expect(":", "after the address")
        # Every value is validated and counted, but only values that can land in the
        # instance are kept: a list longer than the rest of the instance never wraps
        # within it, so the kept prefix decides every word that is used.
        values: list[int] = []
        total = 0
        keep = max(0, len(memory.words) - first)
        while True:
            kind, text, value_line = self._next()
            if kind == "punct" and text == ";":
                break
            if kind != "word":
                found = "end of file" if kind == "eof" else repr(text)
                raise MemoryFileError(
                    f"MIF line {value_line}: expected a value or ';', got {found}"
                )
            value = self._value(text, data_radix, value_line)
            total += 1
            if total <= keep:
                values.append(value)
            if total > self._depth:
                raise MemoryFileError(f"MIF line {line}: more values than the memory depth")
        if not total:
            raise MemoryFileError(f"MIF line {line}: address {first_text} has no value")
        where = f"MIF line {line}"
        if is_range:
            count = last - first + 1
            if total > count:
                # Not observed in Quartus; refuse rather than guess which values apply.
                raise MemoryFileError(
                    f"{where}: {total} values for an address range of {count} words"
                )
            # Quartus repeats a value list cyclically over the range.
            memory.store(first, values, count, where)
            return
        if first + total > self._depth:
            raise MemoryFileError(
                f"{where}: {total} values from address {first_text} run past "
                f"the memory depth {self._depth}"
            )
        memory.store(first, values, total, where)

    def _address(self, text: str, radix: str, line: int) -> int:
        if radix == "DEC" and text.startswith("-"):
            raise MemoryFileError(f"MIF line {line}: address {text} is negative")
        address = _parse_digits(text, radix, line, "address")
        if address >= self._depth:
            raise MemoryFileError(
                f"MIF line {line}: address {text} exceeds the file DEPTH {self._depth}"
            )
        return address

    def _value(self, text: str, radix: str, line: int) -> int:
        value = _parse_digits(text, radix, line, "value")
        width = self._width
        if radix == "DEC" and value < 0:
            if value < -(1 << (width - 1)):
                raise MemoryFileError(
                    f"MIF line {line}: value {text} does not fit in {width} signed bits"
                )
            return value + (1 << width)
        if value >> width:
            raise MemoryFileError(f"MIF line {line}: value {text} does not fit in {width} bits")
        return value


def _parse_digits(text: str, radix: str, line: int, what: str) -> int:
    base, pattern = _RADIX_DIGITS[radix]
    if not pattern.fullmatch(text):
        raise MemoryFileError(f"MIF line {line}: {what} {text!r} is not a valid {radix} number")
    negative = text.startswith("-")
    digits = text.lstrip("-").lstrip("0")
    if len(digits) > _MAX_DIGITS[base]:
        raise MemoryFileError(f"MIF line {line}: {what} {text[:20]}... is too large")
    value = int(digits, base) if digits else 0
    return -value if negative else value


def _address_digits(depth: int) -> int:
    # Quartus dumps for DEPTH 16, 32, 64, 100 and 256 use the hex digit count of DEPTH.
    return len(f"{depth:X}")


def _mif_header(width: int, depth: int) -> list[str]:
    return [
        DUMP_COMMENT,
        "",
        f"WIDTH={width};",
        f"DEPTH={depth};",
        "",
        "ADDRESS_RADIX=HEX;",
        "DATA_RADIX=BIN;",
        "",
        "CONTENT BEGIN",
    ]


def _serialize_mif(words: Sequence[int], width: int) -> bytes:
    depth = len(words)
    digits = _address_digits(depth)
    eol = _EOL.encode("ascii")
    # One growing buffer; no list of lines or joined copy is kept alongside it.
    output = bytearray()
    for line in _mif_header(width, depth):
        output += line.encode("ascii") + eol
    start = 0
    while start < depth:
        value = words[start]
        end = start
        while end + 1 < depth and words[end + 1] == value:
            end += 1
        if end - start + 1 >= MIN_COLLAPSED_RUN:
            address = f"[{start:0{digits}X}..{end:0{digits}X}]"
        else:
            address = f"{start:0{digits}X}"
            end = start
        output += f"\t{address}  :   {value:0{width}b};".encode("ascii") + eol
        start = end + 1
    output += b"END;" + eol
    return bytes(output)


# ------------------------------------------------------------------------ Intel HEX


def _check_hex_width(width: int) -> int:
    if width > MAX_HEX_WIDTH:
        raise MemoryFileError(
            f"Intel HEX cannot hold {width}-bit words (limit {MAX_HEX_WIDTH}); use .mif"
        )
    return (width + 7) // 8


def _hex_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(number, line)`` one line at a time, so no list of every line is built.

    A line longer than any record is refused before it is copied or converted, so the
    memory used does not grow with the length of a line.
    """
    start = 0
    number = 1
    while start <= len(text):
        end = text.find("\n", start)
        if end < 0:
            end = len(text)
        length = end - start
        if length and text[end - 1] == "\r":
            length -= 1
        if length > MAX_HEX_LINE:
            raise MemoryFileError(
                f"HEX line {number}: line has {length} characters; the longest Intel HEX "
                f"record has {MAX_HEX_LINE}"
            )
        yield number, text[start:end]
        start = end + 1
        number += 1


def _parse_hex(text: str, width: int, depth: int) -> list[int]:
    word_bytes = _check_hex_width(width)
    memory = _Memory(depth)
    base = 0
    for number, raw in _hex_lines(text):
        record = raw.strip(" \t\r")
        if not record:
            continue
        where = f"HEX line {number}"
        match = _HEX_RECORD.fullmatch(record)
        if match is None:
            raise MemoryFileError(f"{where}: not an Intel HEX record")
        payload = bytes.fromhex(match.group(1))
        if len(payload) < 5 or len(payload) != payload[0] + 5:
            raise MemoryFileError(f"{where}: record length does not match its byte count")
        if sum(payload) & 0xFF:
            raise MemoryFileError(f"{where}: checksum mismatch")
        count = payload[0]
        offset = int.from_bytes(payload[1:3], "big")
        record_type = payload[3]
        body = payload[4:-1]
        if record_type == 0x00:
            # Byte-multiple widths may carry several consecutive words per record, as
            # Quartus accepts; other widths need exactly one word per record.
            if count == 0 or count % word_bytes or (width % 8 and count != word_bytes):
                raise MemoryFileError(
                    f"{where}: data record holds {count} bytes; a {width}-bit word "
                    f"needs {word_bytes}"
                )
            mask = (1 << width) - 1
            for index in range(count // word_bytes):
                address = base + offset + index
                if address >= depth:
                    continue  # Quartus ignores words beyond the memory depth.
                chunk = body[index * word_bytes : (index + 1) * word_bytes]
                # Quartus keeps only the low ``width`` bits of each word.
                memory.store(address, [int.from_bytes(chunk, "big") & mask], 1, where)
        elif record_type == 0x01:
            if count != 0:
                raise MemoryFileError(f"{where}: end-of-file record must hold no data")
            return memory.words  # Quartus ignores anything after the EOF record.
        elif record_type in (0x02, 0x04):
            if count != 2:
                raise MemoryFileError(f"{where}: extended address record must hold 2 bytes")
            upper = int.from_bytes(body, "big")
            base = upper << 4 if record_type == 0x02 else upper << 16
        elif record_type in (0x03, 0x05):
            if count != 4:
                raise MemoryFileError(f"{where}: start address record must hold 4 bytes")
        else:
            raise MemoryFileError(f"{where}: unsupported record type {record_type:02X}")
    raise MemoryFileError("HEX file has no end-of-file record (:00000001FF)")


def _hex_record(record_type: int, offset: int, body: bytes) -> str:
    payload = bytes((len(body), offset >> 8, offset & 0xFF, record_type)) + body
    checksum = -sum(payload) & 0xFF
    return f":{payload.hex().upper()}{checksum:02X}"


def _serialize_hex(words: Sequence[int], width: int) -> bytes:
    word_bytes = _check_hex_width(width)
    eol = _EOL.encode("ascii")
    output = bytearray()
    upper = 0
    for address, word in enumerate(words):
        if address >> 16 != upper:
            upper = address >> 16
            output += _hex_record(0x04, 0, upper.to_bytes(2, "big")).encode("ascii") + eol
        record = _hex_record(0x00, address & 0xFFFF, word.to_bytes(word_bytes, "big"))
        output += record.encode("ascii") + eol
    output += _HEX_EOF_RECORD.encode("ascii") + eol
    return bytes(output)
