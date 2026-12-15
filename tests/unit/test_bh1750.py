"""The BH1750 model against the BH1750FVI data sheet, and against the QNX sample's own transfers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from patchbay.chips import bh1750 as b
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

ADDR = 0x23


def steady(lux: float) -> Callable[[float], float]:
    return lambda _t: lux


def setup(light: Callable[[float], float] | None = None) -> tuple[FakeClock, b.Bh1750, I2cBus]:
    clock = FakeClock(0.0)
    chip = b.Bh1750(clock, light=light or steady(350.0))
    bus = I2cBus()
    bus.attach(chip)
    return clock, chip, bus


def send(bus: I2cBus, *opcodes: int) -> bool:
    return bus.transfer([Segment(ADDR, False, bytes(opcodes))])[0].ok


def read_bytes(bus: I2cBus, n: int = 2) -> bytes | None:
    r = bus.transfer([Segment(ADDR, True, length=n)])[0]
    return r.data if r.ok else None


def count(lux: int) -> bytes:
    return lux.to_bytes(2, "big")


def test_the_default_address_is_0x23_and_only_0x23_or_0x5c_are_accepted() -> None:
    assert b.Bh1750(FakeClock()).address == 0x23
    assert b.Bh1750(FakeClock(), address=0x5C).address == 0x5C
    with pytest.raises(ValueError):
        b.Bh1750(FakeClock(), address=0x30)


def test_the_sample_prints_lux_lines_from_its_own_transfers() -> None:
    # light-sensor-bh-1750: smbus_write_byte(BUS, I2C_ADDR, 0x10), then i2c_read_lux() every 200 ms,
    # which is smbus_read_block(BUS, I2C_ADDR, buf, 2) (no register byte), printing "lux: %d" from lux / 1.2.
    clock, _, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x10]))])[0].ok
    lines = []
    for _ in range(3):
        r = bus.transfer([Segment(ADDR, True, length=2)])[0]
        assert r.ok
        lines.append(f"lux: {int(int.from_bytes(r.data, 'big') / 1.2)}")
        clock.advance(0.2)
    assert lines == ["lux: 0", "lux: 350", "lux: 350"]


def test_an_absent_chip_fails_the_sample_read() -> None:
    bus = I2cBus()
    assert not bus.transfer([Segment(ADDR, True, length=2)])[0].ok


def test_the_first_read_before_any_measurement_is_zero() -> None:
    _, chip, bus = setup()
    assert read_bytes(bus) == count(0)
    assert chip.state() == {"powered": True, "mode": None, "lux": 0.0, "mtreg": 69}


def test_the_result_appears_when_the_h_resolution_measurement_completes() -> None:
    clock, _, bus = setup()
    send(bus, 0x10)
    clock.advance(0.1199)
    assert read_bytes(bus) == count(0)
    clock.advance(0.0001)
    assert read_bytes(bus) == count(420)  # 350 lx at 1.2 counts per lux


def test_a_result_holds_until_the_next_measurement_completes() -> None:
    clock, _, bus = setup(light=lambda t: 100.0 + 1000.0 * t)
    send(bus, 0x10)
    clock.advance(0.2)
    assert read_bytes(bus) == count(264)  # the light at 0.12 s, 220 lx
    clock.advance(0.039)
    assert read_bytes(bus) == count(264)
    clock.advance(0.002)
    assert read_bytes(bus) == count(408)  # the light at 0.24 s, 340 lx


def test_the_low_resolution_measurement_takes_16_ms() -> None:
    clock, _, bus = setup()
    send(bus, 0x13)
    clock.advance(0.0159)
    assert read_bytes(bus) == count(0)
    clock.advance(0.0001)
    data = read_bytes(bus)
    assert data == count(105)  # 350 lx at a quarter of the counts
    assert b.describe([(False, bytes([0x13]), True), (True, data or b"", True)]) == (
        "BH1750 continuous L-resolution; read 0x0069 = 350.0 lx"
    )


def test_a_one_time_measurement_powers_the_chip_down_after_its_result() -> None:
    clock, chip, bus = setup()
    send(bus, 0x20)
    clock.advance(0.05)
    st = chip.state()
    assert st["powered"] is True and st["mode"] == "one-time H-resolution"
    assert read_bytes(bus) == count(0)
    clock.advance(0.07)
    st = chip.state()
    assert st["powered"] is False and st["mode"] is None
    assert read_bytes(bus) == count(420)
    clock.advance(1.0)
    assert read_bytes(bus) == count(420)  # no new measurement without a command


def test_mode_2_halves_the_lux_per_count() -> None:
    clock, _, bus = setup()
    send(bus, 0x11)
    clock.advance(0.12)
    data = read_bytes(bus)
    assert data == count(840)  # 350 lx at 2.4 counts per lux
    assert b.describe([(False, bytes([0x11]), True), (True, data or b"", True)]) == (
        "BH1750 continuous H-resolution mode 2; read 0x0348 = 350.0 lx"
    )


def test_the_measurement_time_register_scales_the_measurement_time() -> None:
    clock, chip, bus = setup()
    assert send(bus, 0x47, 0x7E)  # high bits 7, low bits 30: MTreg 254
    assert chip.state()["mtreg"] == 254
    send(bus, 0x10)
    clock.advance(0.44)  # 0.12 * 254 / 69 is about 0.4417 s
    assert read_bytes(bus) == count(0)
    clock.advance(0.002)
    lux = chip.state()["lux"]
    assert isinstance(lux, float) and lux == pytest.approx(350.0, abs=0.5)


def test_the_default_measurement_time_register_is_69() -> None:
    _, chip, bus = setup()
    assert send(bus, 0x42, 0x65)
    assert chip.state()["mtreg"] == 69


def test_an_out_of_range_measurement_time_is_clamped_when_used() -> None:
    clock, chip, bus = setup()
    assert send(bus, 0x40, 0x60)  # MTreg 0
    assert chip.state()["mtreg"] == 0
    send(bus, 0x10)
    clock.advance(0.06)  # 31 is the shortest in range: 0.12 * 31 / 69 is about 0.054 s
    assert read_bytes(bus) != count(0)


def test_power_down_stops_measuring_and_keeps_the_last_result() -> None:
    clock, chip, bus = setup()
    send(bus, 0x10)
    clock.advance(0.12)
    assert read_bytes(bus) == count(420)
    assert send(bus, 0x00)
    clock.advance(1.0)
    st = chip.state()
    assert st["powered"] is False and st["mode"] is None
    assert read_bytes(bus) == count(420)
    send(bus, 0x10)  # acknowledged, but ignored while powered down
    clock.advance(1.0)
    assert chip.state()["mode"] is None
    assert send(bus, 0x01)
    assert chip.state()["powered"] is True and chip.state()["mode"] is None
    assert read_bytes(bus) == count(420)


def test_reset_clears_the_result_only_while_powered() -> None:
    clock, _, bus = setup()
    send(bus, 0x10)
    clock.advance(0.12)
    send(bus, 0x00)
    assert send(bus, 0x07)
    assert read_bytes(bus) == count(420)  # reset is not effective while powered down
    send(bus, 0x01)
    assert send(bus, 0x07)
    assert read_bytes(bus) == count(0)


def test_an_unknown_command_is_not_acknowledged_and_changes_nothing() -> None:
    _, chip, bus = setup()
    assert not send(bus, 0x12)
    assert chip.state()["mode"] is None and chip.state()["powered"] is True
    assert not send(bus, 0x50)  # a gap between the MTreg ranges
    assert not send(bus, 0x10, 0x12)  # the first byte is taken, the unknown second one is refused
    assert chip.state()["mode"] == "continuous H-resolution"


def test_a_longer_read_pads_with_zeros_and_a_short_read_gives_the_high_byte() -> None:
    clock, _, bus = setup()
    send(bus, 0x10)
    clock.advance(0.12)
    assert read_bytes(bus, 4) == b"\x01\xa4\x00\x00"
    assert read_bytes(bus, 1) == b"\x01"
    assert read_bytes(bus, 0) == b""


def test_state_reports_power_mode_lux_and_mtreg_after_a_measurement() -> None:
    clock, chip, bus = setup()
    send(bus, 0x10)
    clock.advance(0.12)
    st = chip.state()
    assert st["powered"] is True and st["mode"] == "continuous H-resolution" and st["mtreg"] == 69
    assert isinstance(st["lux"], float) and st["lux"] == pytest.approx(350.0, abs=1.0)


def test_describe_names_the_commands_and_the_lux() -> None:
    assert b.describe([(False, bytes([0x10]), True)]) == "BH1750 continuous H-resolution"
    assert b.describe([(True, b"\x01\xa4", True)]) == "BH1750 read 0x01A4 = 350.0 lx"
    assert b.describe([(False, bytes([0x00]), True)]) == "BH1750 power down"
    assert b.describe([(True, b"\x01\xa4", False)]) == "BH1750 read not acknowledged"
    assert b.describe([(False, bytes([0x12]), False)]) == "BH1750 write 0x12 not acknowledged"
    assert b.describe([]) == "BH1750 no transfer"


def test_the_default_light_is_about_300_to_400_lux_and_drifts_slowly() -> None:
    values = [b.room_light(float(t)) for t in range(0, 3001, 10)]
    assert all(300.0 <= v <= 400.0 for v in values)
    assert all(abs(b.room_light(t + 1.0) - b.room_light(t)) < 0.5 for t in range(0, 3000, 10))
