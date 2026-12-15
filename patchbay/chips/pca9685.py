"""NXP PCA9685 16-channel, 12-bit PWM I2C-bus LED controller. The QNX servo sample uses it at 0x40; the Adafruit DC and
stepper motor HAT uses it at 0x60, where its channels drive two DC H-bridges and two stepper coil pairs.

Source: NXP, "PCA9685 16-channel, 12-bit PWM Fm+ I2C-bus LED controller" data sheet. What follows from it:
  * the register map: MODE1 at 0x00, MODE2 at 0x01, LEDn_ON_L, LEDn_ON_H, LEDn_OFF_L and LEDn_OFF_H at 0x06 + 4n,
    ALL_LED_ON_L, ALL_LED_ON_H, ALL_LED_OFF_L and ALL_LED_OFF_H at 0xFA to 0xFD (a write reaches all 16 channels),
    PRE_SCALE at 0xFE;
  * each ON and OFF time is 12 bits; bit 4 of LEDn_ON_H forces the output fully on and bit 4 of LEDn_OFF_H fully off;
  * the PWM frequency is 25 MHz / (4096 * (PRE_SCALE + 1)), and PRE_SCALE is written only while SLEEP is 1;
  * reset values: MODE1 0x11 (SLEEP and ALLCALL), MODE2 0x04 (OUTDRV), PRE_SCALE 0x1E;
  * with AI (MODE1 bit 5) set, the register pointer moves on after every byte of a write and of a read; without it,
    every byte of a write lands on the register the pointer names;
  * clearing SLEEP starts the oscillator, which takes 500 us to stabilise;
  * MODE1 bit 7 (RESTART) restarts the PWM cycles, and MODE2 bit 4 (INVRT) inverts the output.
Modelling choices: the PWM runs from the internal 25 MHz oscillator and the outputs are always enabled, so EXTCLK,
OUTNE, OUTDRV and OCH are stored and read back but change nothing. A RESTART written while asleep, or within 500 us of
waking, is dropped and reads back as 0; an accepted one reads back as 1 and changes no register. FULL OFF wins over
FULL ON. Channels reset to off. The register pointer wraps from 0xFF to 0x00. Registers the model does not implement
(the sub-address and All Call registers at 0x02 to 0x05, 0x46 to 0xF9, TestMode at 0xFF) read 0 and ignore writes,
and the ALL_LED registers read 0. MODE2 keeps bits 4 to 0. A PRE_SCALE below 3 is stored as written. The All Call
address 0x70 is not answered, since the bus delivers each address to one chip. While asleep the counter stops; the
state still reports the programmed duty.
"""

from __future__ import annotations

from ..clock import Clock
from ..i2c_bus import I2cChip

OSC_HZ = 25_000_000
MODE1 = 0x00
MODE2 = 0x01
LED0 = 0x06
ALL_LED = 0xFA
PRE_SCALE = 0xFE
RESET_MODE1 = 0x11
RESET_MODE2 = 0x04
RESET_PRE_SCALE = 0x1E
RESTART = 0x80
EXTCLK = 0x40
AI = 0x20
SLEEP = 0x10
SUB1, SUB2, SUB3, ALLCALL = 0x08, 0x04, 0x02, 0x01
OCH, OUTDRV, INVRT = 0x08, 0x04, 0x10
FULL = 0x10  # bit 4 of the _H registers
OSC_START_S = 500e-6
MODE2_MASK = 0x1F
FIELDS = ("ON_L", "ON_H", "OFF_L", "OFF_H")
MODE1_BITS = (
    (RESTART, "RESTART"),
    (EXTCLK, "EXTCLK"),
    (AI, "AI"),
    (SLEEP, "SLEEP"),
    (SUB1, "SUB1"),
    (SUB2, "SUB2"),
    (SUB3, "SUB3"),
    (ALLCALL, "ALLCALL"),
)
MODE2_BITS = ((INVRT, "INVRT"), (OCH, "OCH"), (OUTDRV, "OUTDRV"))

# The motor HAT's channels, from the sample's lib/motor_kit.c. A DC motor is (PWM enable, IN1, IN2): IN1 is the
# sample's `positive` pin, driven for forward, and IN2 its `negative` pin.
DC_MOTORS: dict[str, tuple[int, int, int]] = {"M1": (8, 10, 9), "M2": (13, 12, 11), "M3": (2, 4, 3), "M4": (7, 6, 5)}
# A stepper is ((enable 1, enable 2), a1, a2, b1, b2). The phase counts the energised coil in the sample's order.
STEPPERS: dict[str, tuple[tuple[int, int], int, int, int, int]] = {
    "S1": ((8, 13), 10, 9, 11, 12),
    "S2": ((7, 2), 4, 3, 5, 6),
}
COIL_ORDER = ("a2", "b1", "a1", "b2")


def frequency_hz(prescale: int) -> float:
    return OSC_HZ / (4096 * (prescale + 1))


def duty_of(on_l: int, on_h: int, off_l: int, off_h: int, invert: bool = False) -> float:
    """Output duty cycle, from 0 to 1, of one channel given its four registers."""
    if off_h & FULL:
        raw = 0.0
    elif on_h & FULL:
        raw = 1.0
    else:
        on = ((on_h & 0x0F) << 8) | on_l
        off = ((off_h & 0x0F) << 8) | off_l
        raw = ((off - on) % 4096) / 4096.0
    return 1.0 - raw if invert else raw


def reg_name(reg: int) -> str:
    if reg == MODE1:
        return "MODE1"
    if reg == MODE2:
        return "MODE2"
    if reg == PRE_SCALE:
        return "PRE_SCALE"
    if _is_led(reg):
        return f"LED{(reg - LED0) // 4} {FIELDS[(reg - LED0) % 4]}"
    if _is_all_led(reg):
        return f"ALL_LED_{FIELDS[reg - ALL_LED]}"
    return f"reg 0x{reg:02X}"


def _is_led(reg: int) -> bool:
    return LED0 <= reg < LED0 + 64


def _is_all_led(reg: int) -> bool:
    return ALL_LED <= reg <= ALL_LED + 3


def _field_mask(reg: int) -> int:
    field = (reg - LED0) % 4 if _is_led(reg) else reg - ALL_LED
    return 0x1F if field % 2 else 0xFF


class Pca9685(I2cChip):
    name = "PCA9685"

    def __init__(self, clock: Clock, address: int = 0x40) -> None:
        if not 0x40 <= address <= 0x7F:
            raise ValueError("the PCA9685 answers at 0x40 to 0x7F (A5 to A0 pins)")
        self.address = address
        self.clock = clock
        self.regs = bytearray(256)
        self.regs[MODE1] = RESET_MODE1
        self.regs[MODE2] = RESET_MODE2
        self.regs[PRE_SCALE] = RESET_PRE_SCALE
        self.pointer = 0
        self.osc_ready_at: float | None = None  # None while asleep: the oscillator is off

    @property
    def asleep(self) -> bool:
        return bool(self.regs[MODE1] & SLEEP)

    # --- I2C -------------------------------------------------------------------------------------------------------
    def write(self, data: bytes) -> bool:
        if not data:
            return True
        self.pointer = data[0]
        for value in data[1:]:
            self._store(self.pointer, value)
            if self.regs[MODE1] & AI:
                self.pointer = (self.pointer + 1) & 0xFF
        return True

    def read(self, n: int) -> bytes:
        out = bytearray()
        for _ in range(n):
            out.append(self.regs[self.pointer])
            if self.regs[MODE1] & AI:
                self.pointer = (self.pointer + 1) & 0xFF
        return bytes(out)

    def _store(self, reg: int, value: int) -> None:
        if reg == MODE1:
            self._write_mode1(value)
        elif reg == MODE2:
            self.regs[MODE2] = value & MODE2_MASK
        elif reg == PRE_SCALE:
            if self.asleep:
                self.regs[PRE_SCALE] = value
        elif _is_led(reg):
            self.regs[reg] = value & _field_mask(reg)
        elif _is_all_led(reg):
            for channel in range(16):
                self.regs[LED0 + 4 * channel + (reg - ALL_LED)] = value & _field_mask(reg)
        # any other register is not implemented: the byte is acknowledged and dropped

    def _write_mode1(self, value: int) -> None:
        now = self.clock.now()
        if value & SLEEP:
            self.osc_ready_at = None
        elif self.asleep:
            self.osc_ready_at = now + OSC_START_S
        if value & RESTART and (self.osc_ready_at is None or now < self.osc_ready_at):
            value &= ~RESTART
        self.regs[MODE1] = value & 0xFF

    # --- what the outputs do --------------------------------------------------------------------------------------
    def frequency(self) -> float:
        return frequency_hz(self.regs[PRE_SCALE])

    def duty(self, channel: int) -> float:
        base = LED0 + 4 * channel
        r = self.regs
        return duty_of(r[base], r[base + 1], r[base + 2], r[base + 3], invert=bool(r[MODE2] & INVRT))

    def state(self) -> dict[str, object]:
        period_us = 1e6 / self.frequency()
        channels: list[dict[str, object]] = []
        for ch in range(16):
            d = self.duty(ch)
            channels.append({"channel": ch, "duty": d, "pulse_us": d * period_us})
        return {
            "address": self.address,
            "sleeping": self.asleep,
            "frequency_hz": self.frequency(),
            "prescale": self.regs[PRE_SCALE],
            "invert": bool(self.regs[MODE2] & INVRT),
            "channels": channels,
        }

    def motors(self) -> dict[str, object]:
        """What the motor HAT's DC motors and steppers are doing, read from their PWM channels."""
        dc: dict[str, object] = {}
        for name, (enable, in1, in2) in DC_MOTORS.items():
            p, n = self.duty(in1), self.duty(in2)
            if p == 0 and n == 0:
                direction, speed = "released", 0.0
            elif p == n:
                direction, speed = "brake", 0.0
            elif p > n:
                direction, speed = "forward", p - n
            else:
                direction, speed = "backward", n - p
            dc[name] = {"direction": direction, "speed": speed, "enabled": self.duty(enable) >= 0.5}
        steppers: dict[str, object] = {}
        for name, ((en1, en2), a1, a2, b1, b2) in STEPPERS.items():
            duties = [self.duty(c) for c in (a2, b1, a1, b2)]
            energised = [coil for coil, d in zip(COIL_ORDER, duties, strict=True) if d >= 0.5]
            phase = duties.index(max(duties)) if max(duties) > 0 else None
            enabled = self.duty(en1) >= 0.5 and self.duty(en2) >= 0.5
            steppers[name] = {"enabled": enabled, "phase": phase, "energised": energised}
        return {"dc": dc, "stepper": steppers}


# --- the panel's line for one transaction ----------------------------------------------------------------------------
def _ms(duty: float, freq_hz: float) -> float:
    return duty * 1000.0 / freq_hz if freq_hz > 0 else 0.0


def _pwm_text(label: str, on_l: int, on_h: int, off_l: int, off_h: int, freq_hz: float) -> str:
    on = "full" if on_h & FULL else str(((on_h & 0x0F) << 8) | on_l)
    off = "full" if off_h & FULL else str(((off_h & 0x0F) << 8) | off_l)
    ms = _ms(duty_of(on_l, on_h, off_l, off_h), freq_hz)
    return f"{label} on {on} off {off} ({ms:.2f} ms)"


def _value_text(reg: int, value: int) -> str:
    if reg == PRE_SCALE:
        return f"{value} ({frequency_hz(value):.1f} Hz)"
    if reg == MODE1:
        flags = [label for bit, label in MODE1_BITS if value & bit]
    elif reg == MODE2:
        flags = [label for bit, label in MODE2_BITS if value & bit]
        if value & 0x03:
            flags.append(f"OUTNE {value & 0x03}")
    else:
        return f"0x{value:02X}"
    return f"0x{value:02X} ({', '.join(flags)})" if flags else f"0x{value:02X}"


def _run_text(start: int, values: bytes, read: bool, auto_increment: bool, freq_hz: float) -> str:
    verb = " read" if read else ""
    if not auto_increment and len(values) > 1:
        if read:
            return f"{reg_name(start)} read = {_value_text(start, values[-1])} (auto-increment off: one register)"
        hexes = " ".join(f"0x{v:02X}" for v in values)
        return f"{reg_name(start)} ← {hexes} (auto-increment off: the last byte stays)"
    pieces: list[str] = []
    reg = start
    i = 0
    while i < len(values):
        led_block = _is_led(reg) and (reg - LED0) % 4 == 0
        if len(values) - i >= 4 and (led_block or reg == ALL_LED):
            label = f"LED{(reg - LED0) // 4}" if led_block else "all LEDs"
            on_l, on_h, off_l, off_h = values[i : i + 4]
            pieces.append(_pwm_text(label + verb, on_l, on_h, off_l, off_h, freq_hz))
            i += 4
            reg = (reg + 4) & 0xFF
        else:
            pieces.append(f"{reg_name(reg)}{verb} = {_value_text(reg, values[i])}")
            i += 1
            reg = (reg + 1) & 0xFF
    return "; ".join(pieces)


def describe(
    ops: list[tuple[bool, bytes, bool]],
    *,
    address: int = 0x40,
    freq_hz: float = 50.0,
    auto_increment: bool = True,
) -> str:
    """One combined transaction to the chip, as one line. Each op is (is_read, data, ok): for a write the data is the
    register pointer and then the bytes written; for a read it is the bytes read.

    The bus does not carry the chip's address or PWM frequency, so the caller passes them: freq_hz sets the pulse
    widths in milliseconds (the servo rate is 50 Hz; the motor HAT runs at 1525.9 Hz), and auto_increment says
    whether the chip's MODE1 AI bit is set.
    """
    who = f"PCA9685@0x{address:02X}"
    if not all(ok for _, _, ok in ops):
        return f"{who}: no acknowledge"
    parts: list[str] = []
    pointer: int | None = None
    for is_read, data, _ in ops:
        if not is_read:
            if not data:
                continue
            pointer = data[0]
            values = data[1:]
            if values:
                parts.append(_run_text(pointer, values, False, auto_increment, freq_hz))
                if auto_increment:
                    pointer = (pointer + len(values)) & 0xFF
        elif pointer is None:
            parts.append(f"read {data.hex(' ')} from the current register")
        elif data:
            parts.append(_run_text(pointer, data, True, auto_increment, freq_hz))
            if auto_increment:
                pointer = (pointer + len(data)) & 0xFF
    if not parts and pointer is not None:
        parts.append(f"select {reg_name(pointer)}")
    return f"{who} {'; '.join(parts)}" if parts else who
