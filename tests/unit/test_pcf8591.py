"""The PCF8591 model against the NXP data sheet, and against the three QNX PCF8591 samples' own transfers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from patchbay.chips import pcf8591 as p
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

ADDR = 0x48
STEADY = [0.5, 1.0, 2.0, 0.0]  # codes 38, 77, 155 and 0


def steady(volts: list[float]) -> Callable[[float], list[float]]:
    return lambda _t: list(volts)


def setup(inputs: Callable[[float], list[float]] | None = None) -> tuple[FakeClock, p.Pcf8591, I2cBus]:
    clock = FakeClock(0.0)
    chip = p.Pcf8591(clock, inputs=inputs or steady(STEADY))
    bus = I2cBus()
    bus.attach(chip)
    return clock, chip, bus


def read_byte_data(bus: I2cBus, reg: int) -> int | None:
    """smbus_read_byte_data: the register byte, then a repeated start and one byte back."""
    res = bus.transfer([Segment(ADDR, False, bytes([reg])), Segment(ADDR, True, length=1)])
    return res[1].data[0] if all(r.ok for r in res) else None


def read_block_data(bus: I2cBus, reg: int, n: int) -> list[int] | None:
    """smbus_read_block_data: the register byte, then a repeated start and n bytes back."""
    res = bus.transfer([Segment(ADDR, False, bytes([reg])), Segment(ADDR, True, length=n)])
    return list(res[1].data) if all(r.ok for r in res) else None


def write_byte_data(bus: I2cBus, reg: int, value: int) -> bool:
    """smbus_write_byte_data: the register byte and the value, in one write."""
    return bus.transfer([Segment(ADDR, False, bytes([reg, value]))])[0].ok


def read_raw(bus: I2cBus, n: int) -> bytes | None:
    r = bus.transfer([Segment(ADDR, True, length=n)])[0]
    return r.data if r.ok else None


def ggboard_iteration(bus: I2cBus) -> list[str]:
    """One pass of the pcf8591-ggboard loop: each input read twice, then the four-byte auto-increment block."""
    lines = []
    for label, reg in (
        ("New 10K POT value", 0x40),
        ("New 5537 Photoresistor value", 0x41),
        ("New MF58 Thermistor value", 0x42),
        ("New AIN3 value", 0x43),
    ):
        read_byte_data(bus, reg)  # the first read of a channel returns the previous channel's conversion
        lines.append(f"{label}: {read_byte_data(bus, reg)}")
    values = read_block_data(bus, 0x44, 4)
    assert values is not None
    lines.append("New input values: " + "".join(f" {values[i]}" for i in (1, 2, 3, 0)))
    return lines


def test_the_address_is_0x48_to_0x4f_only() -> None:
    assert p.Pcf8591(FakeClock()).address == 0x48
    with pytest.raises(ValueError):
        p.Pcf8591(FakeClock(), address=0x47)
    with pytest.raises(ValueError):
        p.Pcf8591(FakeClock(), address=0x50)


def test_the_10kpot_sample_prints_when_the_pot_value_changes() -> None:
    # pcf8591-10kpot: smbus_read_byte_data(BUS, 0x48, 0x40) every 10 ms; print "New 10K POT value: %d" on change.
    clock, _, bus = setup()
    prev = 0
    lines = []
    for _ in range(3):
        value = read_byte_data(bus, 0x40)
        assert value is not None
        if prev != value:
            lines.append(f"New 10K POT value: {value}")
            prev = value
        clock.advance(0.01)
    assert lines == ["New 10K POT value: 38"]


def test_the_led_control_sample_writes_the_dac_when_the_pot_changes() -> None:
    # pcf8591-10kpot-led-control: read AIN0, print, then smbus_write_byte_data(BUS, 0x48, 0x40, value) on change.
    clock, chip, bus = setup()
    prev = 0
    lines = []
    for _ in range(3):
        value = read_byte_data(bus, 0x40)
        assert value is not None
        if prev != value:
            lines.append(f"New 10K POT value: {value}")
            prev = value
            assert write_byte_data(bus, 0x40, value)
            lines.append(f"Outputting value to DAC (255 = 3.3V): {value}")
        clock.advance(0.01)
    assert lines == ["New 10K POT value: 38", "Outputting value to DAC (255 = 3.3V): 38"]
    st = chip.state()
    assert st["dac"] == 38 and st["output_enabled"] is True


def test_the_pot_reading_lags_the_input_by_one_read() -> None:
    def pot_steps(t: float) -> list[float]:
        return [0.0 if t < 0.015 else 1.0, 0.0, 0.0, 0.0]

    clock, _, bus = setup(pot_steps)
    seen = []
    for _ in range(5):
        seen.append(read_byte_data(bus, 0x40))
        clock.advance(0.01)
    # the input moves between the reads at 0.01 s and 0.02 s; that conversion shows on the read at 0.03 s
    assert seen == [0, 0, 0, 77, 77]


def test_the_ggboard_sample_prints_each_input_and_the_block_in_input_order() -> None:
    expected = [
        "New 10K POT value: 38",
        "New 5537 Photoresistor value: 77",
        "New MF58 Thermistor value: 155",
        "New AIN3 value: 0",
        "New input values:  38 77 155 0",
    ]
    _, _, bus = setup()
    assert ggboard_iteration(bus) == expected
    assert ggboard_iteration(bus) == expected


def test_the_block_starts_with_the_previous_conversion_which_the_sample_lookup_relies_on() -> None:
    _, chip, bus = setup()
    read_byte_data(bus, 0x43)
    read_byte_data(bus, 0x43)  # AIN3, so the result register now holds AIN3's code, 0
    assert read_block_data(bus, 0x44, 4) == [0, 38, 77, 155]
    assert chip.state()["channel"] == 0


def test_a_channel_change_returns_the_previous_channels_conversion() -> None:
    _, _, bus = setup()
    read_byte_data(bus, 0x40)
    read_byte_data(bus, 0x40)  # AIN0 converted: 38
    assert read_byte_data(bus, 0x41) == 38
    assert read_byte_data(bus, 0x41) == 77


def test_auto_increment_wraps_from_channel_3_to_channel_0() -> None:
    _, _, bus = setup()
    read_byte_data(bus, 0x43)
    read_byte_data(bus, 0x43)
    assert read_block_data(bus, 0x44, 6) == [0, 38, 77, 155, 0, 38]


def test_without_auto_increment_the_channel_stays() -> None:
    _, chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x40]))])[0].ok
    assert read_raw(bus, 4) == bytes([0, 38, 38, 38])
    assert chip.state()["channel"] == 0


def test_control_byte_fields_are_parsed() -> None:
    _, chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x44]))])[0].ok
    st = chip.state()
    assert st["output_enabled"] is True and st["auto_increment"] is True
    assert st["channel"] == 0 and st["programming"] == 0
    assert bus.transfer([Segment(ADDR, False, bytes([0x32]))])[0].ok
    st = chip.state()
    assert st["output_enabled"] is False and st["auto_increment"] is False
    assert st["channel"] == 2 and st["programming"] == 3


def test_a_dac_byte_after_the_control_byte_sets_the_output() -> None:
    _, chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x40, 0x80]))])[0].ok
    st = chip.state()
    assert st["dac"] == 0x80 and st["output_enabled"] is True


def test_a_control_only_write_keeps_the_dac_value() -> None:
    _, chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x40, 0x10]))])[0].ok
    assert bus.transfer([Segment(ADDR, False, bytes([0x41]))])[0].ok
    st = chip.state()
    assert st["dac"] == 0x10 and st["channel"] == 1


def test_codes_are_eight_bit_with_full_scale_at_vref() -> None:
    assert p.code_for(0.0) == 0
    assert p.code_for(1.0) == 77
    assert p.code_for(3.3) == 255
    assert p.code_for(5.0) == 255
    assert p.code_for(-0.2) == 0


def test_the_power_on_read_is_zero() -> None:
    _, _, bus = setup()
    assert read_byte_data(bus, 0x40) == 0


def test_unexpected_bytes_do_not_crash() -> None:
    _, chip, bus = setup()
    assert bus.transfer([Segment(ADDR, False, bytes([0x40, 0x10, 0x99, 0xFF]))])[0].ok
    assert read_raw(bus, 0) == b""
    assert read_raw(bus, 6) is not None
    assert chip.state()["dac"] == 0x10


def test_the_default_inputs_are_in_range_and_change_slowly() -> None:
    for t in range(0, 600):
        pot, light, thermistor, ain3 = p.bench_inputs(float(t))
        assert 0.0 <= pot <= 3.3
        assert 1.2 <= light <= 2.4
        assert 1.6 <= thermistor <= 1.8
        assert ain3 == 0.0
    assert abs(p.bench_inputs(10.01)[0] - p.bench_inputs(10.0)[0]) < 0.001


def test_describe_names_the_control_and_the_read() -> None:
    assert (
        p.describe([(False, bytes([0x40]), True), (True, b"\x7f", True)])
        == "PCF8591 control 0x40: AIN0, output on; read 0x7F, the previous conversion"
    )
    assert p.describe([(False, bytes([0x40, 0x80]), True)]) == "PCF8591 control 0x40: AIN0, output on, DAC 0x80"
    assert p.describe([(False, bytes([0x44]), True)]) == "PCF8591 control 0x44: AIN0 onwards, auto-increment, output on"
    assert p.describe([(False, bytes([0x40]), False)]) == "PCF8591 write 0x40 not acknowledged"
    assert p.describe([]) == "PCF8591 no transfer"
