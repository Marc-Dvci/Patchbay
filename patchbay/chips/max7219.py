"""Maxim MAX7219 serially interfaced 8-digit LED display driver, driving an 8x8 LED matrix, SPI interface.

Source: Maxim Integrated, "MAX7219/MAX7221 Serially Interfaced, 8-Digit LED Display Drivers" (datasheet). What follows
from it:
  * a frame is 16 bits, MSB first: D15-D12 don't care, D11-D8 the register address, D7-D0 the data;
  * while chip select is low the frames shift through a 16-bit register; when chip select rises the last 16 bits
    clocked in are loaded into the addressed register, so an earlier frame in the same assertion is lost;
  * DOUT is the top bit of that register, so the reply is DIN delayed by 16 clocks, which daisy-chaining relies on;
  * address 0x0 is the no-op register; 0x1 to 0x8 are digits 0 to 7, which drive the rows of the matrix;
  * 0x9 is decode mode, one bit per digit (1 selects code B); 0xA is intensity (D3-D0, 16 steps); 0xB is scan limit
    (D2-D0: digits 0 to the limit are scanned); 0xC is shutdown (D0 = 1 is normal operation, 0 is shutdown); 0xF is
    display test (D0 = 1 lights every LED, the digit registers are unchanged);
  * with no decoding a digit register drives the segments DP and A to G from D7 to D0; code B takes D3-D0 as a
    character and keeps D7 as the decimal point.
Modelling choices: the chip keeps no time, so the clock is only stored, to match the other chips' constructors.
Power-up is shutdown with the digits blank, decode off, intensity 0, scan limit 7 and display test off. Code B shows
the usual seven-segment characters for 0 to 9, then '-', E, H, L, P and blank for 0xA to 0xF. Addresses 0x0, 0xD and
0xE change no register. An assertion that clocks fewer than 16 bits loads nothing. Shutdown blanks the display, test
pattern included, and the test pattern lights only the digits within the scan limit. Bit 7 of a row is the leftmost
column, which is how the QNX samples address a pixel (x = 0 is bit 7).
"""

from __future__ import annotations

from ..clock import Clock

REG_NOOP = 0x0
REG_DECODE = 0x9
REG_INTENSITY = 0xA
REG_SCAN_LIMIT = 0xB
REG_SHUTDOWN = 0xC
REG_DISPLAY_TEST = 0xF

# Segment byte per code-B value: bit 6 = A, 5 = B, 4 = C, 3 = D, 2 = E, 1 = F, 0 = G.
CODE_B = (
    0x7E,
    0x30,
    0x6D,
    0x79,
    0x33,
    0x5B,
    0x5F,
    0x70,  # 0 1 2 3 4 5 6 7
    0x7F,
    0x7B,
    0x01,
    0x4F,
    0x37,
    0x0E,
    0x67,
    0x00,  # 8 9 - E H L P blank
)


def digit_lights(raw: int, decoded: bool) -> int:
    """The segment byte a digit register drives: the register itself, or with code B the character for D3-D0."""
    if decoded:
        return (raw & 0x80) | CODE_B[raw & 0x0F]
    return raw


def picture(row: int) -> str:
    return "".join("#" if (row >> (7 - x)) & 1 else "." for x in range(8))


class Max7219:
    name = "MAX7219"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.digits = [0] * 8
        self.decode = 0
        self.intensity = 0
        self.scan_limit = 7
        self.shutdown = True
        self.display_test = False
        self._shift = 0  # the 16-bit shift register; its top bit is DOUT and it is not cleared between assertions

    def exchange(self, tx: bytes) -> bytes:
        """One chip-select assertion: the reply is DIN delayed by 16 clocks, and the last 16 bits clocked in load."""
        out = bytearray()
        for byte in tx:
            reply = 0
            for k in range(7, -1, -1):
                reply = (reply << 1) | ((self._shift >> 15) & 1)
                self._shift = ((self._shift << 1) | ((byte >> k) & 1)) & 0xFFFF
            out.append(reply)
        if len(tx) >= 2:
            self._load(self._shift)
        return bytes(out)

    def _load(self, frame: int) -> None:
        addr = (frame >> 8) & 0x0F
        data = frame & 0xFF
        if 0x1 <= addr <= 0x8:
            self.digits[addr - 1] = data
        elif addr == REG_DECODE:
            self.decode = data
        elif addr == REG_INTENSITY:
            self.intensity = data & 0x0F
        elif addr == REG_SCAN_LIMIT:
            self.scan_limit = data & 0x07
        elif addr == REG_SHUTDOWN:
            self.shutdown = (data & 0x01) == 0
        elif addr == REG_DISPLAY_TEST:
            self.display_test = (data & 0x01) == 1
        # REG_NOOP, 0xD and 0xE change nothing

    def rows(self) -> list[int]:
        """The 8 rows as the LEDs show them now: blank in shutdown, all lit under display test, and never lit above
        the scan limit."""
        out: list[int] = []
        for r in range(8):
            if self.shutdown or r > self.scan_limit:
                out.append(0)
            elif self.display_test:
                out.append(0xFF)
            else:
                out.append(digit_lights(self.digits[r], bool((self.decode >> r) & 1)))
        return out

    def state(self) -> dict[str, object]:
        rows = self.rows()
        return {
            "rows": rows,
            "display": [picture(row) for row in rows],
            "intensity": self.intensity,
            "shutdown": self.shutdown,
            "display_test": self.display_test,
        }


def _register_text(addr: int, data: int) -> str:
    if 0x1 <= addr <= 0x8:
        return f"MAX7219 DIGIT{addr - 1} = 0b{data:08b}"
    if addr == REG_DECODE:
        return f"MAX7219 DECODE = 0b{data:08b}"
    if addr == REG_INTENSITY:
        return f"MAX7219 INTENSITY = {data & 0x0F}"
    if addr == REG_SCAN_LIMIT:
        return f"MAX7219 SCAN_LIMIT = {data & 0x07}"
    if addr == REG_SHUTDOWN:
        return f"MAX7219 SHUTDOWN = {data & 1} ({'normal operation' if data & 1 else 'shutdown'})"
    if addr == REG_DISPLAY_TEST:
        return f"MAX7219 DISPLAY_TEST = {data & 1} ({'all LEDs on' if data & 1 else 'normal'})"
    if addr == REG_NOOP:
        return "MAX7219 NO-OP"
    return f"MAX7219 ADDR 0x{addr:X} = 0b{data:08b} (no register)"


def describe(cs: int, tx: bytes, rx: bytes, ok: bool) -> str:
    """One line for one chip-select assertion: the register write the chip loads, or why none."""
    if not ok:
        return f"MAX7219 CS{cs} transfer failed ({len(tx)} bytes out, {len(rx)} back)"
    if len(tx) < 2:
        return f"MAX7219 CS{cs} short transfer, nothing loaded ({len(tx)} of 2 bytes)"
    line = _register_text(tx[-2] & 0x0F, tx[-1])
    if len(tx) > 2:
        line += f" (last 16 bits of {len(tx)} bytes)"
    return line
