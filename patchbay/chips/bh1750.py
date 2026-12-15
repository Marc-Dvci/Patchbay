"""ROHM BH1750FVI ambient light sensor, I2C interface.

Source: ROHM, "BH1750FVI" digital ambient light sensor IC data sheet, I2C bus interface. What follows from it:
  * one-byte opcodes with no register address: power down 0x00, power on 0x01, reset 0x07 (clears the data register,
    and does nothing while powered down), continuous H-resolution 0x10, H-resolution mode 2 0x11, L-resolution 0x13,
    and the one-time measurements 0x20, 0x21 and 0x23, after which the chip powers down;
  * the measurement time register is set by two writes: the high bits as 0x40 to 0x47, the low bits as 0x60 to 0x7F.
    The default is 69 and the range is 31 to 254;
  * a 2-byte read returns the data register, most significant byte first;
  * lux = count / 1.2 at 1 lx resolution with MTreg 69. Mode 2 (0.5 lx resolution) halves the lux, L-resolution
    (4 lx) multiplies it by four, and MTreg scales it by 69 / MTreg;
  * the typical measurement time is 120 ms in H-resolution and 16 ms in L-resolution at MTreg 69, and it scales with
    MTreg.
Modelling choices: the room is about 350 lx with a slow drift of 45 lx (a sine with a period of about 1131 s). The chip
starts powered on, because the QNX sample writes its mode without a power-on. A read returns the last completed
measurement, which is 0 before the first one and after a reset. A mode command while powered down is acknowledged and
ignored. A change of measurement time restarts the running measurement. An out-of-range MTreg is clamped to 31 to 254
when it is used. A read longer than the two data bytes is padded with zeros. An opcode the model does not know is not
acknowledged and changes nothing.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from ..clock import Clock
from ..i2c_bus import I2cChip

POWER_DOWN = 0x00
POWER_ON = 0x01
RESET = 0x07
MTREG_DEFAULT = 69
MTREG_MIN = 31
MTREG_MAX = 254
EPS = 1e-9  # clock comparisons tolerate float rounding: a measurement of 0.12 s is done at 0.12 s

# opcode -> (name, one-time, resolution in lx, typical measurement time at MTreg 69 in seconds)
MODES: dict[int, tuple[str, bool, float, float]] = {
    0x10: ("continuous H-resolution", False, 1.0, 0.120),
    0x11: ("continuous H-resolution mode 2", False, 0.5, 0.120),
    0x13: ("continuous L-resolution", False, 4.0, 0.016),
    0x20: ("one-time H-resolution", True, 1.0, 0.120),
    0x21: ("one-time H-resolution mode 2", True, 0.5, 0.120),
    0x23: ("one-time L-resolution", True, 4.0, 0.016),
}


def room_light(t: float) -> float:
    """Ambient light in lux, t seconds after power-up: about 350 lx with a slow drift of 45 lx."""
    return 350.0 + 45.0 * math.sin(t / 180.0)


def clamp_mtreg(mtreg: int) -> int:
    return min(MTREG_MAX, max(MTREG_MIN, mtreg))


def lux_from_count(count: int, resolution: float, mtreg: int) -> float:
    return count / 1.2 * resolution * MTREG_DEFAULT / clamp_mtreg(mtreg)


def count_from_lux(lux: float, resolution: float, mtreg: int) -> int:
    return round(lux * 1.2 * clamp_mtreg(mtreg) / (MTREG_DEFAULT * resolution))


def mtreg_high(mtreg: int, opcode: int) -> int:
    return ((opcode & 0x07) << 5) | (mtreg & 0x1F)


def mtreg_low(mtreg: int, opcode: int) -> int:
    return (mtreg & 0xE0) | (opcode & 0x1F)


class Bh1750(I2cChip):
    name = "BH1750"

    def __init__(self, clock: Clock, address: int = 0x23, light: Callable[[float], float] = room_light) -> None:
        if address not in (0x23, 0x5C):
            raise ValueError("the BH1750 answers at 0x23 or 0x5C (ADDR pin)")
        self.address = address
        self.clock = clock
        self.light = light
        self.t0 = clock.now()
        self.powered = True
        self.mtreg = MTREG_DEFAULT
        self._active: tuple[int, float] | None = None  # (opcode of the measurement mode, clock time it started)
        self._register = 0
        self._result_resolution = 1.0
        self._result_mtreg = MTREG_DEFAULT

    def acks_address(self, read: bool) -> bool:
        return True

    def write(self, data: bytes) -> bool:
        for opcode in data:
            if not self._command(opcode):
                return False
        return True

    def read(self, n: int) -> bytes:
        self._settle()
        data = self._register.to_bytes(2, "big")
        return (data + bytes(max(0, n - len(data))))[:n]

    def state(self) -> dict[str, object]:
        self._settle()
        mode = MODES[self._active[0]][0] if self._active is not None else None
        return {
            "powered": self.powered,
            "mode": mode,
            "lux": lux_from_count(self._register, self._result_resolution, self._result_mtreg),
            "mtreg": self.mtreg,
        }

    def _command(self, opcode: int) -> bool:
        self._settle()
        if opcode == POWER_DOWN:
            self.powered = False
            self._active = None
        elif opcode == POWER_ON:
            self.powered = True
        elif opcode == RESET:
            if self.powered:
                self._register = 0
        elif opcode in MODES:
            if self.powered:
                self._active = (opcode, self.clock.now())
        elif 0x40 <= opcode <= 0x47:
            self._set_mtreg(mtreg_high(self.mtreg, opcode))
        elif 0x60 <= opcode <= 0x7F:
            self._set_mtreg(mtreg_low(self.mtreg, opcode))
        else:
            return False
        return True

    def _set_mtreg(self, value: int) -> None:
        self._settle()
        self.mtreg = value
        if self._active is not None:
            self._active = (self._active[0], self.clock.now())  # the new time applies from a new measurement

    def _settle(self) -> None:
        """Bring the data register up to date: it holds the last measurement that has finished by now."""
        if self._active is None:
            return
        opcode, started = self._active
        _, one_time, resolution, base = MODES[opcode]
        duration = base * clamp_mtreg(self.mtreg) / MTREG_DEFAULT
        elapsed = self.clock.now() - started + EPS
        if one_time:
            if elapsed >= duration:
                self._complete(started + duration, resolution)
                self._active = None
                self.powered = False
            return
        finished = int(elapsed // duration)
        if finished >= 1:
            self._complete(started + finished * duration, resolution)

    def _complete(self, at: float, resolution: float) -> None:
        self._result_resolution = resolution
        self._result_mtreg = clamp_mtreg(self.mtreg)
        lux = max(0.0, self.light(at - self.t0))
        self._register = min(0xFFFF, count_from_lux(lux, resolution, self._result_mtreg))


def _hex(data: bytes) -> str:
    return " ".join(f"0x{b:02X}" for b in data)


def describe(ops: list[tuple[bool, bytes, bool]]) -> str:
    """One combined transaction with this chip, in words. A read is converted with the resolution and measurement
    time that this transaction sets, or with the power-on ones."""
    parts: list[str] = []
    resolution = 1.0
    mtreg = MTREG_DEFAULT
    for is_read, data, ok in ops:
        if is_read:
            if not ok:
                parts.append("read not acknowledged")
            elif len(data) == 2:
                count = int.from_bytes(data, "big")
                parts.append(f"read 0x{count:04X} = {lux_from_count(count, resolution, mtreg):.1f} lx")
            elif data:
                parts.append(f"read {_hex(data)} (not a 2-byte count)")
            else:
                parts.append("read no bytes")
            continue
        if not ok:
            parts.append(f"write {_hex(data)} not acknowledged")
            continue
        for opcode in data:
            if opcode in MODES:
                parts.append(MODES[opcode][0])
                resolution = MODES[opcode][2]
            elif opcode == POWER_DOWN:
                parts.append("power down")
            elif opcode == POWER_ON:
                parts.append("power on")
            elif opcode == RESET:
                parts.append("reset")
            elif 0x40 <= opcode <= 0x47:
                mtreg = mtreg_high(mtreg, opcode)
                parts.append(f"measurement time high bits 0x{opcode:02X}")
            elif 0x60 <= opcode <= 0x7F:
                mtreg = mtreg_low(mtreg, opcode)
                parts.append(f"measurement time low bits 0x{opcode:02X}")
            else:
                parts.append(f"unknown command 0x{opcode:02X}")
    if not parts:
        return "BH1750 no transfer"
    return "BH1750 " + "; ".join(parts)
