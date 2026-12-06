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

"""JTAG chain scanning over the original USB-Blaster command protocol.

Only Intel/Altera IDCODE TAPs with measured, Capture-IR-validated 10-bit
instruction registers are accepted. Device numbers start at one, nearest TDO.
No programming instructions are issued by discovery.
"""

import time

# Seconds allowed for the final write of a cooperative close.
RELEASE_TIMEOUT = 0.1


class JtagError(OSError):
    """The connected chain cannot be scanned safely by this implementation.

    ``category`` is the juart error code: "target" for a chain this driver does
    not support, "connection" when the board or cable does not answer.
    """

    def __init__(self, message, category="target"):
        super().__init__(message)
        self.category = category


class JtagChain:
    _BASE = 0x2C  # Output enable, nCE, nCS; never assert programming pins.
    _MAX_DEVICES = 16
    _IR_BITS = 10
    # Queued command bytes per cable write in dr_write_many.
    _BATCH_BYTES = 16384

    def __init__(self, transport):
        self.transport = transport
        self._queue = None
        self.devices = []
        self.ir_lengths = []
        self._selected = None
        self.reset()
        self._tms((1, 0, 0))  # IDLE -> SELECT-DR -> CAPTURE-DR -> SHIFT-DR.
        bits = 32 * (self._MAX_DEVICES + 1)
        captured = self._shift(bits, (1 << bits) - 1, read=True)
        if captured in (0, (1 << bits) - 1):
            # TDO never changed: no TAP shifted an IDCODE or the injected ones out.
            raise JtagError(
                "No JTAG device answered (TDO stuck {}); check that the board is powered "
                "and the cable is connected to it".format("low" if captured == 0 else "high"),
                "connection",
            )
        for index in range(self._MAX_DEVICES + 1):
            device = (captured >> (32 * index)) & 0xFFFFFFFF
            if device == 0xFFFFFFFF:
                break
            if index == self._MAX_DEVICES:
                raise JtagError("JTAG chain exceeds 16 devices")
            if device == 0 or not device & 1:
                raise JtagError("Invalid IDCODE chain; TAPs without IDCODE are unsupported")
            if (device >> 1) & 0x7FF != 0x06E:
                raise JtagError("Unsupported non-Intel/Altera TAP IDCODE 0x{:08x}".format(device))
            self.devices.append(device)
        if not self.devices:
            raise JtagError(
                "No JTAG devices detected (TDO stuck high or disconnected)", "connection"
            )
        self._validate_ir()
        self.ir_lengths = [self._IR_BITS] * len(self.devices)

    def _exchange(self, commands, read_count):
        if self._queue is not None:
            # Write-only batching (dr_write_many): no reply is expected or read.
            if read_count:
                raise JtagError("Internal error: TDO read requested during a batched write")
            self._queue.extend(commands)
            return b""
        result = self.transport.exchange(bytes(commands), read_count)
        if not isinstance(result, bytes) or len(result) != read_count:
            raise JtagError("USB-Blaster returned an incomplete scan response", "connection")
        return result

    def _tms(self, sequence):
        commands = bytearray()
        level = self._BASE
        for bit in sequence:
            level = self._BASE | (2 if bit else 0)
            commands.extend((level, level | 1))
        commands.append(level)  # Byte-shift mode requires TCK initially low.
        self._exchange(commands, 0)

    def reset(self):
        """TMS-only TAP reset followed by RUN-TEST/IDLE; no nCONFIG pulse."""
        self._selected = None
        self._tms((1, 1, 1, 1, 1, 0))

    def _shift(self, bits, value, read=False, exit_shift=True):
        # Bytes shift LSB first. Leave at least one bit to clock with TMS=1.
        # With initial TCK low, byte mode outputs on rising and samples on
        # falling TCK. Bitbang READ is requested on the high command, as in
        # the public USB-Blaster protocol reference (returned sample bit 0).
        byte_count = (bits - (1 if exit_shift else 0)) // 8
        captured = 0
        offset = 0
        while byte_count:
            count = min(63, byte_count)
            mask = (1 << (8 * count)) - 1
            payload = ((value >> offset) & mask).to_bytes(count, "little")
            reply = self._exchange(
                bytes([(0xC0 if read else 0x80) | count]) + payload, count if read else 0
            )
            if read:
                captured |= int.from_bytes(reply, "little") << offset
            offset += count * 8
            byte_count -= count
        commands = bytearray()
        tail_bits = bits - offset
        for index in range(tail_bits):
            last = exit_shift and index == tail_bits - 1
            level = self._BASE | (0x10 if (value >> (offset + index)) & 1 else 0)
            if last:
                level |= 2
            commands.extend((level, level | 1 | (0x40 if read else 0)))
            commands.append(level)
        if commands:
            reply = self._exchange(commands, tail_bits if read else 0)
            if read:
                for index, sample in enumerate(reply):
                    captured |= (sample & 1) << (offset + index)
        if exit_shift:
            self._tms((1, 0))  # EXIT1 -> UPDATE -> IDLE.
        return captured

    def _validate_ir(self):
        self._tms((1, 1, 0, 0))  # IDLE -> SHIFT-IR via CAPTURE-IR.
        bound = self._MAX_DEVICES * self._IR_BITS + 1
        ones = (1 << bound) - 1
        capture = self._shift(bound, ones, read=True, exit_shift=False)
        # Flush ones, then locate a single zero marker. This measures total
        # IR length rather than guessing it from IDCODE or Capture-IR data.
        marker_reply = self._shift(bound, ones ^ 1, read=True, exit_shift=False)
        zeros = marker_reply ^ ones
        if not zeros or zeros & (zeros - 1):
            # Stay in SHIFT-IR: never UPDATE an unverified instruction on a
            # chain longer than the supported bound or with a broken TDO.
            raise JtagError(
                "Cannot measure IR chain within 160 bits; unsupported TAP or unstable TDO"
            )
        measured = zeros.bit_length() - 1
        # The marker has left every TAP, leaving all ones (BYPASS). It is now
        # safe to exit even when measured length differs from the expected one.
        self._shift(1, 1, exit_shift=True)
        expected = len(self.devices) * self._IR_BITS
        if measured != expected:
            raise JtagError(
                "Unsupported IR chain length {}; expected {} (10 bits per Intel TAP)".format(
                    measured, expected
                )
            )
        for index in range(len(self.devices)):
            if (capture >> (index * self._IR_BITS)) & 3 != 1:
                raise JtagError(
                    "Capture-IR alignment invalid at device {}; only 10-bit Intel TAPs are supported".format(
                        index + 1
                    )
                )

    def _device(self, device_nr):
        if (
            not isinstance(device_nr, int)
            or isinstance(device_nr, bool)
            or not 1 <= device_nr <= len(self.devices)
        ):
            raise ValueError(
                "device_nr must be 1..{} (nearest TDO first)".format(len(self.devices))
            )
        return device_nr - 1

    @staticmethod
    def _value(bits, value):
        if not isinstance(bits, int) or isinstance(bits, bool) or bits <= 0:
            raise ValueError("bits must be a positive integer")
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 1 << bits:
            raise ValueError("value must be an unsigned integer fitting the scan width")

    def ir_scan(self, device_nr, value):
        """Load one instruction; put every other device into BYPASS."""
        index = self._device(device_nr)
        width = self.ir_lengths[index]
        self._value(width, value)
        total = sum(self.ir_lengths)
        offset = sum(self.ir_lengths[:index])
        instruction = ((1 << total) - 1) ^ (((1 << width) - 1) << offset)
        instruction |= value << offset
        self._selected = None
        self._tms((1, 1, 0, 0))
        self._shift(total, instruction)
        self._selected = device_nr

    def dr_write_many(self, device_nr, bits, values, progress=None):
        """Scan each value through the selected data register without sampling TDO.

        The TMS/TDI command stream is identical to one ``dr_scan`` per value; it is
        queued and handed to the cable in large writes instead of one round trip per
        scan. ``progress(count)`` receives the number of values whose commands were
        fully written; the return value is that count after the last write.
        """
        index = self._device(device_nr)
        values = list(values)
        for value in values:
            self._value(bits, value)
        if self._selected != device_nr:
            raise JtagError("dr_write_many requires ir_scan for the same device after reset")
        queue = bytearray()
        queued = sent = 0

        def flush():
            nonlocal sent
            self._queue = None
            self.transport.exchange(bytes(queue), 0)
            queue.clear()
            sent = queued
            if progress is not None:
                progress(sent)

        try:
            for value in values:
                self._queue = queue
                self._tms((1, 0, 0))
                self._shift(bits + len(self.devices) - 1, value << index)
                queued += 1
                if len(queue) >= self._BATCH_BYTES:
                    flush()
            if queue:
                flush()
        finally:
            self._queue = None
        return sent

    def dr_scan(self, device_nr, bits, value):
        """Scan selected data register with one BYPASS bit per other TAP.

        ir_scan for this same device must have succeeded since the last reset.
        Repeated data scans keep the instruction and selected device unchanged.
        """
        index = self._device(device_nr)
        self._value(bits, value)
        if self._selected != device_nr:
            raise JtagError("dr_scan requires ir_scan for the same device after reset")
        self._tms((1, 0, 0))
        # The first bits clocked in/out belong to the device nearest TDO.
        captured = self._shift(bits + len(self.devices) - 1, value << index, read=True)
        return (captured >> index) & ((1 << bits) - 1)


# The level every completed scan ends on, with only the output-enable bit cleared.
_RELEASE = bytes([JtagChain._BASE & ~0x20])


def release(transport):
    """Stop driving the cable's outputs before a cooperative close; best effort.

    Every completed scan leaves the TAP in RUN-TEST/IDLE with TCK and TMS low. The
    one byte sent here keeps those levels and nCE/nCS deasserted and clears only
    the output enable: no TCK edge occurs, so the TAP, its instruction and the
    design's SLD state stay as the last scan left them. A TAP that a failed IR
    measurement parked in SHIFT-IR stays there too, as every way out of it passes
    UPDATE-IR.

    The write has its own short deadline, because the deadline of the last
    operation may have passed. A cable that is closed already, or that fails this
    write, raises nothing here: the caller closes the device next.
    """
    try:
        transport.set_deadline(time.monotonic() + RELEASE_TIMEOUT)
        transport.exchange(_RELEASE, 0)
    except Exception:
        pass
