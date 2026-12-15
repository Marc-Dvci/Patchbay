"""The MAX7219 model against its frame rules, and against the QNX samples' own SPI sequences."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from patchbay.chips.max7219 import Max7219, describe
from patchbay.chips.mcp3008 import Mcp3008
from patchbay.clock import FakeClock
from patchbay.spi_bus import SpiBus, SpiTransfer

BLANK = [0] * 8
X_ROWS = [0x81, 0x42, 0x24, 0x18, 0x18, 0x24, 0x42, 0x81]
JOY_CENTER = 512
DEADZONE = 100
LED_INIT = [(0x0C, 0x00), (0x0F, 0x00), (0x0B, 0x07), (0x09, 0x00), (0x0A, 0x01), (0x0C, 0x01)]  # max7219_init(0x01)
JOY_INIT = [(0x0C, 0x00), (0x0F, 0x00), (0x0B, 0x07), (0x09, 0x00), (0x0A, 0x08), (0x0C, 0x01)]  # max7219_init(0x08)


def on() -> Max7219:
    chip = Max7219(FakeClock())
    chip.exchange(bytes([0x0C, 0x01]))  # shutdown register: normal operation
    return chip


def write(bus: SpiBus, cs: int, reg: int, val: int) -> bytes:
    """One rpi_spi_write_read_data() of two bytes: one chip-select assertion carrying one 16-bit frame."""
    rx = bus.transfer(SpiTransfer(cs, bytes([reg, val]), 2))
    assert len(rx) == 2
    return rx


def volts(code: int) -> float:
    return (code + 0.5) * 3.3 / 1024  # mid-step, so the 10-bit code comes back exact


def read_channel(bus: SpiBus, ch: int) -> int:
    """mcp3008_read_channel(): the sample's 3-byte frame on chip select 0."""
    rx = bus.transfer(SpiTransfer(0, bytes([0x01, (0x08 | ch) << 4, 0x00]), 3))
    return ((rx[1] & 0x03) << 8) | rx[2]


def joystick_rig(x: int = JOY_CENTER, y: int = JOY_CENTER) -> tuple[SpiBus, Max7219, list[float]]:
    """The joystick game's wiring: MCP3008 on chip select 0, the matrix's MAX7219 on chip select 1."""
    levels = [volts(x), volts(y)] + [0.0] * 6
    clock = FakeClock()
    bus = SpiBus(cs_count=2)
    bus.attach(0, Mcp3008(clock, vref=3.3, inputs=lambda t: levels))
    chip = Max7219(clock)
    bus.attach(1, chip)
    return bus, chip, levels


def joystick_init(bus: SpiBus) -> None:
    for reg, val in JOY_INIT:
        write(bus, 1, reg, val)
    for i in range(8):  # max7219_clear()
        write(bus, 1, 0x01 + i, 0x00)


class MatrixSample:
    """The matrix half of joystick-matrix-game: matrixState, and the calls that push a row to the MAX7219."""

    def __init__(self, bus: SpiBus) -> None:
        self.bus = bus
        self.state = [0] * 8

    def light(self, x: int, y: int) -> None:
        self.state[y] |= 1 << (7 - x)
        write(self.bus, 1, 0x01 + y, self.state[y])

    def clear_pixel(self, x: int, y: int) -> None:
        self.state[y] &= ~(1 << (7 - x))
        write(self.bus, 1, 0x01 + y, self.state[y])

    def clear(self) -> None:
        """max7219_clear() sends zeros; it does not reset matrixState, which the next light() sends again."""
        for i in range(8):
            write(self.bus, 1, 0x01 + i, 0x00)


def axis_step(reading: int) -> int:
    if reading < JOY_CENTER - DEADZONE:
        return -1
    if reading > JOY_CENTER + DEADZONE:
        return 1
    return 0


class JoystickGame:
    """joystick-matrix-game's loop body, without the 1 s food spawn and the 100 ms pause: the same SPI transfers in
    the same order."""

    def __init__(self, bus: SpiBus) -> None:
        self.bus = bus
        self.matrix = MatrixSample(bus)
        self.x = 0
        self.y = 0
        self.food = [[0] * 8 for _ in range(8)]  # food[y][x]

    def step(self) -> None:
        jx = read_channel(self.bus, 0)
        jy = read_channel(self.bus, 1)
        self.matrix.clear_pixel(self.x, self.y)
        self.x = min(7, max(0, self.x + axis_step(jx)))
        self.y = min(7, max(0, self.y + axis_step(jy)))
        if self.food[self.y][self.x]:
            self.food[self.y][self.x] = 0
        for i in range(8):
            for j in range(8):
                if self.matrix.state[j] & (1 << (7 - i)):
                    continue
                if self.food[j][i]:
                    self.matrix.light(i, j)
        self.matrix.light(self.x, self.y)


def test_led_sample_lights_one_row_at_a_time_and_ends_blank() -> None:
    chip = Max7219(FakeClock())
    bus = SpiBus(cs_count=2)
    bus.attach(0, chip)
    assert chip.rows() == BLANK and chip.state()["shutdown"] is True  # power-up
    for reg, val in LED_INIT:
        write(bus, 0, reg, val)
    for i in range(8):  # max7219_clear()
        write(bus, 0, 0x01 + i, 0x00)
    assert chip.rows() == BLANK
    assert chip.state()["intensity"] == 1 and chip.state()["shutdown"] is False
    drawn = []
    for i in range(8):  # main(): light row i, usleep(100 ms), clear it
        write(bus, 0, 0x01 + i, 0xFF)
        drawn.append(chip.rows())
        write(bus, 0, 0x01 + i, 0x00)
    assert drawn == [[0xFF if r == i else 0 for r in range(8)] for i in range(8)]
    assert chip.rows() == BLANK
    assert bus.log and all(entry == (0, 2, 2) for entry in bus.log)  # one 2-byte assertion per write


def test_joystick_init_then_a_centred_step_draws_one_pixel_on_chip_select_1() -> None:
    bus, chip, _ = joystick_rig()
    joystick_init(bus)
    assert chip.state()["intensity"] == 8 and chip.rows() == BLANK
    game = JoystickGame(bus)
    start = len(bus.log)
    game.step()
    assert bus.log[start : start + 2] == [(0, 3, 3), (0, 3, 3)]  # two joystick reads of 3 bytes
    assert all(entry == (1, 2, 2) for entry in bus.log[start + 2 :])
    assert chip.rows() == [0x80] + BLANK[1:]


def test_stick_right_moves_the_player_one_column_per_step() -> None:
    bus, chip, _ = joystick_rig(x=712, y=JOY_CENTER)
    joystick_init(bus)
    game = JoystickGame(bus)
    game.step()
    assert (game.x, game.y) == (1, 0)
    assert chip.rows() == [0x40] + BLANK[1:]


def test_a_centred_stick_never_moves_the_player() -> None:
    bus, chip, _ = joystick_rig()
    joystick_init(bus)
    game = JoystickGame(bus)
    for _ in range(50):
        game.step()
    assert (game.x, game.y) == (0, 0)
    assert chip.rows() == [0x80] + BLANK[1:]


def test_food_is_drawn_and_eaten_when_the_player_steps_on_it() -> None:
    bus, chip, levels = joystick_rig()
    joystick_init(bus)
    game = JoystickGame(bus)
    game.food[0][1] = 1  # food at x=1, y=0
    game.step()
    assert chip.rows() == [0xC0] + BLANK[1:]
    levels[0] = volts(712)
    game.step()
    assert game.food[0][1] == 0
    assert chip.rows() == [0x40] + BLANK[1:]


def test_win_animation_draws_the_x_three_times_then_blanks() -> None:
    bus, chip, _ = joystick_rig()
    joystick_init(bus)
    matrix = MatrixSample(bus)
    frames: list[list[int]] = []
    matrix.clear()
    for _ in range(3):  # showWinMatrix()
        for i in range(8):
            matrix.light(i, i)
            matrix.light(7 - i, i)
        frames.append(chip.rows())
        matrix.clear()
        frames.append(chip.rows())
    assert frames[0::2] == [X_ROWS] * 3
    assert frames[1::2] == [BLANK] * 3
    assert chip.rows() == BLANK


def test_the_win_frame_redraws_pixels_the_sample_still_holds() -> None:
    bus, chip, _ = joystick_rig()
    joystick_init(bus)
    matrix = MatrixSample(bus)
    matrix.light(3, 6)  # stays in matrixState, so the X frame includes it
    matrix.clear()
    for i in range(8):
        matrix.light(i, i)
        matrix.light(7 - i, i)
    expected = list(X_ROWS)
    expected[6] |= 0x10
    assert chip.rows() == expected


def test_the_two_chip_selects_answer_independently_on_one_bus() -> None:
    bus, chip, _ = joystick_rig(x=712, y=300)
    joystick_init(bus)
    assert read_channel(bus, 0) == 712
    assert read_channel(bus, 1) == 300
    write(bus, 1, 0x08, 0xA5)
    assert read_channel(bus, 0) == 712
    assert chip.rows()[7] == 0xA5
    assert {cs for cs, _, _ in bus.log} == {0, 1}


def test_power_up_is_shutdown_and_blank_and_writes_wait_for_normal_operation() -> None:
    chip = Max7219(FakeClock())
    assert chip.state()["shutdown"] is True
    assert chip.state()["display_test"] is False
    chip.exchange(bytes([0x01, 0xFF]))
    assert chip.rows() == BLANK
    chip.exchange(bytes([0x0C, 0x01]))
    assert chip.rows() == [0xFF] + BLANK[1:]


def test_only_the_last_frame_of_an_assertion_loads_and_the_earlier_one_comes_back_on_dout() -> None:
    chip = Max7219(FakeClock())
    reply = chip.exchange(b"\x0c\x01\x01\x11")
    assert reply == b"\x00\x00\x0c\x01"  # DOUT is DIN 16 clocks late
    assert chip.state()["shutdown"] is True  # the shutdown frame shifted out and never loaded
    chip.exchange(b"\x0c\x01")
    assert chip.rows() == [0x11] + BLANK[1:]


def test_dout_carries_the_last_frame_into_the_next_assertion() -> None:
    chip = Max7219(FakeClock())
    chip.exchange(b"\x0c\x01")
    assert chip.exchange(b"\x00\x00") == b"\x0c\x01"


def test_an_assertion_shorter_than_one_frame_loads_nothing() -> None:
    chip = Max7219(FakeClock())
    assert chip.exchange(b"") == b""
    assert chip.exchange(b"\x0c") == b"\x00"
    assert chip.state()["shutdown"] is True


def test_three_bytes_load_their_last_16_bits() -> None:
    chip = Max7219(FakeClock())
    assert chip.exchange(b"\xff\x0c\x01") == b"\x00\x00\xff"
    assert chip.state()["shutdown"] is False


def test_shutdown_blanks_the_display_but_keeps_the_digits() -> None:
    chip = on()
    chip.exchange(bytes([0x01, 0xFF]))
    chip.exchange(bytes([0x0C, 0x00]))
    assert chip.rows() == BLANK
    chip.exchange(bytes([0x0C, 0x01]))
    assert chip.rows() == [0xFF] + BLANK[1:]


def test_display_test_lights_every_row_without_touching_the_digits() -> None:
    chip = on()
    chip.exchange(bytes([0x01, 0x3C]))
    chip.exchange(bytes([0x0F, 0x01]))
    assert chip.rows() == [0xFF] * 8
    chip.exchange(bytes([0x0C, 0x00]))
    assert chip.rows() == BLANK  # shutdown blanks the test pattern too
    chip.exchange(bytes([0x0C, 0x01]))
    chip.exchange(bytes([0x0F, 0x00]))
    assert chip.rows() == [0x3C] + BLANK[1:]


def test_scan_limit_uses_three_bits_and_hides_the_rows_above_it() -> None:
    chip = on()
    for i in range(8):
        chip.exchange(bytes([0x01 + i, 0xFF]))
    chip.exchange(bytes([0x0B, 0x02]))
    assert chip.rows() == [0xFF] * 3 + BLANK[3:]
    chip.exchange(bytes([0x0B, 0xF8]))  # D7-D3 don't care, so the limit is 0
    assert chip.rows() == [0xFF] + BLANK[1:]
    chip.exchange(bytes([0x0B, 0xFF]))  # limit 7
    assert chip.rows() == [0xFF] * 8
    chip.exchange(bytes([0x0B, 0x02]))
    chip.exchange(bytes([0x0F, 0x01]))  # the test pattern lights the scanned digits only
    assert chip.rows() == [0xFF] * 3 + BLANK[3:]


def test_intensity_keeps_the_low_nibble() -> None:
    chip = on()
    chip.exchange(bytes([0x0A, 0x1A]))
    assert chip.state()["intensity"] == 10


@pytest.mark.parametrize(
    ("value", "row"),
    [(0x0, 0x7E), (0x1, 0x30), (0x8, 0x7F), (0xA, 0x01), (0xB, 0x4F), (0xF, 0x00)],
)
def test_code_b_characters_when_decode_is_set(value: int, row: int) -> None:
    chip = on()
    chip.exchange(bytes([0x09, 0x01]))
    chip.exchange(bytes([0x01, value]))
    assert chip.rows()[0] == row


def test_decode_is_per_digit_and_code_b_keeps_the_decimal_point() -> None:
    chip = on()
    chip.exchange(bytes([0x09, 0x01]))  # digit 0 only
    chip.exchange(bytes([0x01, 0x80 | 0x02]))
    chip.exchange(bytes([0x02, 0x02]))
    assert chip.rows()[0] == 0x80 | 0x6D
    assert chip.rows()[1] == 0x02


def test_no_op_and_unused_addresses_change_nothing() -> None:
    chip = on()
    chip.exchange(bytes([0x01, 0x3C]))
    before = chip.state()
    for frame in ([0x00, 0xAB], [0x0D, 0xFF], [0x0E, 0x00]):
        chip.exchange(bytes(frame))
    assert chip.state() == before


def test_bits_above_the_address_are_dont_care() -> None:
    chip = on()
    chip.exchange(bytes([0xF1, 0x0F]))
    assert chip.rows()[0] == 0x0F


@pytest.mark.parametrize(
    ("tx", "text"),
    [
        (b"\x04\x3c", "MAX7219 DIGIT3 = 0b00111100"),
        (b"\x0c\x01", "MAX7219 SHUTDOWN = 1 (normal operation)"),
        (b"\x0c\x00", "MAX7219 SHUTDOWN = 0 (shutdown)"),
        (b"\x0a\x08", "MAX7219 INTENSITY = 8"),
        (b"\x0b\x07", "MAX7219 SCAN_LIMIT = 7"),
        (b"\x0f\x01", "MAX7219 DISPLAY_TEST = 1 (all LEDs on)"),
        (b"\x09\x01", "MAX7219 DECODE = 0b00000001"),
        (b"\x00\x00", "MAX7219 NO-OP"),
        (b"\x0d\x55", "MAX7219 ADDR 0xD = 0b01010101 (no register)"),
        (b"\xff\x0c\x01", "MAX7219 SHUTDOWN = 1 (normal operation) (last 16 bits of 3 bytes)"),
    ],
)
def test_describe_names_the_register_write(tx: bytes, text: str) -> None:
    assert describe(1, tx, bytes(len(tx)), True) == text


def test_describe_reports_short_and_failed_assertions() -> None:
    assert describe(1, b"\x0c", b"\x00", True) == "MAX7219 CS1 short transfer, nothing loaded (1 of 2 bytes)"
    assert describe(1, b"", b"", True) == "MAX7219 CS1 short transfer, nothing loaded (0 of 2 bytes)"
    assert describe(1, b"\x0c\x01", b"\x00\x00", False) == "MAX7219 CS1 transfer failed (2 bytes out, 2 back)"


@given(tx=st.binary(max_size=40), ok=st.booleans())
def test_any_bytes_are_answered_in_full_and_described(tx: bytes, ok: bool) -> None:
    chip = on()
    reply = chip.exchange(tx)
    assert len(reply) == len(tx)
    assert describe(1, tx, reply, ok).startswith("MAX7219")
    assert len(chip.rows()) == 8
