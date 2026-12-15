"""NXP PCF8591 4-channel 8-bit A/D and single 8-bit D/A converter, I2C interface.

Source: NXP, "PCF8591 8-bit A/D and D/A converter" data sheet. What follows from it:
  * the address is 1001 A2 A1 A0, so 0x48 to 0x4F with the address pins;
  * each write transaction starts with the control byte: bit 6 enables the analog output, bits 5 and 4 select the
    analog input programming, bit 2 is the auto-increment flag, and bits 1 and 0 select the channel;
  * a data byte written after the control byte is the DAC value;
  * the acknowledge of a read's address byte starts the conversion of the selected channel, and the byte returned is
    the result of the previous conversion, so the first read after a channel change returns the old channel's value;
  * with auto-increment, each further read byte starts the conversion of the next channel, wrapping from 3 to 0.
Modelling choices: VREF is VDD, 3.3 V, and 255 is full scale, as the QNX sample's own message says. Only single-ended
conversion is modelled. Bits 5 and 4 are stored and reported, but every programming converts the inputs single-ended,
because no sample uses the differential modes. The power-on control byte, DAC value and last result are 0x00. Bit 3 of
the control byte is ignored. Bytes after the DAC value are acknowledged and ignored. The inputs are the three parts the
QNX samples' boards carry, wired as their READMEs say: AIN0 a potentiometer wiper swept slowly, AIN1 a photoresistor
divider and AIN2 a thermistor divider, and AIN3 grounded.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from ..clock import Clock
from ..i2c_bus import I2cChip

VREF = 3.3  # volts: 255 is full scale
OUTPUT_ENABLE = 0x40
AUTO_INCREMENT = 0x04
CHANNELS = ("AIN0", "AIN1", "AIN2", "AIN3")
PROGRAMMING = (
    "four single-ended inputs",
    "three differential inputs",
    "mixed single-ended and differential inputs",
    "two differential inputs",
)


def bench_inputs(t: float) -> list[float]:
    """Volts on AIN0 to AIN3, t seconds after power-up."""
    pot = 1.65 + 1.5 * math.sin(t / 40.0)
    light = 1.8 + 0.6 * math.sin(t / 150.0)
    thermistor = 1.7 + 0.1 * math.sin(t / 300.0)
    return [pot, light, thermistor, 0.0]


def code_for(volts: float, vref: float = VREF) -> int:
    return max(0, min(255, int(256.0 * volts / vref)))


class Pcf8591(I2cChip):
    name = "PCF8591"

    def __init__(
        self,
        clock: Clock,
        address: int = 0x48,
        inputs: Callable[[float], list[float]] = bench_inputs,
        vref: float = VREF,
    ) -> None:
        if not 0x48 <= address <= 0x4F:
            raise ValueError("the PCF8591 answers at 0x48 to 0x4F (A2, A1, A0 pins)")
        self.address = address
        self.clock = clock
        self.inputs = inputs
        self.vref = vref
        self.t0 = clock.now()
        self.control = 0x00
        self.channel = 0  # the channel the next conversion samples; auto-increment moves it on
        self.dac = 0x00
        self.result = 0x00  # the last conversion: what the next read byte returns

    def acks_address(self, read: bool) -> bool:
        return True

    def write(self, data: bytes) -> bool:
        if not data:
            return True
        self.control = data[0]
        self.channel = data[0] & 0x03
        if len(data) >= 2:
            self.dac = data[1]
        return True

    def read(self, n: int) -> bytes:
        out = bytearray()
        for _ in range(n):
            out.append(self.result)
            self.result = code_for(self.inputs(self.clock.now() - self.t0)[self.channel], self.vref)
            if self.control & AUTO_INCREMENT:
                self.channel = (self.channel + 1) & 0x03
        return bytes(out)

    def state(self) -> dict[str, object]:
        volts = self.inputs(self.clock.now() - self.t0)
        return {
            "inputs": [round(v, 3) for v in volts],
            "dac": self.dac,
            "output_enabled": bool(self.control & OUTPUT_ENABLE),
            "channel": self.channel,
            "auto_increment": bool(self.control & AUTO_INCREMENT),
            "programming": (self.control >> 4) & 0x03,
            "result": self.result,
        }


def _control_text(data: bytes) -> str:
    ctrl = data[0]
    channel = CHANNELS[ctrl & 0x03]
    if ctrl & AUTO_INCREMENT:
        channel += " onwards, auto-increment"
    text = f"control 0x{ctrl:02X}: {channel}, output {'on' if ctrl & OUTPUT_ENABLE else 'off'}"
    programming = (ctrl >> 4) & 0x03
    if programming:
        text += f", inputs {PROGRAMMING[programming]} (modelled as single-ended)"
    if len(data) >= 2:
        text += f", DAC 0x{data[1]:02X}"
    return text


def describe(ops: list[tuple[bool, bytes, bool]]) -> str:
    """One combined transaction with this chip, in words. A read's first byte is the previous conversion, so the
    channel a read shows is the one selected before it, not the one in this transaction."""
    parts: list[str] = []
    for is_read, data, ok in ops:
        if is_read:
            if not ok:
                parts.append("read not acknowledged")
            elif len(data) == 1:
                parts.append(f"read 0x{data[0]:02X}, the previous conversion")
            elif data:
                hexes = " ".join(f"0x{b:02X}" for b in data)
                parts.append(f"read {hexes}, the first byte the previous conversion")
            else:
                parts.append("read no bytes")
        elif not ok:
            parts.append("write " + " ".join(f"0x{b:02X}" for b in data) + " not acknowledged")
        elif data:
            parts.append(_control_text(data))
    if not parts:
        return "PCF8591 no transfer"
    return "PCF8591 " + "; ".join(parts)
