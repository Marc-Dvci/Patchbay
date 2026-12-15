"""GPIO parts that drive the guest's inputs, and the profiles for five input samples of QNX's GPIO sample set.

The samples are qnx/Raspberry-Pi-Hardware-Component-Samples at commit 4d3db29: led-button, eletromagnet-relay,
pir-sensor, keypad-numeric and rotary-encoder. Each profile below follows one of them, and each part names the sample
file it follows in its docstring.

Source: the samples' C sources (the #define pins, the rpi_gpio_setup_pull calls, the edges each one registers and its
handler), their README pin tables, and rpi_gpio.h and rpi_gpio.c from common/rpi_gpio. What follows from them:
  * rpi_gpio_add_event_detect sends the sample one pulse per edge of the kind it asked for (rpi_gpio.c,
    RPI_EVENT_EDGE_*); the sample's loop takes the pulses in order and reads the pins when it handles each one;
  * GPIO_HIGH is level 1 and GPIO_LOW is level 0; a pull resistor sets the level an undriven input reads (PUD_UP: 1,
    PUD_DOWN: 0).
Modelling choices: each part's schedule starts when its profile is wired and repeats. press(), motion(), press_key()
and turn() act on demand from the time they are given. A switch stays closed for a few hundred milliseconds. A pin the
guest turns back to an input is not reported to its part (the Part protocol has no call for it), so a keypad keeps the
last level of each row it saw. The rotary knob's four detent phases are 25 ms apart, so each line changes at least 20 ms
after its last change, and the sample is assumed to handle each edge before the next phase.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence

from .clock import Clock
from .gpio_board import Part, profile

PHASE = 0.025  # seconds between the four phases of a rotary detent
DETENT_GAP = 0.25  # the least time an on-demand turn leaves between its detent and any other (a detent takes 75 ms)
CYCLE = 8.0  # seconds before the rotary schedule repeats
ROTARY_DETENTS = (
    (1.0, 1),
    (1.4, 1),
    (1.8, 1),
    (3.0, -1),
    (3.4, -1),
    (3.8, -1),
)  # (offset in the cycle, +1 cw / -1 ccw)
ROTARY_SWITCH_AT = 5.0
ROTARY_SWITCH_HOLD = 0.3
KEYPAD_LAYOUT = ("123A", "456B", "789C", "*0#D")  # keypad-numeric/c/src/keypad-numeric.c: KEYS, row by row
KEYPAD_SEQUENCE = "123A456B789C*0#D"

_CLK, _DT, _SW = 0, 1, 2  # where each rotary line sits in the levels a rotary encoder reports


def _next_change(now: float, levels: Callable[[float], tuple[int, ...]], edges: Iterable[float]) -> float | None:
    """The first edge after now at which the levels differ from those at now, or None when no edge changes them."""
    before = levels(now)
    for when in sorted({edge for edge in edges if edge > now}):
        if levels(when) != before:
            return when
    return None


class _Train:
    """When a line is active: a periodic span of `width` seconds every `period` seconds from `t0 + offset` (no
    periodic spans when period is None), and any spans added on demand. A span is [start, end)."""

    def __init__(self, t0: float, period: float | None, offset: float, width: float) -> None:
        if period is not None and not 0.0 < width < period:
            raise ValueError("an active span must be shorter than its period")
        self._t0 = t0
        self._period = period
        self._offset = offset
        self._width = width
        self._added: list[tuple[float, float]] = []

    def add(self, start: float, width: float) -> None:
        if width <= 0.0:
            raise ValueError("an on-demand span needs a positive width")
        self._added.append((start, start + width))

    def _spans(self, around: float) -> list[tuple[float, float]]:
        spans = list(self._added)
        if self._period is not None:
            k = math.floor((around - self._t0 - self._offset) / self._period)
            for j in range(max(0, k - 1), k + 3):
                start = self._t0 + self._offset + j * self._period
                spans.append((start, start + self._width))
        return spans

    def active(self, when: float) -> bool:
        return any(start <= when < end for start, end in self._spans(when))

    def edges_after(self, now: float) -> list[float]:
        return [edge for span in self._spans(now) for edge in span if edge > now]


class _Observed:
    """An output the guest drives, watched through on_output: it is on while its pin holds the level that energises
    it. The part drives nothing itself. transitions counts each change of state, and changed_at is when the last one
    came."""

    def __init__(self, name: str, pin: int, active_high: bool = True) -> None:
        self.name = name
        self.pin = pin
        self._on_level = 1 if active_high else 0
        self.on = False
        self.transitions = 0
        self.changed_at: float | None = None

    def pins(self) -> tuple[int, ...]:
        return (self.pin,)

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        """Outputs only: the part leaves every input alone."""
        return None

    def on_output(self, pin: int, level: int, now: float) -> None:
        on = level == self._on_level
        if on != self.on:
            self.on = on
            self.transitions += 1
            self.changed_at = now

    def next_change(self, now: float) -> float | None:
        """What the part shows changes only when the guest drives its pin, never by itself."""
        return None

    def state(self) -> dict[str, object]:
        return {"on": self.on, "transitions": self.transitions, "changed_at": self.changed_at}


class IndicatorLed(_Observed):
    """An LED on one pin, lit while the sample drives the pin high. Follows led-button/c/src/led-button.c: led_on drives
    GPIO16 GPIO_HIGH and led_off GPIO_LOW, and the README wires the LED to GPIO 16 (active_high=True). The name is
    distinct from the Led of gpio_outputs, which is a different sample's part."""


class RelayCoil(_Observed):
    """The relay module's IN pin and the electromagnet it switches. Follows
    eletromagnet-relay/c/src/eletromagnet-relay.c: relay_set drives GPIO17 GPIO_HIGH to activate the relay and prints
    "Magnet activated" for it, so the coil is
    energised at a high level (active_high=True)."""


class Button:
    """A push button on one pin. Follows led-button/c/src/led-button.c (GPIO20 with a pull-up, pressed low:
    active_low=True, pull=1) and eletromagnet-relay/c/src/eletromagnet-relay.c (GPIO19 with a pull-down, pressed high:
    active_low=False, pull=0). The button closes for `hold` seconds every `every` seconds, the first time `first`
    seconds after wiring, and press() closes it on demand. While it is open the line reads the pull level."""

    def __init__(
        self,
        name: str,
        pin: int,
        clock: Clock,
        *,
        active_low: bool = True,
        pull: int | None = None,
        every: float = 3.0,
        first: float = 1.0,
        hold: float = 0.3,
    ) -> None:
        self.name = name
        self.pin = pin
        self.pull = (1 if active_low else 0) if pull is None else pull
        if self.pull not in (0, 1):
            raise ValueError(f"{name}: a pull resistor holds the line at 0 or 1")
        self._closed = 0 if active_low else 1
        self._clock = clock
        self._train = _Train(clock.now(), every, first, hold)

    def pins(self) -> tuple[int, ...]:
        return (self.pin,)

    def _level(self, when: float) -> int:
        return self._closed if self._train.active(when) else self.pull

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        if pin != self.pin or not self._train.active(now):
            return None
        return self._closed

    def on_output(self, pin: int, level: int, now: float) -> None:
        """The button has no outputs."""

    def next_change(self, now: float) -> float | None:
        return _next_change(now, lambda when: (self._level(when),), self._train.edges_after(now))

    def press(self, now: float, hold: float = 0.3) -> None:
        self._train.add(now, hold)

    def state(self) -> dict[str, object]:
        return {"pressed": self._train.active(self._clock.now())}


class Pir:
    """An HC-SR501-style PIR sensor on one pin. Follows pir-sensor/c/src/pir-sensor.c: GPIO21 is set as an input with no
    pull (rpi_gpio_setup only), so the sensor's own output is what the sample reads, high while it sees motion and low
    otherwise. The schedule has 4 s of motion every 12 s, the first starting 3 s after wiring; motion() starts one on
    demand."""

    def __init__(
        self, name: str, pin: int, clock: Clock, *, every: float = 12.0, first: float = 3.0, seconds: float = 4.0
    ):
        self.name = name
        self.pin = pin
        self._clock = clock
        self._train = _Train(clock.now(), every, first, seconds)

    def pins(self) -> tuple[int, ...]:
        return (self.pin,)

    def _level(self, when: float) -> int:
        return 1 if self._train.active(when) else 0

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        return self._level(now) if pin == self.pin else None

    def on_output(self, pin: int, level: int, now: float) -> None:
        """The sensor has no outputs."""

    def next_change(self, now: float) -> float | None:
        return _next_change(now, lambda when: (self._level(when),), self._train.edges_after(now))

    def motion(self, now: float, seconds: float = 4.0) -> None:
        self._train.add(now, seconds)

    def state(self) -> dict[str, object]:
        return {"motion": self._train.active(self._clock.now())}


class Keypad:
    """A 4x4 matrix keypad. Follows keypad-numeric/c/src/keypad-numeric.c: the rows on GPIO 18, 23, 24 and 25 are
    outputs that the sample scans low one at a time; the columns on GPIO 12, 16, 20 and 21 are inputs with pull-ups,
    idle at 1.
    A pressed key joins its row to its column, so the column reads 0 while that row is low. The schedule presses each
    key of `sequence` in turn, one press every `every` seconds held for `hold` seconds, the first `first` seconds after
    wiring, and the sequence then repeats. press_key() presses a key on demand."""

    def __init__(
        self,
        name: str,
        rows: Sequence[int],
        cols: Sequence[int],
        clock: Clock,
        *,
        keys: Sequence[str] = KEYPAD_LAYOUT,
        sequence: str = KEYPAD_SEQUENCE,
        every: float = 1.0,
        first: float = 0.5,
        hold: float = 0.3,
    ) -> None:
        if len(rows) != 4 or len(cols) != 4 or len({*rows, *cols}) != 8:
            raise ValueError(f"{name}: a 4x4 keypad takes four row pins and four column pins, all different")
        if len(keys) != 4 or any(len(row) != 4 for row in keys):
            raise ValueError(f"{name}: the layout is four rows of four keys")
        where = {key: (r, c) for r, row in enumerate(keys) for c, key in enumerate(row)}
        if len(where) != 16 or not set(sequence) <= set(where) or len(set(sequence)) != len(sequence):
            raise ValueError(f"{name}: the sequence presses keys of the layout, each once")
        self.name = name
        self.rows = tuple(rows)
        self.cols = tuple(cols)
        self._where = where
        self._clock = clock
        t0 = clock.now()
        self._trains = {key: _Train(t0, None, 0.0, hold) for key in where}
        for index, key in enumerate(sequence):
            self._trains[key] = _Train(t0, len(sequence) * every, first + index * every, hold)
        self._row_low = dict.fromkeys(self.rows, False)

    def pins(self) -> tuple[int, ...]:
        return (*self.rows, *self.cols)

    def _columns(self, when: float, row_low: Callable[[int], bool]) -> tuple[int, ...]:
        driven: set[int] = set()
        for key, train in self._trains.items():
            if train.active(when):
                row, col = self._where[key]
                if row_low(self.rows[row]):
                    driven.add(col)
        return tuple(0 if col in driven else 1 for col in range(4))

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        if pin not in self.cols:
            return None
        columns = self._columns(now, lambda row: outputs(row) == 0)
        return 0 if columns[self.cols.index(pin)] == 0 else None

    def on_output(self, pin: int, level: int, now: float) -> None:
        if pin in self._row_low:
            self._row_low[pin] = level == 0

    def next_change(self, now: float) -> float | None:
        def levels(when: float) -> tuple[int, ...]:
            return self._columns(when, lambda row: self._row_low[row])

        edges = [edge for train in self._trains.values() for edge in train.edges_after(now)]
        return _next_change(now, levels, edges)

    def press_key(self, key: str, now: float, hold: float = 0.3) -> None:
        if key not in self._trains:
            raise ValueError(f"{self.name}: no key {key!r} on the layout")
        self._trains[key].add(now, hold)

    def state(self) -> dict[str, object]:
        now = self._clock.now()
        return {"pressed": [key for key in self._where if self._trains[key].active(now)]}


def _detent(start: float, step: int) -> tuple[tuple[float, int, int], ...]:
    """The four phases of one detent as (time, line, level). Clockwise drops DT, then CLK, then raises DT and CLK;
    counter-clockwise drops CLK, then DT, then raises CLK and DT. The sample counts a CLK fall with DT low as clockwise
    and with DT high as counter-clockwise."""
    if step > 0:
        return ((start, _DT, 0), (start + PHASE, _CLK, 0), (start + 2 * PHASE, _DT, 1), (start + 3 * PHASE, _CLK, 1))
    return ((start, _CLK, 0), (start + PHASE, _DT, 0), (start + 2 * PHASE, _CLK, 1), (start + 3 * PHASE, _DT, 1))


class RotaryEncoder:
    """A KY-040-style rotary encoder with CLK, DT and a push switch SW, all pulled up. Follows
    rotary-encoder/c/src/rotary-encoder.c: CLK and DT on GPIO17 and GPIO18, SW on GPIO27, each set with a pull-up and a
    falling-edge event. The sample's handler decodes a CLK fall with DT high as counter-clockwise (position--) and with
    DT low as clockwise (position++), and it accepts SW only 200 ms after its last accepted press.

    The schedule turns the knob three detents clockwise and then three counter-clockwise every 8 s, the first 1 s
    after wiring, and presses SW at 5 s for 0.3 s. turn() adds detents on demand, placed clear of the schedule;
    press() presses SW on demand."""

    def __init__(self, name: str, clk: int, dt: int, sw: int, clock: Clock) -> None:
        if len({clk, dt, sw}) != 3:
            raise ValueError(f"{name}: CLK, DT and SW are three different pins")
        self.name = name
        self.clk = clk
        self.dt = dt
        self.sw = sw
        self._index = {clk: _CLK, dt: _DT, sw: _SW}
        self._clock = clock
        self._t0 = clock.now()
        self._switch = _Train(self._t0, CYCLE, ROTARY_SWITCH_AT, ROTARY_SWITCH_HOLD)
        self._manual: list[tuple[float, int]] = []

    def pins(self) -> tuple[int, ...]:
        return (self.clk, self.dt, self.sw)

    def _cycle(self, c: int) -> list[tuple[float, int]]:
        if c < 0:
            return []
        base = self._t0 + c * CYCLE
        return [(base + offset, step) for offset, step in ROTARY_DETENTS]

    def _detents(self, around: float) -> list[tuple[float, int]]:
        k = math.floor((around - self._t0) / CYCLE)
        found = [detent for c in range(k - 1, k + 3) for detent in self._cycle(c)]
        return found + self._manual

    def _transitions(self, around: float) -> list[tuple[float, int, int]]:
        return [phase for start, step in self._detents(around) for phase in _detent(start, step)]

    def _levels(self, when: float) -> tuple[int, int, int]:
        """CLK, DT and SW as they read at `when`: the last phase each line reached, else the pull-up level 1."""
        latest: dict[int, tuple[float, int]] = {}
        for at, line, value in self._transitions(when):
            if at <= when and (line not in latest or at >= latest[line][0]):
                latest[line] = (at, value)
        clk = latest[_CLK][1] if _CLK in latest else 1
        dt = latest[_DT][1] if _DT in latest else 1
        sw = 0 if self._switch.active(when) else 1
        return clk, dt, sw

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        index = self._index.get(pin)
        if index is None:
            return None
        return 0 if self._levels(now)[index] == 0 else None

    def on_output(self, pin: int, level: int, now: float) -> None:
        """The encoder has no outputs."""

    def next_change(self, now: float) -> float | None:
        edges = [when for when, _, _ in self._transitions(now) if when > now]
        return _next_change(now, self._levels, edges + self._switch.edges_after(now))

    def _position(self, now: float) -> int:
        """The knob's detents, clockwise positive, from every detent that has started by now."""
        complete = max(0, math.floor((now - self._t0) / CYCLE))
        net = complete * sum(step for _, step in ROTARY_DETENTS)
        net += sum(step for start, step in self._cycle(complete) if start <= now)
        net += sum(step for start, step in self._manual if start <= now)
        return net

    def _clear(self, when: float) -> float:
        while True:
            clashes = [start for start, _ in self._detents(when) if abs(start - when) < DETENT_GAP - 1e-9]
            if not clashes:
                return when
            when = max(clashes) + DETENT_GAP

    def turn(self, steps: Sequence[int], now: float) -> list[float]:
        """Turns the knob by the given detents (+1 clockwise, -1 counter-clockwise). Each starts at the earliest time at
        or after now, and after the previous one, that leaves DETENT_GAP to every other detent. Returns their starts."""
        if any(step not in (1, -1) for step in steps):
            raise ValueError(f"{self.name}: a detent is +1 (clockwise) or -1 (counter-clockwise)")
        starts: list[float] = []
        earliest = now
        for step in steps:
            start = self._clear(earliest)
            self._manual.append((start, step))
            starts.append(start)
            earliest = start + DETENT_GAP
        return starts

    def press(self, now: float, hold: float = ROTARY_SWITCH_HOLD) -> None:
        self._switch.add(now, hold)

    def state(self) -> dict[str, object]:
        now = self._clock.now()
        return {"position": self._position(now), "pressed": self._switch.active(now)}


@profile("led-button")
def _led_button(clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """led-button: a pull-up button on GPIO20 and the LED on GPIO16 (header pins 38 and 36)."""
    button = Button("button", 20, clock, active_low=True, pull=1)
    return [(button, {20: button.pull}), (IndicatorLed("led", 16), {})]


@profile("eletromagnet-relay")
def _eletromagnet_relay(clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """eletromagnet-relay: a pull-down button on GPIO19 (pressed high) and the relay's IN pin on GPIO17."""
    button = Button("button", 19, clock, active_low=False, pull=0)
    return [(button, {19: button.pull}), (RelayCoil("relay", 17, active_high=True), {})]


@profile("pir-sensor")
def _pir_sensor(clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """pir-sensor: the PIR output on GPIO21 (no pull; the sensor drives it) and the LED on GPIO20."""
    return [(Pir("pir", 21, clock), {21: 0}), (IndicatorLed("led", 20), {})]


@profile("keypad-numeric")
def _keypad_numeric(clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """keypad-numeric: rows on GPIO 18, 23, 24 and 25; columns on GPIO 12, 16, 20 and 21 with pull-ups."""
    keypad = Keypad("keypad", (18, 23, 24, 25), (12, 16, 20, 21), clock)
    return [(keypad, {12: 1, 16: 1, 20: 1, 21: 1})]


@profile("rotary-encoder")
def _rotary_encoder(clock: Clock) -> list[tuple[Part, dict[int, int]]]:
    """rotary-encoder: CLK on GPIO17, DT on GPIO18, the push switch on GPIO27, all with pull-ups."""
    knob = RotaryEncoder("rotary", 17, 18, 27, clock)
    return [(knob, {17: 1, 18: 1, 27: 1})]
