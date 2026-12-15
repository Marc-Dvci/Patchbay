"""A GPIO header with parts wired to its lines, and the wiring for each of QNX's GPIO samples.

The guest's driver sees lines through the virtio GPIO device: a direction, an output value it sets, an input value it
reads, and an interrupt type. The board turns those into what the parts see and do:

  * an output line drives the parts wired to it (an LED lights, a relay pulls in, a segment glows);
  * an input line reads what the parts drive onto it, or the line's idle level when no part drives it;
  * a part may change what it drives over time (a PIR sensor sees motion, a person presses a button, a knob turns),
    and the board says when the next such change is due, so the device can raise the interrupt on time.

Each sample's wiring is a profile (`PROFILES`): the same pins as the sample's source and its circuit picture.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from .clock import Clock

NGPIO = 28  # GPIO0..GPIO27 on the Raspberry Pi header, as the samples' rpi_gpio.h counts them (RPI_GPIO_NUM)

DIR_NONE = 0
DIR_OUT = 1
DIR_IN = 2


class Part(Protocol):
    name: str

    def pins(self) -> tuple[int, ...]: ...

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        """The level this part puts on an input pin now, or None if it leaves the pin alone. outputs(pin) is the
        level the guest drives on a pin (None when that pin is not an output): a keypad needs it."""
        ...

    def on_output(self, pin: int, level: int, now: float) -> None:
        """The guest changed an output line wired to this part."""
        ...

    def next_change(self, now: float) -> float | None:
        """When what this part drives changes by itself next, or None."""
        ...

    def state(self) -> dict[str, object]: ...


@dataclass
class Line:
    direction: int = DIR_NONE
    out: int = 0
    idle: int = 0  # what an undriven input reads: the pull resistor of the sample's circuit


@dataclass
class GpioBoard:
    clock: Clock
    ngpio: int = NGPIO
    profile: str = ""
    lines: list[Line] = field(default_factory=list)
    parts: list[Part] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.lines:
            self.lines = [Line() for _ in range(self.ngpio)]

    def wire(self, profile: str) -> None:
        """Pull every part off the header and wire the named sample's circuit."""
        if profile not in PROFILES:
            raise ValueError(f"no wiring named {profile!r}; known: {', '.join(sorted(PROFILES))}")
        self.parts = []
        for line in self.lines:
            line.idle = 0
        build = PROFILES[profile]
        for part, idle in build(self.clock):
            for pin in part.pins():
                if not 0 <= pin < self.ngpio:
                    raise ValueError(f"{part.name}: pin {pin} is not on the header")
            self.parts.append(part)
            for pin, level in idle.items():
                self.lines[pin].idle = level
        self.profile = profile

    def _output(self, pin: int) -> int | None:
        line = self.lines[pin]
        return line.out if line.direction == DIR_OUT else None

    def set_direction(self, pin: int, direction: int) -> None:
        line = self.lines[pin]
        line.direction = direction
        if direction == DIR_OUT:
            self._notify(pin, line.out)

    def set_output(self, pin: int, level: int) -> None:
        line = self.lines[pin]
        line.out = 1 if level else 0
        if line.direction == DIR_OUT:
            self._notify(pin, line.out)

    def _notify(self, pin: int, level: int) -> None:
        now = self.clock.now()
        for part in self.parts:
            if pin in part.pins():
                part.on_output(pin, level, now)

    def level(self, pin: int) -> int:
        """What the pin reads now: the guest's own level on an output, else what a part drives, else the idle level."""
        line = self.lines[pin]
        if line.direction == DIR_OUT:
            return line.out
        now = self.clock.now()
        for part in self.parts:
            if pin in part.pins():
                v = part.drive(pin, now, self._output)
                if v is not None:
                    return 1 if v else 0
        return line.idle

    def next_change(self) -> float | None:
        now = self.clock.now()
        due = [t for p in self.parts if (t := p.next_change(now)) is not None]
        return min(due) if due else None

    def state(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "parts": {p.name: p.state() for p in self.parts},
            "lines": {
                str(i): {"dir": ("none", "out", "in")[ln.direction], "level": self.level(i)}
                for i, ln in enumerate(self.lines)
                if ln.direction != DIR_NONE
            },
        }


# A profile builds its parts and the idle level of each input line that has a pull resistor in the circuit.
Profile = Callable[[Clock], list[tuple[Part, dict[int, int]]]]
PROFILES: dict[str, Profile] = {}


def profile(name: str) -> Callable[[Profile], Profile]:
    def register(fn: Profile) -> Profile:
        PROFILES[name] = fn
        return fn

    return register
