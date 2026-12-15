"""The four QNX GPIO output samples, replayed through the board: what a person would see at each step."""

from __future__ import annotations

import json

import pytest

from patchbay import gpio_outputs
from patchbay.clock import FakeClock
from patchbay.gpio_board import DIR_OUT, PROFILES, GpioBoard

HIGH, LOW = 1, 0  # rpi_gpio_output(GPIO_HIGH / GPIO_LOW) reaches the board as level 1 / 0 (rpi_gpio.c)

SAMPLES = ("led-blink", "led-rgb-4-wire", "7-segment-display", "4-digit-7-segment-display")

# led-blink/c/src/led-blink.c: GPIO_PIN is GPIO16
LED_PIN = 16

# led-rgb-4-wire/c/src/led-rgb.c: red_pin, green_pin, blue_pin, and the colours in the order main() shows them
RGB_PINS = (17, 27, 22)
SAMPLE_COLOURS: tuple[tuple[tuple[bool, bool, bool], str], ...] = (
    ((False, False, False), "off"),  # turnOff()
    ((True, False, False), "red"),
    ((False, True, False), "green"),
    ((False, False, True), "blue"),
    ((True, True, False), "yellow"),
    ((True, True, True), "white"),
)

# 7-segment-display/c/src/7-segment-display.c: SEG_A..SEG_DP, and the digits table (a to g, then dp)
SEVEN_PINS = (19, 26, 25, 20, 21, 13, 6, 12)
SEVEN_TABLE = (
    (1, 1, 1, 1, 1, 1, 0, 0),
    (0, 1, 1, 0, 0, 0, 0, 0),
    (1, 1, 0, 1, 1, 0, 1, 0),
    (1, 1, 1, 1, 0, 0, 1, 0),
    (0, 1, 1, 0, 0, 1, 1, 0),
    (1, 0, 1, 1, 0, 1, 1, 0),
    (1, 0, 1, 1, 1, 1, 1, 0),
    (1, 1, 1, 0, 0, 0, 0, 0),
    (1, 1, 1, 1, 1, 1, 1, 0),
    (1, 1, 1, 1, 0, 1, 1, 1),
)

# 4-digit-7-segment-display/c/src/4-digit-7-segment-display.c: SEG_A..SEG_DP, DIGIT_1..DIGIT_4, the digits table
FOUR_SEGMENT_PINS = (23, 6, 20, 5, 24, 19, 12, 21)
FOUR_DIGIT_PINS = (18, 13, 26, 25)
FOUR_TABLE = (
    (1, 1, 1, 1, 1, 1, 0, 0),
    (0, 1, 1, 0, 0, 0, 0, 0),
    (1, 1, 0, 1, 1, 0, 1, 0),
    (1, 1, 1, 1, 0, 0, 1, 0),
    (0, 1, 1, 0, 0, 1, 1, 0),
    (1, 0, 1, 1, 0, 1, 1, 0),
    (1, 0, 1, 1, 1, 1, 1, 0),
    (1, 1, 1, 0, 0, 0, 0, 0),
    (1, 1, 1, 1, 1, 1, 1, 0),
    (1, 1, 1, 1, 0, 1, 1, 0),
)


def wired(profile: str) -> tuple[FakeClock, GpioBoard]:
    clock = FakeClock(100.0)
    board = GpioBoard(clock)
    board.wire(profile)
    return clock, board


def set_pins(board: GpioBoard, pins: tuple[int, ...]) -> None:
    """rpi_gpio_setup(pin, GPIO_OUT) for each pin, in the sample's order."""
    for pin in pins:
        board.set_direction(pin, DIR_OUT)


def write_levels(board: GpioBoard, pins: tuple[int, ...], levels: tuple[int, ...] | tuple[bool, ...]) -> None:
    """rpi_gpio_output for each pin, in the sample's order: a truthy level is GPIO_HIGH."""
    for pin, lit in zip(pins, levels, strict=True):
        board.set_output(pin, HIGH if lit else LOW)


def shown(board: GpioBoard) -> str:
    return str(board.parts[0].state()["shown"])


def display_digit(board: GpioBoard, clock: FakeClock, digit: int, position: int) -> None:
    """display_digit() in the sample: clear_digits, the segments, enable one digit, usleep(1000)."""
    for pin in FOUR_DIGIT_PINS:
        board.set_output(pin, HIGH)  # clear_digits(): a high common disables its digit
    write_levels(board, FOUR_SEGMENT_PINS, FOUR_TABLE[digit])
    board.set_output(FOUR_DIGIT_PINS[position], LOW)  # the digit is enabled
    clock.advance(0.001)


def display_number(board: GpioBoard, clock: FakeClock, number: int) -> None:
    """display_number() in the sample: one display_digit() per character of "%04d"."""
    for position, char in enumerate(f"{number:04d}"):
        display_digit(board, clock, int(char), position)


def test_led_blink_is_dark_for_half_a_second_then_lit_for_half_a_second() -> None:
    clock, board = wired("led-blink")
    set_pins(board, (LED_PIN,))  # init_led(): rpi_gpio_setup(GPIO16, GPIO_OUT)
    for _ in range(2):  # the sample's while (1), twice
        board.set_output(LED_PIN, LOW)  # led_off()
        assert board.parts[0].state()["lit"] is False
        clock.advance(0.5)  # usleep(500000)
        board.set_output(LED_PIN, HIGH)  # led_on()
        assert board.parts[0].state()["lit"] is True
        clock.advance(0.5)
    state = board.parts[0].state()
    assert state["transitions"] == 3  # off to on twice, and on to off once between them
    assert state["changed_at"] == 101.5


def test_an_active_low_led_lights_when_its_pin_is_low() -> None:
    board = GpioBoard(FakeClock(0.0))
    led = gpio_outputs.Led("led", 5, active_high=False)
    board.parts.append(led)
    board.set_direction(5, DIR_OUT)  # the pin starts low, so the LED lights
    assert led.state()["lit"] is True
    board.set_output(5, HIGH)
    assert led.state()["lit"] is False
    assert led.state()["transitions"] == 2


def test_rgb_led_shows_the_sample_colours_one_second_each_and_loops() -> None:
    clock, board = wired("led-rgb-4-wire")
    set_pins(board, RGB_PINS)  # init: rpi_gpio_setup on red, green and blue
    assert board.parts[0].state()["colour"] == "off"
    for _ in range(2):  # the sample's while (1), twice
        for on, colour in SAMPLE_COLOURS:
            write_levels(board, RGB_PINS, on)
            state = board.parts[0].state()
            assert state["colour"] == colour
            assert state["rgb"] == [255 if lit else 0 for lit in on]
            clock.advance(1.0)  # usleep(1000000)


def test_seven_segment_reads_0_to_9_one_second_each_and_a_nine_shows_its_point() -> None:
    clock, board = wired("7-segment-display")
    set_pins(board, SEVEN_PINS)
    for _ in range(2):  # the sample's while (1), twice
        for digit, row in enumerate(SEVEN_TABLE):
            write_levels(board, SEVEN_PINS, row)  # display_number(digit)
            assert shown(board) == ("9." if digit == 9 else str(digit))
            clock.advance(1.0)  # usleep(1000000)


def test_seven_segment_shows_a_question_mark_for_a_shape_no_digit_uses_and_a_blank_for_none() -> None:
    _, board = wired("7-segment-display")
    set_pins(board, SEVEN_PINS)
    write_levels(board, SEVEN_PINS, (1, 0, 0, 1, 1, 1, 1, 0))  # a, d, e, f, g: an E, which the table has no digit for
    assert shown(board) == "?"
    write_levels(board, SEVEN_PINS, (0, 0, 0, 0, 0, 0, 0, 0))
    assert shown(board) == " "


def test_four_digit_display_starts_blank_and_reads_the_number_after_one_pass() -> None:
    clock, board = wired("4-digit-7-segment-display")
    set_pins(board, FOUR_SEGMENT_PINS + FOUR_DIGIT_PINS)  # init: all twelve pins to output
    assert shown(board) == "    "
    display_number(board, clock, 1234)
    assert shown(board) == "1234"
    assert board.parts[0].state()["points"] == [False, False, False, False]
    display_number(board, clock, 42)
    assert shown(board) == "0042"  # "%04d" keeps the leading zeros, and a person reads them


def test_a_digit_keeps_what_it_last_showed_while_the_others_are_multiplexed() -> None:
    clock, board = wired("4-digit-7-segment-display")
    set_pins(board, FOUR_SEGMENT_PINS + FOUR_DIGIT_PINS)
    display_number(board, clock, 1234)
    display_digit(board, clock, 5, 0)
    assert shown(board) == "5234"
    display_digit(board, clock, 6, 1)
    assert shown(board) == "5634"
    assert board.parts[0].state()["enabled"] == [1]


def test_each_number_is_multiplexed_ten_times_and_then_the_next_one_shows() -> None:
    clock, board = wired("4-digit-7-segment-display")
    set_pins(board, FOUR_SEGMENT_PINS + FOUR_DIGIT_PINS)
    for number in (0, 9, 1000, 9999):
        for _ in range(10):  # main() shows each number ten times over
            display_number(board, clock, number)
        assert shown(board) == f"{number:04d}"


def test_an_unknown_profile_name_is_refused() -> None:
    board = GpioBoard(FakeClock())
    with pytest.raises(ValueError, match="no wiring named 'no-such-sample'"):
        board.wire("no-such-sample")


def test_each_sample_has_its_profile() -> None:
    assert set(SAMPLES) <= set(PROFILES)


@pytest.mark.parametrize("profile", SAMPLES)
def test_state_is_json_serialisable_after_the_guest_drives_every_pin(profile: str) -> None:
    clock, board = wired(profile)
    for part in board.parts:
        set_pins(board, part.pins())
        for pin in part.pins():
            board.set_output(pin, HIGH)
    clock.advance(1.0)
    assert json.loads(json.dumps(board.state()))["profile"] == profile
