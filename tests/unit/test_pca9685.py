"""The PCA9685 model against its NXP data sheet, driven through I2cBus. The three QNX sample programs are replayed as
their C code issues the transfers through rpi_i2c: each smbus call is one bus transaction, and each sleep advances the
FakeClock."""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from patchbay.chips import pca9685 as p
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

SERVO = 0x40
HAT = 0x60
F_50 = p.frequency_hz(121)  # 50.03 Hz: what `-f 50` gives on the servo sample


def setup_chip(addr: int = SERVO) -> tuple[FakeClock, p.Pca9685, I2cBus]:
    clock = FakeClock(100.0)
    chip = p.Pca9685(clock, addr)
    bus = I2cBus()
    bus.attach(chip)
    return clock, chip, bus


class Host:
    """rpi_i2c calls and the PCA9685 and motor kit helpers of the samples, one bus transaction per C call."""

    def __init__(self, bus: I2cBus, clock: FakeClock, addr: int) -> None:
        self.bus = bus
        self.clock = clock
        self.addr = addr

    def _send(self, data: bytes) -> None:
        assert self.bus.transfer([Segment(self.addr, False, data)])[0].ok

    def write_byte_data(self, reg: int, value: int) -> None:
        self._send(bytes([reg, value]))

    def write_block_data(self, reg: int, values: list[int]) -> None:
        self._send(bytes([reg, *values]))

    def read_byte_data(self, reg: int) -> int:
        res = self.bus.transfer([Segment(self.addr, False, bytes([reg])), Segment(self.addr, True, length=1)])
        assert res[1].ok
        return res[1].data[0]

    # lib/pca9685.c
    def set_pwm_all(self, on: int, off: int) -> None:
        self.write_block_data(p.ALL_LED, [on & 0xFF, on >> 8, off & 0xFF, off >> 8])

    def set_pwm(self, pin: int, on: int, off: int) -> None:
        self.write_block_data(p.LED0 + 4 * pin, [on & 0xFF, on >> 8, off & 0xFF, off >> 8])

    def driver_init(self) -> None:
        self.set_pwm_all(0, 0)
        self.write_byte_data(p.MODE2, 0x24)  # OUTDRV | 0x20, as the sample writes it
        self.write_byte_data(p.MODE1, p.ALLCALL)
        self.clock.advance(0.005)
        self.write_byte_data(p.MODE1, self.read_byte_data(p.MODE1) & ~p.SLEEP & 0xFF)
        self.clock.advance(0.005)

    def set_frequency(self, freq: int) -> None:
        old = self.read_byte_data(p.MODE1)
        self.write_byte_data(p.MODE1, (old & 0x7F) | p.SLEEP)
        self.write_byte_data(p.PRE_SCALE, int(25e6 / 4096.0 / freq + 0.5) - 1)
        self.write_byte_data(p.MODE1, old)
        self.clock.advance(0.005)
        self.write_byte_data(p.MODE1, old | 0xA0)

    def soft_reset(self) -> None:
        # the sample's PCA9685_SOFT_RESET is 0x06, which is LED0_ON_L: no chip reset happens
        self.write_byte_data(p.LED0, 0x00)

    def destroy(self) -> None:
        self.set_pwm_all(0, 0)
        self.soft_reset()

    # lib/motor_kit.c
    def set_pwm_duty_cycle(self, channel: int, duty: int) -> None:
        if duty < 0x10:
            self.set_pwm(channel, 0, 0x1000)
        elif duty == 0xFFFF:
            self.set_pwm(channel, 0x1000, 0)
        else:
            self.set_pwm(channel, 0, duty >> 4)

    def dc_throttle(self, negative: int, positive: int, throttle: int) -> None:
        duty = int(0xFFFF * (abs(throttle) / 100.0))
        if throttle == 0:
            self.set_pwm_duty_cycle(negative, 0xFFFF)
            self.set_pwm_duty_cycle(positive, 0xFFFF)
        elif throttle < 0:
            self.set_pwm_duty_cycle(negative, duty)
            self.set_pwm_duty_cycle(positive, 0)
        else:
            self.set_pwm_duty_cycle(negative, 0)
            self.set_pwm_duty_cycle(positive, duty)


def throttle_steps() -> tuple[list[int], list[int]]:
    """The DC sample's two float loops (0.25 up to 0.4 in steps of 0.01), with C float rounding: the throttles it
    passes as int8_t, forward and backward. Both loops run the same values."""

    def f32(x: float) -> float:
        return struct.unpack("<f", struct.pack("<f", x))[0]

    forward: list[int] = []
    backward: list[int] = []
    t = f32(0.25)
    while t < 0.4:
        forward.append(int(f32(t * 100)))
        backward.append(int(f32(-100 + f32(t * 100))))
        t = f32(t + 0.01)
    return forward, backward


def run_servo(
    bus: I2cBus, clock: FakeClock, freq: int | None, pin: int, on: int, off: int, on_hold: Callable[[], None]
) -> None:
    """pca9685-servo-controller.c, from init to destroy. pin -1 means every pin."""
    h = Host(bus, clock, SERVO)
    h.driver_init()
    h.soft_reset()
    if freq is not None:
        h.set_frequency(freq)
    if pin == -1:
        h.set_pwm_all(on, off)
    else:
        h.set_pwm(pin, on, off)
    clock.advance(1.0)  # sleep(1)
    on_hold()
    h.destroy()


def run_dc(bus: I2cBus, clock: FakeClock, on_step: Callable[[], None]) -> None:
    """adafruit-dc-hat.c: motor3, whose enable is PWM 2 and whose pins are negative 3 and positive 4."""
    h = Host(bus, clock, HAT)
    h.driver_init()
    h.set_frequency(1600)  # motor_kit_init
    h.set_pwm_duty_cycle(2, 0xFFFF)  # motor_kit_dc_init: enable full on
    forward, backward = throttle_steps()
    for throttle in forward + backward:
        h.dc_throttle(3, 4, throttle)
        clock.advance(0.1)  # usleep(100000)
        on_step()
    h.set_pwm_duty_cycle(3, 0)  # motor_kit_dc_release
    h.set_pwm_duty_cycle(4, 0)
    h.destroy()


def run_stepper(bus: I2cBus, clock: FakeClock, on_step: Callable[[], None], on_released: Callable[[], None]) -> None:
    """adafruit-stepper-hat.c: stepper1, enable channels 8 and 13, coils a1 10, a2 9, b1 11, b2 12, SINGLE style,
    200 steps forward then 200 back. Only the aligned positions the program reaches are modelled."""
    h = Host(bus, clock, HAT)
    h.driver_init()
    h.set_frequency(1600)  # motor_kit_init
    h.set_pwm_duty_cycle(8, 0xFFFF)  # motor_kit_stepper_init
    h.set_pwm_duty_cycle(13, 0xFFFF)
    curve = [int(0xFFFF * math.sin(math.pi / (2 * 16) * i)) for i in range(17)]

    def update_coils(cur: int) -> None:
        trailing = (cur // 16) % 4
        leading = (trailing + 1) % 4
        micro = cur % 16
        duty = [0, 0, 0, 0]
        duty[leading] = curve[micro]
        duty[trailing] = curve[16 - micro]
        if duty[leading] == duty[trailing] and duty[leading] > 0:
            duty[leading] = duty[trailing] = 0xFFFF
        h.set_pwm_duty_cycle(9, duty[0])  # a2
        h.set_pwm_duty_cycle(11, duty[1])  # b1
        h.set_pwm_duty_cycle(10, duty[2])  # a1
        h.set_pwm_duty_cycle(12, duty[3])  # b2

    current = 0
    update_coils(current)
    for forward in (True, False):
        for _ in range(200):
            step = 8 if (current // 8) % 2 == 1 else 16  # motor_kit_stepper_step, SINGLE
            current = current + step if forward else current - step
            update_coils(current)
            clock.advance(50e-6)  # nanospin_ns(50000)
            on_step()
    for channel in (9, 11, 10, 12):  # motor_kit_stepper_release: the coils, not the enables
        h.set_pwm_duty_cycle(channel, 0)
    on_released()
    h.destroy()


# --- the chip -------------------------------------------------------------------------------------------------------
def test_reset_values_and_the_power_on_frequency() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    assert h.read_byte_data(p.MODE1) == 0x11
    assert h.read_byte_data(p.MODE2) == 0x04
    assert h.read_byte_data(p.PRE_SCALE) == 0x1E
    state = chip.state()
    assert state["sleeping"] is True
    assert state["frequency_hz"] == pytest.approx(196.9, abs=0.05)
    assert all(c["duty"] == 0 for c in state["channels"])


def test_mode2_keeps_bits_4_to_0() -> None:
    clock, _, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE2, 0x24)
    assert h.read_byte_data(p.MODE2) == 0x04


def test_pre_scale_is_written_only_while_asleep() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.ALLCALL)  # awake
    clock.advance(0.001)
    h.write_byte_data(p.PRE_SCALE, 121)
    assert h.read_byte_data(p.PRE_SCALE) == 0x1E
    h.write_byte_data(p.MODE1, p.SLEEP | p.ALLCALL)
    h.write_byte_data(p.PRE_SCALE, 121)
    assert h.read_byte_data(p.PRE_SCALE) == 121
    assert chip.frequency() == pytest.approx(F_50)


def test_full_on_and_full_off_bits() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    h.set_pwm(3, 0x1000, 0)  # FULL ON
    assert chip.duty(3) == 1.0
    assert chip.state()["channels"][3]["pulse_us"] == pytest.approx(1e6 / chip.frequency())
    h.set_pwm(3, 0, 0x1000)  # FULL OFF
    assert chip.duty(3) == 0.0
    h.set_pwm(3, 0x1000, 0x1000)  # both: FULL OFF wins
    assert chip.duty(3) == 0.0
    h.set_pwm(3, 4096, 307)  # 4096 is the FULL ON bit, so the edges are ignored
    assert chip.duty(3) == 1.0


def test_invrt_inverts_every_output() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    h.write_byte_data(p.MODE2, p.INVRT | p.OUTDRV)
    h.set_pwm(0, 0, 1024)
    assert chip.duty(0) == pytest.approx(0.75)
    h.set_pwm(1, 0, 0x1000)  # FULL OFF inverted is fully on
    assert chip.duty(1) == 1.0
    assert chip.state()["invert"] is True


def test_without_auto_increment_a_four_byte_write_lands_on_one_register() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.ALLCALL)  # awake, AI off, as the servo sample leaves it
    clock.advance(0.001)
    h.set_pwm(0, 0, 307)
    assert bytes(chip.regs[p.LED0 : p.LED0 + 4]) == bytes([0x01, 0x00, 0x00, 0x00])
    assert chip.duty(0) == pytest.approx(4095 / 4096)


def test_with_auto_increment_the_four_bytes_fill_the_channel() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    clock.advance(0.001)
    h.set_pwm(0, 0, 307)
    assert chip.duty(0) == pytest.approx(307 / 4096)
    # at the reset frequency (196.9 Hz) the pulse is 380.7 us; the pulse follows the chip's PRE_SCALE
    assert chip.state()["channels"][0]["pulse_us"] == pytest.approx(307 / 4096 * 1e6 / chip.frequency())
    assert chip.state()["channels"][0]["pulse_us"] == pytest.approx(380.68, abs=0.01)


def test_all_led_write_reaches_every_channel() -> None:
    clock, chip, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    h.set_pwm_all(0x1000, 0)
    assert all(chip.duty(ch) == 1.0 for ch in range(16))
    h.set_pwm_all(0, 0x1000)
    assert all(chip.duty(ch) == 0.0 for ch in range(16))
    assert h.read_byte_data(p.ALL_LED) == 0


def test_restart_is_dropped_until_the_oscillator_has_started() -> None:
    clock, _, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.RESTART | p.ALLCALL)  # wakes the chip; the oscillator is still starting
    assert h.read_byte_data(p.MODE1) == p.ALLCALL
    h.write_byte_data(p.MODE1, p.RESTART | p.ALLCALL)
    assert h.read_byte_data(p.MODE1) == p.ALLCALL
    clock.advance(0.001)
    h.write_byte_data(p.MODE1, p.RESTART | p.ALLCALL)
    assert h.read_byte_data(p.MODE1) == p.RESTART | p.ALLCALL


def test_auto_increment_read_walks_the_registers_and_wraps_at_0xff() -> None:
    clock, _, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    res = bus.transfer([Segment(SERVO, False, bytes([p.PRE_SCALE])), Segment(SERVO, True, length=3)])
    assert res[1].data == bytes([0x1E, 0x00, 0x21])  # PRE_SCALE, TestMode, then wrap to MODE1


def test_read_without_auto_increment_repeats_one_register() -> None:
    clock, _, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.ALLCALL)  # AI off
    h.write_byte_data(p.LED0, 0x05)
    res = bus.transfer([Segment(SERVO, False, bytes([p.LED0])), Segment(SERVO, True, length=3)])
    assert res[1].data == bytes([5, 5, 5])


def test_unimplemented_registers_read_zero_and_ignore_writes() -> None:
    clock, _, bus = setup_chip()
    h = Host(bus, clock, SERVO)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    h.write_byte_data(0x02, 0xAB)  # SUBADR1: not modelled
    h.write_byte_data(0x5A, 0xAB)  # not a register
    h.write_byte_data(0xFF, 0x55)  # TestMode
    assert [h.read_byte_data(r) for r in (0x02, 0x5A, 0xFF)] == [0, 0, 0]


def test_state_is_json_and_lists_every_channel() -> None:
    _, chip, _ = setup_chip(HAT)
    state = chip.state()
    json.dumps(state)
    assert state["address"] == HAT
    assert {"sleeping", "frequency_hz", "channels"} <= set(state)
    assert [c["channel"] for c in state["channels"]] == list(range(16))


# --- the three sample programs ---------------------------------------------------------------------------------------
def test_servo_with_frequency_50_holds_a_1_5_ms_pulse_on_pin_0() -> None:
    clock, chip, bus = setup_chip()
    t0 = clock.now()
    seen: list[dict[str, Any]] = []

    def on_hold() -> None:
        seen.append(chip.state())

    run_servo(bus, clock, freq=50, pin=0, on=0, off=307, on_hold=on_hold)
    during = seen[0]
    assert during["frequency_hz"] == pytest.approx(F_50)
    assert during["prescale"] == 121
    channels = during["channels"]
    assert channels[0]["duty"] == pytest.approx(307 / 4096)
    assert channels[0]["pulse_us"] == pytest.approx(1500, abs=5)
    assert all(c["duty"] == 0 for c in channels[1:])
    assert all(c["duty"] == 0 for c in chip.state()["channels"])  # destroy() zeroes every pin
    assert clock.now() - t0 == pytest.approx(1.015)


def test_servo_without_dash_f_writes_all_four_bytes_to_one_register() -> None:
    clock, chip, bus = setup_chip()
    held: list[tuple[bytes, dict[str, Any]]] = []

    def on_hold() -> None:
        held.append((bytes(chip.regs[p.LED0 : p.LED0 + 4]), chip.state()))

    run_servo(bus, clock, freq=None, pin=0, on=0, off=307, on_hold=on_hold)
    regs, during = held[0]
    assert regs == bytes([0x01, 0x00, 0x00, 0x00])  # the last byte of the four, on LED0_ON_L
    assert during["frequency_hz"] == pytest.approx(196.9, abs=0.05)
    assert during["channels"][0]["duty"] == pytest.approx(4095 / 4096)


def test_servo_without_a_pin_sets_every_channel() -> None:
    clock, chip, bus = setup_chip()
    seen: list[list[dict[str, Any]]] = []

    def on_hold() -> None:
        seen.append(chip.state()["channels"])

    run_servo(bus, clock, freq=50, pin=-1, on=0, off=307, on_hold=on_hold)
    assert all(c["duty"] == pytest.approx(307 / 4096) for c in seen[0])


def test_dc_program_runs_forward_then_backward_then_releases() -> None:
    clock, chip, bus = setup_chip(HAT)
    t0 = clock.now()
    seen: list[tuple[str, float]] = []

    def on_step() -> None:
        m = chip.motors()["dc"]["M3"]
        seen.append((m["direction"], m["speed"]))

    run_dc(bus, clock, on_step)
    forward, backward = throttle_steps()
    assert forward == [25, 26, 26] + list(range(27, 40))  # the float loop repeats 26 once
    assert backward == list(range(-75, -59))
    signed = [round(s * 100) * (1 if d == "forward" else -1) for d, s in seen]
    assert signed == forward + backward
    assert seen[0][0] == "forward" and seen[-1][0] == "backward"
    assert clock.now() - t0 == pytest.approx(3.215)
    assert chip.motors()["dc"]["M3"]["direction"] == "released"


def test_stepper_program_walks_the_coils_and_releases() -> None:
    clock, chip, bus = setup_chip(HAT)
    t0 = clock.now()
    phases: list[object] = []
    released: list[object] = []

    def on_step() -> None:
        phases.append(chip.motors()["stepper"]["S1"]["phase"])

    def on_released() -> None:
        released.append(chip.motors()["stepper"]["S1"])

    run_stepper(bus, clock, on_step, on_released)
    assert phases[:4] == [1, 2, 3, 0]  # b1, a1, b2, a2 in turn
    assert phases[199] == 0  # back on a2 after 200 steps forward
    assert phases[200] == 3  # first step back
    assert phases[399] == 0
    assert released[0] == {"enabled": True, "phase": None, "energised": []}  # enables 8 and 13 stay on
    assert chip.motors()["stepper"]["S1"]["enabled"] is False  # destroy() zeroes them
    assert clock.now() - t0 == pytest.approx(0.035)


def test_motor_state_reads_direction_speed_and_brake() -> None:
    clock, chip, bus = setup_chip(HAT)
    h = Host(bus, clock, HAT)
    h.write_byte_data(p.MODE1, p.AI | p.ALLCALL)
    h.set_pwm_duty_cycle(2, 0xFFFF)  # M3 enabled
    assert chip.motors()["dc"]["M3"] == {"direction": "released", "speed": 0.0, "enabled": True}
    h.dc_throttle(3, 4, 50)
    m3 = chip.motors()["dc"]["M3"]
    assert m3["direction"] == "forward"
    assert m3["speed"] == pytest.approx(0.5, abs=0.001)
    h.dc_throttle(3, 4, -20)
    m3 = chip.motors()["dc"]["M3"]
    assert m3["direction"] == "backward"
    assert m3["speed"] == pytest.approx(0.2, abs=0.001)
    h.dc_throttle(3, 4, 0)
    assert chip.motors()["dc"]["M3"]["direction"] == "brake"


# --- the panel's line ------------------------------------------------------------------------------------------------
def test_describe_lines_for_the_servo_and_the_hat() -> None:
    assert p.describe([(False, bytes([0xFE, 121]), True)]) == "PCA9685@0x40 PRE_SCALE = 121 (50.0 Hz)"
    assert p.describe([(False, bytes([0x06, 0, 0, 0x33, 0x01]), True)]) == "PCA9685@0x40 LED0 on 0 off 307 (1.50 ms)"
    assert p.describe([(False, bytes([0x00, 0x20]), True)], address=0x60) == "PCA9685@0x60 MODE1 = 0x20 (AI)"
    assert (
        p.describe([(False, b"\x00", True), (True, b"\x21", True)], address=0x60)
        == "PCA9685@0x60 MODE1 read = 0x21 (AI, ALLCALL)"
    )
    assert p.describe([(False, b"\x06", True), (True, bytes([0, 0, 0x33, 1]), True)]) == (
        "PCA9685@0x40 LED0 read on 0 off 307 (1.50 ms)"
    )


def test_describe_failed_and_empty_and_pointer_only_transactions() -> None:
    assert p.describe([(False, b"\x00", False), (True, b"", False)]) == "PCA9685@0x40: no acknowledge"
    assert p.describe([(False, b"\xfe", True)]) == "PCA9685@0x40 select PRE_SCALE"
    assert p.describe([]) == "PCA9685@0x40"


def test_describe_without_auto_increment_shows_the_last_byte_stays() -> None:
    assert p.describe([(False, b"\x06\x00\x00\x33\x01", True)], auto_increment=False) == (
        "PCA9685@0x40 LED0 ON_L ← 0x00 0x00 0x33 0x01 (auto-increment off: the last byte stays)"
    )


@given(
    ops=st.lists(st.tuples(st.booleans(), st.binary(max_size=6), st.booleans()), max_size=4),
    ai=st.booleans(),
)
def test_describe_never_fails_on_any_bytes(ops: list[tuple[bool, bytes, bool]], ai: bool) -> None:
    assert p.describe(ops, auto_increment=ai, freq_hz=1525.9).startswith("PCA9685@0x40")


@given(segments=st.lists(st.tuples(st.booleans(), st.binary(max_size=6)), max_size=8))
def test_random_traffic_never_breaks_the_chip(segments: list[tuple[bool, bytes]]) -> None:
    clock, chip, bus = setup_chip()
    for read, data in segments:
        if read:
            bus.transfer([Segment(SERVO, True, length=len(data))])
        else:
            bus.transfer([Segment(SERVO, False, data)])
        clock.advance(0.0002)
    json.dumps(chip.state())
    chip.motors()


@given(
    on_l=st.integers(0, 255),
    on_h=st.integers(0, 255),
    off_l=st.integers(0, 255),
    off_h=st.integers(0, 255),
    invert=st.booleans(),
)
def test_duty_stays_between_0_and_1(on_l: int, on_h: int, off_l: int, off_h: int, invert: bool) -> None:
    assert 0.0 <= p.duty_of(on_l, on_h, off_l, off_h, invert) <= 1.0
