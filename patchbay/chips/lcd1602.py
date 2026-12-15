"""Hitachi HD44780-compatible 16x2 character LCD behind an NXP PCF8574 I2C backpack, I2C interface.

Source: NXP, "PCF8574/PCF8574A Remote 8-bit I/O expander for I2C-bus with interrupt", Rev. 5 (2013), sections 8.2
(writing to the port), 8.3 (reading from a port) and 8.4 (power-on reset); Hitachi, "HD44780U Dot Matrix Liquid Crystal
Display Controller/Driver", by name only.
What follows from them:
  * the expander has no register pointer: each byte after the address becomes the port state once it is acknowledged,
    and the next byte overwrites it (PCF8574 section 8.2);
  * a read returns the pin levels (section 8.3), and the port powers on high (section 8.4);
  * the controller latches D4 to D7 on the falling edge of E, with RS choosing data or instruction and R/W choosing
    read or write (HD44780U);
  * after power-on it is in 8-bit mode. Function set 0x3 sent as a nibble, three times, and then 0x2 switch it to
    4-bit mode, where each byte takes two E pulses, high nibble first (HD44780U);
  * its instructions: clear display, return home, entry mode set, display on/off control, cursor or display shift,
    function set, CGRAM and DDRAM address set, and a read of the busy flag with the address counter (HD44780U);
  * DDRAM line 1 starts at 0x00 and line 2 at 0x40 (HD44780U).
Modelling choices:
  * the backpack wires P0 to RS, P1 to R/W, P2 to E, P3 to the backlight and P4 to P7 to D4 to D7, as the sample's
    #defines do. D0 to D3 are not wired, so 8-bit mode latches only the high nibble, with the low one at zero;
  * the controller takes RS and D4 to D7 as they stood on the pins just before the byte that brings E low, that is
    while E was still high. Data that changes in the same port update as E therefore still latches with that pulse;
  * the busy flag always reads clear. Execution times (1.52 ms for clear and home, 37 us for the rest) are noted but
    never block, since the sample does not poll the flag;
  * the visible window is 16 of the 40 columns of each DDRAM line, moved by display shift. Codes 0x20 to 0x7E show as
    their ASCII character and others as '?', since the character ROM is not modelled;
  * power-on clears DDRAM and leaves the display off, with the cursor off and the entry mode incrementing.
"""

from __future__ import annotations

from ..clock import Clock
from ..i2c_bus import I2cChip

PIN_RS = 0x01
PIN_RW = 0x02
PIN_E = 0x04
PIN_BACKLIGHT = 0x08
PORT_POWER_ON = 0xFF  # PCF8574 section 8.4: the I/Os start as inputs with a weak pull-up, so they read high
WINDOW = 16
LINE_COLUMNS = 40
LINE_START = (0x00, 0x40)
CLEAR_DISPLAY = 0x01
RETURN_HOME = 0x02


def _step(ac: int, increment: bool) -> int:
    return (ac + 1 if increment else ac - 1) & 0x7F


def _glyph(value: int) -> str:
    return chr(value) if 0x20 <= value <= 0x7E else "?"


class Lcd1602(I2cChip):
    name = "LCD1602"

    def __init__(self, clock: Clock, address: int = 0x27) -> None:
        if not (0x20 <= address <= 0x27 or 0x38 <= address <= 0x3F):
            raise ValueError("the PCF8574 answers at 0x20 to 0x27 and the PCF8574A at 0x38 to 0x3F (A0 to A2)")
        self.address = address
        self.clock = clock
        self.port = PORT_POWER_ON  # the pin levels as the host last wrote them
        self.drive: int | None = None  # the nibble the controller puts on D4 to D7 during a read pulse
        self.read_low = False  # whether the next read pulse carries the low nibble
        self.half: tuple[bool, int] | None = None  # a high nibble (RS, value) waiting for its low nibble
        self.eight_bit = True
        self.two_lines = False
        self.ddram = bytearray(b" " * 0x80)  # power-on clears the display
        self.ac = 0
        self.scroll = 0
        self.increment = True
        self.shift_on_write = False
        self.display_on = False
        self.cursor_on = False
        self.blink_on = False

    # --- expander ----------------------------------------------------------------------------------------------------
    def write(self, data: bytes) -> bool:
        for value in data:
            self._present(value)
        return True

    def read(self, n: int) -> bytes:
        level = self.port if self.drive is None else (self.port & 0x0F) | (self.drive << 4)
        return bytes([level] * n)

    def _present(self, value: int) -> None:
        before = self.port
        self.port = value
        was_e = bool(before & PIN_E)
        e = bool(value & PIN_E)
        rw = bool(value & PIN_RW)
        rs = bool(value & PIN_RS)
        if rw and e:
            if not was_e:
                self.drive = self._read_pulse(rs)
        else:
            self.drive = None
        if was_e and not e and not (before & PIN_RW):
            # the falling edge latches the pins as they were before this byte: E is still high there
            self.read_low = False
            self._latch(before >> 4, bool(before & PIN_RS))

    # --- controller ------------------------------------------------------------------------------------------
    def _latch(self, nibble: int, rs: bool) -> None:
        if self.eight_bit:
            self._byte(nibble << 4, rs)  # D0 to D3 are not wired, so the low nibble is zero
            return
        if self.half is None:
            self.half = (rs, nibble)
            return
        high_rs, high = self.half
        self.half = None
        self._byte((high << 4) | nibble, high_rs)

    def _byte(self, value: int, rs: bool) -> None:
        if rs:
            self._write_char(value)
        else:
            self._instruction(value)

    def _write_char(self, value: int) -> None:
        self.ddram[self.ac] = value
        self.ac = _step(self.ac, self.increment)
        if self.shift_on_write:
            self.scroll = (self.scroll + (1 if self.increment else -1)) % LINE_COLUMNS

    def _instruction(self, value: int) -> None:
        if value == CLEAR_DISPLAY:
            self.ddram[:] = b" " * 0x80
            self.ac = 0
            self.scroll = 0
        elif (value & 0xFE) == RETURN_HOME:
            self.ac = 0
            self.scroll = 0
        elif (value & 0xFC) == 0x04:  # entry mode set
            self.increment = bool(value & 0x02)
            self.shift_on_write = bool(value & 0x01)
        elif (value & 0xF8) == 0x08:  # display on/off control
            self.display_on = bool(value & 0x04)
            self.cursor_on = bool(value & 0x02)
            self.blink_on = bool(value & 0x01)
        elif (value & 0xF0) == 0x10:  # cursor or display shift
            right = bool(value & 0x04)
            if value & 0x08:  # display shift: R/L low moves the text left, so the window moves right over DDRAM
                self.scroll = (self.scroll + (-1 if right else 1)) % LINE_COLUMNS
            else:
                self.ac = (self.ac + (1 if right else -1)) & 0x7F
        elif (value & 0xE0) == 0x20:  # function set
            self.eight_bit = bool(value & 0x10)
            self.two_lines = bool(value & 0x08)
        elif value & 0x80:  # DDRAM address set
            self.ac = value & 0x7F
        # 0x00 is not an instruction, and CGRAM address set (0x40 to 0x7F) needs no state: glyphs are not modelled

    def _read_pulse(self, rs: bool) -> int:
        """One E pulse of a read. The controller drives the busy flag (clear) and the address counter when RS is low,
        and the DDRAM byte at the address counter when RS is high, one nibble per pulse, high nibble first."""
        byte = self.ddram[self.ac] if rs else self.ac
        nibble = (byte & 0x0F) if self.read_low else (byte >> 4)
        if self.read_low and rs:
            self.ac = _step(self.ac, self.increment)
        self.read_low = not self.read_low
        return nibble

    # --- state -------------------------------------------------------------------------------------------------
    def _line(self, row: int) -> str:
        start = LINE_START[row]
        return "".join(_glyph(self.ddram[start + (self.scroll + c) % LINE_COLUMNS]) for c in range(WINDOW))

    def _cursor(self) -> tuple[int, int]:
        row = 1 if self.ac >= LINE_START[1] else 0
        return row, (self.ac - LINE_START[row] - self.scroll) % LINE_COLUMNS

    def state(self) -> dict[str, object]:
        """What a panel shows. Lines are blank while the display is off; the cursor column may lie beyond the 16
        visible columns, which is when the cursor is off screen."""
        lines = [self._line(0), self._line(1)] if self.display_on else [" " * WINDOW, " " * WINDOW]
        row, col = self._cursor()
        return {
            "lines": lines,
            "backlight": bool(self.port & PIN_BACKLIGHT),
            "display_on": self.display_on,
            "cursor_on": self.cursor_on,
            "cursor": [row, col],
        }


def _falling_edges(written: bytes) -> list[tuple[bool, int]]:
    """(RS, nibble) for each E falling edge in a write, taken from the pins just before the byte that brings E low.
    A pulse whose high byte is in an earlier transfer is not seen, since the first byte has nothing before it."""
    latches: list[tuple[bool, int]] = []
    for before, after in zip(written, written[1:], strict=False):
        if (before & PIN_E) and not (after & PIN_E) and not (before & PIN_RW):
            latches.append((bool(before & PIN_RS), before >> 4))
    return latches


def _meaning(value: int, rs: bool) -> str:
    if rs:
        return f"data {chr(value)!r}" if 0x20 <= value <= 0x7E else f"data {value:#04x}"
    if value == CLEAR_DISPLAY:
        return "clear display"
    if (value & 0xFE) == RETURN_HOME:
        return "return home"
    if (value & 0xFC) == 0x04:
        return "entry mode set"
    if (value & 0xF8) == 0x08:
        return "display on" if value & 0x04 else "display off"
    if (value & 0xF0) == 0x10:
        return "cursor or display shift"
    if (value & 0xE0) == 0x20:
        return "function set"
    if value & 0x80:
        return f"DDRAM address {value & 0x7F:#04x}"
    if (value & 0xC0) == 0x40:
        return "CGRAM address"
    return f"instruction {value:#04x} (not defined)"


def describe(ops: list[tuple[bool, bytes, bool]]) -> str:
    """One short line for one combined transaction to the chip. Each op is (is_read, data, ok), where data is the
    bytes written or read. Only the E pulses inside the transaction are decoded."""
    if not all(ok for _, _, ok in ops):
        return "LCD1602 transfer not acknowledged"
    written = b"".join(data for is_read, data, _ in ops if not is_read)
    read = b"".join(data for is_read, data, _ in ops if is_read)
    parts: list[str] = []
    latches = _falling_edges(written)
    for i in range(0, len(latches) - 1, 2):
        (rs, high), (_, low) = latches[i], latches[i + 1]
        parts.append(_meaning((high << 4) | low, rs))
    if len(latches) % 2:
        rs, high = latches[-1]
        parts.append(f"nibble {high:#x} with RS={int(rs)}, the low nibble comes in a later transfer")
    if not latches and written:
        if written[-1] & PIN_E:
            parts.append(
                f"E high with RS={int(bool(written[-1] & PIN_RS))}, nibble {written[-1] >> 4:#x}, "
                "falling edge in a later transfer"
            )
        elif all((value & 0xF7) == 0 for value in written):
            parts.append(f"backlight {'on' if written[-1] & PIN_BACKLIGHT else 'off'}")
        else:
            parts.append(f"pins {written.hex(' ')}")
    if read:
        parts.append(f"expander read {read[0]:#04x}")
    return "LCD1602 " + ("; ".join(parts) if parts else "no transfer")
