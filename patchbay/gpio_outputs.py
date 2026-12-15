"""GPIO parts that the guest drives, and the profiles for the four output samples of QNX's GPIO sample set.

The samples are qnx/Raspberry-Pi-Hardware-Component-Samples at commit 4d3db29: led-blink, led-rgb-4-wire,
7-segment-display and 4-digit-7-segment-display. Each profile below follows one of them.

Source: the samples' C sources (the #define pins, the digit tables, the order of their rpi_gpio calls), their README
pin tables and circuit pictures, and rpi_gpio.h and rpi_gpio.c from common/rpi_gpio. What follows from them:
  * rpi_gpio_output sends GPIO_HIGH as level 1 and GPIO_LOW as level 0 (rpi_gpio.c, RPI_GPIO_WRITE);
  * an LED or a segment lights when the sample drives its pin high (led_on, the colour functions, display_number);
  * the RGB and 7-segment samples wire their common to ground (README: black wire to ground; common pins 3 and 8 to
    ground), so their common is a cathode;
  * the 4-digit sample enables a digit by driving its common low and clears it by driving the common high
    (display_digit, clear_digits). Its circuit has a 330 ohm resistor on each line between the header and the display
    and no driver stage. A high segment with a low common is common cathode, so the model takes common_anode=False.
    The README and the C comments call this display common anode; the levels the code drives do not fit that, so the
    model follows the levels.
Modelling choices: an output the guest has not driven is inactive. A pin the guest turns back to an input is not
reported to its part (the Part protocol has no call for it), so the part keeps the last level it saw. transitions
counts each change of active state on a part's pins, and changed_at is the time of the last one. The 4-digit display
remembers, for each digit, the segment pattern last seen while that digit was enabled, so a multiplexed display reads
as steady text.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from .clock import Clock
from .gpio_board import Part, profile

SEGMENT_NAMES = "abcdefg"

# The lit segments of each digit, as the samples' digits tables give them (columns a to g). The decimal point is a
# pin of its own, so it is not in these strings.
DIGIT_LETTERS: dict[str, str] = {
    "0": "abcdef",
    "1": "bc",
    "2": "abdeg",
    "3": "abcdg",
    "4": "bcfg",
    "5": "acdfg",
    "6": "acdefg",
    "7": "abc",
    "8": "abcdefg",
    "9": "abcdfg",
}

# (red, green, blue) lit, as led-rgb.c's colour functions light them.
COLOURS: dict[tuple[bool, bool, bool], str] = {
    (False, False, False): "off",
    (True, False, False): "red",
    (False, True, False): "green",
    (False, False, True): "blue",
    (True, True, False): "yellow",
    (True, False, True): "magenta",
    (False, True, True): "cyan",
    (True, True, True): "white",
}


def _on_level(common_anode: bool) -> int:
    """The level that lights a segment or an LED: low through a common anode, high into a common cathode."""
    return 0 if common_anode else 1


def _enable_level(common_anode: bool) -> int:
    """The level that enables a digit's common: the opposite of the level that lights its segments."""
    return 1 if common_anode else 0


def _letters(bits: Sequence[bool]) -> str:
    """The names of the lit segments, given a, b, c, d, e, f, g in order."""
    return "".join(name for name, lit in zip(SEGMENT_NAMES, bits, strict=True) if lit)


def _glyph(letters: str) -> str:
    """The character the lit segments form: a digit, a blank, or '?' for a shape that no digit uses."""
    if not letters:
        return " "
    for digit, lit in DIGIT_LETTERS.items():
        if letters == lit:
            return digit
    return "?"


class _Output:
    """The guest's outputs on one part's pins. Each pin has the level that makes it active: a lit segment, a lit LED
    channel or an enabled digit. A pin the guest has not driven is inactive. A part never drives an input."""

    def __init__(self, name: str, active_level: dict[int, int]) -> None:
        self.name = name
        self._active_level = active_level
        self._active = dict.fromkeys(active_level, False)
        self.transitions = 0
        self.changed_at: float | None = None

    def pins(self) -> tuple[int, ...]:
        return tuple(self._active_level)

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> None:
        """Outputs only: the part leaves every input alone."""
        return None

    def next_change(self, now: float) -> None:
        """What the part shows changes only when the guest drives a pin, never by itself."""
        return None

    def on_output(self, pin: int, level: int, now: float) -> None:
        active = level == self._active_level[pin]
        if active != self._active[pin]:
            self._active[pin] = active
            self.transitions += 1
            self.changed_at = now
        self._refresh(now)

    def _refresh(self, now: float) -> None:
        """Called after each output the guest makes, so a part can update what it shows."""

    def _lit(self, pins: tuple[int, ...]) -> tuple[bool, ...]:
        return tuple(self._active[pin] for pin in pins)

    def state(self) -> dict[str, object]:
        return {"transitions": self.transitions, "changed_at": self.changed_at}


class Led(_Output):
    """One LED on one pin. Follows led-blink/c/src/led-blink.c: led_on drives the pin GPIO_HIGH and led_off GPIO_LOW.
    The README wires the LED with its cathode to ground, so it lights on a high level (active_high=True)."""

    def __init__(self, name: str, pin: int, active_high: bool = True) -> None:
        super().__init__(name, {pin: 1 if active_high else 0})
        self.pin = pin

    @property
    def lit(self) -> bool:
        return self._active[self.pin]

    def state(self) -> dict[str, object]:
        return {**super().state(), "lit": self.lit}


class RgbLed(_Output):
    """A 4-wire RGB LED with red, green and blue pins and a common to ground. Follows
    led-rgb-4-wire/c/src/led-rgb.c: red_pin 17, green_pin 27 and blue_pin 22 are driven high to light their colour,
    and each colour function sets the channels in the order red, green, blue. The README wires the black wire to
    ground, so the common is a cathode (common_anode=False)."""

    def __init__(self, name: str, pins: tuple[int, int, int], common_anode: bool = False) -> None:
        super().__init__(name, dict.fromkeys(pins, _on_level(common_anode)))
        self._channels = pins

    def _channels_lit(self) -> tuple[bool, bool, bool]:
        red, green, blue = self._channels
        return self._active[red], self._active[green], self._active[blue]

    def state(self) -> dict[str, object]:
        lit = self._channels_lit()
        return {**super().state(), "colour": COLOURS[lit], "rgb": [255 if on else 0 for on in lit]}


class SevenSegment(_Output):
    """One 7-segment digit with its decimal point, on pins for segments a to g and then dp. Follows
    7-segment-display/c/src/7-segment-display.c: display_number drives a segment high to light it, and the README
    wires the common pins to ground, so the common is a cathode (common_anode=False). The sample's table lights the
    decimal point for 9 as well, so a 9 reads "9."."""

    def __init__(self, name: str, segments: tuple[int, ...], common_anode: bool = False) -> None:
        if len(segments) != 8:
            raise ValueError(f"{name}: a 7-segment digit takes 8 pins (a to g, then dp), not {len(segments)}")
        super().__init__(name, dict.fromkeys(segments, _on_level(common_anode)))
        self._segments = segments

    def shown(self) -> str:
        bits = self._lit(self._segments)
        glyph = _glyph(_letters(bits[:7]))
        return glyph.strip() + "." if bits[7] else glyph

    def state(self) -> dict[str, object]:
        bits = self._lit(self._segments)
        return {**super().state(), "shown": self.shown(), "lit": _letters(bits[:7]), "point": bits[7]}


class FourDigitDisplay(_Output):
    """A four-digit display, multiplexed. Follows 4-digit-7-segment-display/c/src/4-digit-7-segment-display.c: the
    segments are a to g and then dp, and the digit commons are DIGIT_1 to DIGIT_4 from left to right. display_digit
    drives all four commons high, sets the segments, drives one common low to enable it, and waits 1 ms. The levels
    make this a common cathode (common_anode=False), although the README and the C comments say common anode; see
    the module docstring. For each digit the display keeps the segment pattern last seen while that digit was enabled."""

    def __init__(
        self, name: str, segments: tuple[int, ...], digits: tuple[int, int, int, int], common_anode: bool = False
    ) -> None:
        if len(segments) != 8 or len({*segments, *digits}) != 12:
            raise ValueError(f"{name}: a 4-digit display takes 8 segment pins and 4 digit pins, all different")
        active = dict.fromkeys(segments, _on_level(common_anode))
        active.update(dict.fromkeys(digits, _enable_level(common_anode)))
        super().__init__(name, active)
        self._segments = segments
        self._digits = digits
        self._seen: list[tuple[bool, ...] | None] = [None, None, None, None]

    def _refresh(self, now: float) -> None:
        bits = self._lit(self._segments)
        for position, pin in enumerate(self._digits):
            if self._active[pin]:
                self._seen[position] = bits

    def shown(self) -> str:
        return "".join(" " if bits is None else _glyph(_letters(bits[:7])) for bits in self._seen)

    def points(self) -> list[bool]:
        return [False if bits is None else bits[7] for bits in self._seen]

    def state(self) -> dict[str, object]:
        enabled = [position for position, pin in enumerate(self._digits) if self._active[pin]]
        return {**super().state(), "shown": self.shown(), "points": self.points(), "enabled": enabled}


@profile("led-blink")
def _led_blink(_clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """led-blink: one LED on GPIO16 (header pin 36)."""
    return [(Led("led", 16), {})]


@profile("led-rgb-4-wire")
def _led_rgb_4_wire(_clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """led-rgb-4-wire: a common-cathode RGB LED, red on GPIO17, green on GPIO27, blue on GPIO22."""
    return [(RgbLed("rgb-led", (17, 27, 22), common_anode=False), {})]


@profile("7-segment-display")
def _seven_segment_display(_clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """7-segment-display: a common-cathode digit, segments a to g and dp on GPIO19, 26, 25, 20, 21, 13, 6 and 12."""
    return [(SevenSegment("seven-segment", (19, 26, 25, 20, 21, 13, 6, 12), common_anode=False), {})]


@profile("4-digit-7-segment-display")
def _four_digit_7_segment_display(_clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """4-digit-7-segment-display: segments a to g and dp on GPIO23, 6, 20, 5, 24, 19, 12 and 21; digit commons
    DIGIT_1 to DIGIT_4 on GPIO18, 13, 26 and 25."""
    part = FourDigitDisplay("four-digit", (23, 6, 20, 5, 24, 19, 12, 21), (18, 13, 26, 25), common_anode=False)
    return [(part, {})]
