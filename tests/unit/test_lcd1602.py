"""The LCD1602 model: the lcd-1602 C sample's transfers, the controller's instructions and the expander's reads."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from patchbay.chips import lcd1602 as lcd
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

ADDR = 0x27
CMD = 0
CHR = 1
LINE_1 = 0x80
LINE_2 = 0xC0
BLANK = " " * lcd.WINDOW
# The sample's transfers: 36 for lcd_init, 102 for each lcd_string, 7650 for the marquee (3 cycles of 25 frames)
INIT_TRANSFERS = 36
STRING_TRANSFERS = 102
MARQUEE_TRANSFERS = 7650
CLEAR_TRANSFERS = 6


class SampleDriver:
    """The lcd-1602 C sample's functions, one transfer per smbus call. smbus_write_byte_data sends the register byte
    0x00 before the value; smbus_write_byte sends the value alone (common/rpi_i2c/rpi_i2c.c)."""

    def __init__(self, bus: I2cBus, register_byte: bool) -> None:
        self.bus = bus
        self.register_byte = register_byte
        self.backlight = 0x00

    def write(self, value: int) -> None:
        data = bytes([0x00, value]) if self.register_byte else bytes([value])
        assert self.bus.transfer([Segment(ADDR, False, data)])[0].ok

    def lcd_byte(self, bits: int, mode: int) -> None:
        for nibble in (mode | (bits & 0xF0) | self.backlight, mode | ((bits << 4) & 0xF0) | self.backlight):
            self.write(nibble)
            self.write(nibble | lcd.PIN_E)
            self.write(nibble & ~lcd.PIN_E)

    def lcd_init(self) -> None:
        for bits in (0b00110011, 0b00110010, 0b00000110, 0b00001100, 0b00101000, 0b00000001):
            self.lcd_byte(bits, CMD)

    def lcd_string(self, message: str, line: int) -> None:
        padded = (message + " " * lcd.WINDOW)[: lcd.WINDOW]
        self.lcd_byte(line, CMD)
        for ch in padded:
            self.lcd_byte(ord(ch), CHR)

    def marquee_smooth(self, message: str, line: int, cycles: int) -> None:
        span = len(message) + lcd.WINDOW
        scroll_text = message.ljust(span)
        for _ in range(cycles):
            for pos in range(span):
                self.lcd_string("".join(scroll_text[(pos + i) % span] for i in range(lcd.WINDOW)), line)


def setup() -> tuple[lcd.Lcd1602, I2cBus]:
    chip = lcd.Lcd1602(FakeClock())
    bus = I2cBus()
    bus.attach(chip)
    return chip, bus


def send(bus: I2cBus, *values: int) -> None:
    """Each value as its own single-byte transfer, as the Python sample's write_byte does."""
    for value in values:
        assert bus.transfer([Segment(ADDR, False, bytes([value]))])[0].ok


def read_port(bus: I2cBus) -> int:
    result = bus.transfer([Segment(ADDR, True, length=1)])[0]
    assert result.ok
    return result.data[0]


def nibble(bus: I2cBus, high_bits: int, rs: bool) -> None:
    """One E pulse carrying a nibble on D4 to D7, backlight on."""
    base = (high_bits << 4) | lcd.PIN_BACKLIGHT | (lcd.PIN_RS if rs else 0)
    send(bus, base, base | lcd.PIN_E, base & ~lcd.PIN_E)


def byte(bus: I2cBus, value: int, rs: bool) -> None:
    nibble(bus, value >> 4, rs)
    nibble(bus, value & 0x0F, rs)


def initialised() -> tuple[lcd.Lcd1602, I2cBus]:
    chip, bus = setup()
    SampleDriver(bus, register_byte=False).lcd_init()
    return chip, bus


def test_power_on_port_reads_high_and_the_display_is_dark() -> None:
    chip, bus = setup()
    assert read_port(bus) == 0xFF
    state = chip.state()
    assert state["display_on"] is False
    assert state["lines"] == [BLANK, BLANK]
    assert state["backlight"] is True  # the port powers on high (section 8.4), so P3 lights the backlight until written


def test_the_sample_as_issued_shows_its_text_until_the_clear() -> None:
    chip, bus = setup()
    driver = SampleDriver(bus, register_byte=True)
    driver.lcd_init()
    driver.backlight = lcd.PIN_BACKLIGHT
    driver.lcd_string("Hello, world!", LINE_1)
    driver.marquee_smooth("C on QNX!", LINE_2, 3)
    assert len(bus.log) == INIT_TRANSFERS + STRING_TRANSFERS + MARQUEE_TRANSFERS
    state = chip.state()
    assert state["display_on"] is True
    assert state["lines"] == ["Hello, world!   ", " C on QNX!      "]
    assert state["backlight"] is True
    assert chip.eight_bit is False
    driver.backlight = 0
    driver.lcd_byte(0x01, CMD)
    assert len(bus.log) == INIT_TRANSFERS + STRING_TRANSFERS + MARQUEE_TRANSFERS + CLEAR_TRANSFERS
    state = chip.state()
    assert state["lines"] == [BLANK, BLANK]
    assert state["backlight"] is False


def test_the_same_transfers_without_the_register_byte_show_the_sample_text() -> None:
    chip, bus = setup()
    driver = SampleDriver(bus, register_byte=False)
    driver.lcd_init()
    driver.backlight = lcd.PIN_BACKLIGHT
    driver.lcd_string("Hello, world!", LINE_1)
    driver.marquee_smooth("C on QNX!", LINE_2, 3)
    state = chip.state()
    assert state["lines"] == ["Hello, world!   ", " C on QNX!      "]
    assert state["display_on"] is True
    assert state["backlight"] is True
    driver.backlight = 0
    driver.lcd_byte(0x01, CMD)
    state = chip.state()
    assert state["lines"] == [BLANK, BLANK]
    assert state["backlight"] is False
    assert len(bus.log) == INIT_TRANSFERS + STRING_TRANSFERS + MARQUEE_TRANSFERS + CLEAR_TRANSFERS


def test_the_four_bit_initialisation_is_three_function_sets_then_0x2() -> None:
    chip, bus = setup()
    nibble(bus, 0x3, rs=False)
    nibble(bus, 0x3, rs=False)
    assert chip.eight_bit is True
    nibble(bus, 0x3, rs=False)
    assert chip.eight_bit is True
    nibble(bus, 0x2, rs=False)
    assert chip.eight_bit is False


def test_the_init_commands_set_entry_mode_display_and_two_lines() -> None:
    chip, _ = initialised()
    assert chip.eight_bit is False
    assert chip.two_lines is True
    assert chip.increment is True
    assert chip.shift_on_write is False
    assert chip.display_on is True
    assert chip.cursor_on is False


def test_clear_display_blanks_the_text_and_returns_the_cursor_home() -> None:
    chip, bus = initialised()
    SampleDriver(bus, register_byte=False).lcd_string("Hi", LINE_2)
    assert chip.state()["lines"][1].startswith("Hi")
    byte(bus, lcd.CLEAR_DISPLAY, rs=False)
    state = chip.state()
    assert state["lines"] == [BLANK, BLANK]
    assert state["cursor"] == [0, 0]


def test_the_second_line_is_addressed_at_0x40() -> None:
    chip, bus = initialised()
    byte(bus, LINE_2, rs=False)
    byte(bus, ord("X"), rs=True)
    state = chip.state()
    assert state["lines"] == [BLANK, "X" + " " * 15]
    assert state["cursor"] == [1, 1]


def test_the_backlight_is_bit_3_of_the_last_byte_written() -> None:
    chip, bus = setup()
    send(bus, 0x08)
    assert chip.state()["backlight"] is True
    send(bus, 0x00)
    assert chip.state()["backlight"] is False
    send(bus, 0x0F)
    assert chip.state()["backlight"] is True


def test_a_byte_split_across_transfers_waits_for_its_low_nibble() -> None:
    chip, bus = initialised()
    nibble(bus, 0x4, rs=True)
    assert chip.half == (True, 0x4)
    assert chip.state()["lines"][0] == BLANK
    nibble(bus, 0x8, rs=True)
    assert chip.half is None
    assert chip.state()["lines"][0].startswith("H")


def test_a_falling_edge_latches_the_pins_from_just_before_it() -> None:
    chip, bus = initialised()
    # E high with RS and D4 = 4, then in the same transfer E low with zeros: the latch is the high-E pins
    bus.transfer([Segment(ADDR, False, bytes([0x4D, 0x00]))])
    assert chip.half == (True, 0x4)
    assert lcd.describe([(False, bytes([0x4D, 0x00]), True)]) == (
        "LCD1602 nibble 0x4 with RS=1, the low nibble comes in a later transfer"
    )


def test_display_shift_moves_the_visible_text_and_return_home_resets_it() -> None:
    chip, bus = initialised()
    SampleDriver(bus, register_byte=False).lcd_string("AB", LINE_1)
    byte(bus, 0x18, rs=False)  # cursor or display shift: the display moves left
    assert chip.state()["lines"][0] == "B" + " " * 15
    byte(bus, lcd.RETURN_HOME, rs=False)
    assert chip.state()["lines"][0] == "AB" + " " * 14


def test_entry_mode_with_shift_keeps_the_cursor_fixed_and_the_text_moves_left() -> None:
    chip, bus = initialised()
    byte(bus, 0x80 | 0x0F, rs=False)  # DDRAM address 15, the last column of the window
    byte(bus, 0x07, rs=False)  # entry mode: increment, shift the display
    byte(bus, ord("A"), rs=True)
    byte(bus, ord("B"), rs=True)
    state = chip.state()
    assert state["lines"][0][13:15] == "AB"
    assert state["cursor"] == [0, 15]


def test_a_busy_flag_read_reports_not_busy_and_returns_the_address_counter() -> None:
    chip, bus = initialised()
    byte(bus, 0x80 | 0x45, rs=False)
    send(bus, 0xFE)  # RS low, R/W high, E high: the controller drives the high nibble of the busy flag and counter
    high = read_port(bus)
    assert high == 0x4E  # busy flag (bit 7) clear, address counter bits 6 to 4 = 4, backlight and E bits kept
    send(bus, 0xFA)  # E low
    send(bus, 0xFE)  # second pulse: the low nibble of the address counter
    assert read_port(bus) == 0x5E
    assert chip.ac == 0x45


def test_the_expander_returns_the_pin_levels_it_last_held() -> None:
    _, bus = setup()
    send(bus, 0x49)
    assert read_port(bus) == 0x49


@given(st.lists(st.integers(min_value=0, max_value=255), max_size=64))
def test_any_bytes_are_accepted_and_the_state_stays_serialisable(values: list[int]) -> None:
    chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes(values))])[0].ok
    json.dumps(chip.state())
    read_port(bus)


def test_describe_names_a_character_from_its_two_nibbles_in_one_transfer() -> None:
    h_pulses = bytes([0x49, 0x4D, 0x49, 0x89, 0x8D, 0x89])
    assert lcd.describe([(False, h_pulses, True)]) == "LCD1602 data 'H'"


def test_describe_names_clear_display_and_the_backlight() -> None:
    clear_pulses = bytes([0x08, 0x0C, 0x08, 0x18, 0x1C, 0x18])
    assert lcd.describe([(False, clear_pulses, True)]) == "LCD1602 clear display"
    assert lcd.describe([(False, bytes([0x08]), True)]) == "LCD1602 backlight on"
    assert lcd.describe([(False, bytes([0x00]), True)]) == "LCD1602 backlight off"


def test_describe_shows_a_half_byte_and_the_register_byte_of_the_sample() -> None:
    assert lcd.describe([(False, bytes([0x00, 0x4D]), True)]) == (
        "LCD1602 E high with RS=1, nibble 0x4, falling edge in a later transfer"
    )
    assert lcd.describe([(False, bytes([0x00, 0x49]), True)]) == "LCD1602 pins 00 49"


def test_describe_reports_a_refused_transfer_and_an_expander_read() -> None:
    assert lcd.describe([(False, b"\x00", False)]) == "LCD1602 transfer not acknowledged"
    assert lcd.describe([(True, bytes([0x4E]), True)]) == "LCD1602 expander read 0x4e"


def test_an_address_outside_the_backpack_range_is_refused() -> None:
    with pytest.raises(ValueError):
        lcd.Lcd1602(FakeClock(), address=0x10)
