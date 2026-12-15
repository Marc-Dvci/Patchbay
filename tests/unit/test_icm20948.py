"""The ICM-20948 model against its datasheet, and the QNX sample's own transfers replayed through I2cBus."""

from __future__ import annotations

import json
import re
import struct

import pytest

from patchbay.chips import icm20948 as m
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

ADDR = 0x69
BANK_0, BANK_1, BANK_2, BANK_3 = 0x00, 0x10, 0x20, 0x30  # the REG_BANK_SEL values
G = 9.80665
# The sample's own constants, from imu-icm-20948.c
ACCEL_SENSITIVITY = 8192.0
GYRO_SENSITIVITY = 65.5
I2C_SUCCESS = 0
I2C_ERROR_OPERATION_FAILED = -3


def setup(address: int = ADDR) -> tuple[FakeClock, m.Icm20948, I2cBus]:
    clock = FakeClock(100.0)
    chip = m.Icm20948(clock, address=address)
    bus = I2cBus()
    bus.attach(chip)
    return clock, chip, bus


def rd(bus: I2cBus, reg: int, n: int = 1, addr: int = ADDR) -> bytes | None:
    r = bus.transfer([Segment(addr, False, bytes([reg])), Segment(addr, True, length=n)])
    return r[1].data if all(x.ok for x in r) else None


def wr(bus: I2cBus, reg: int, *vals: int, addr: int = ADDR) -> bool:
    return bus.transfer([Segment(addr, False, bytes([reg, *vals]))])[0].ok


def awake(bus: I2cBus, clock: FakeClock, seconds: float = 0.1) -> None:
    assert wr(bus, m.PWR_MGMT_1, 0x01)
    clock.advance(seconds)


def convert(raw: bytes) -> list[float]:
    """The sample's conversion: big-endian int16 over 8192 LSB per g (accel) and 65.5 LSB per deg/s (gyro)."""
    v = [int.from_bytes(raw[i : i + 2], "big", signed=True) for i in range(0, 12, 2)]
    return [x / ACCEL_SENSITIVITY for x in v[:3]] + [x / GYRO_SENSITIVITY for x in v[3:]]


class Sample:
    """The sample's rpi_i2c helpers, each as the combined transfer it produces, and its printf lines in `out`."""

    def __init__(self, bus: I2cBus, clock: FakeClock) -> None:
        self.bus = bus
        self.clock = clock
        self.out: list[str] = []

    def _send(self, segs: list[Segment]) -> tuple[int, bytes]:
        res = self.bus.transfer(segs)
        if not all(r.ok for r in res):
            return I2C_ERROR_OPERATION_FAILED, b""
        return I2C_SUCCESS, res[-1].data

    def write_byte_data(self, reg: int, val: int) -> int:  # smbus_write_byte_data: one write of [reg, value]
        return self._send([Segment(ADDR, False, bytes([reg, val]))])[0]

    def read_byte_data(self, reg: int) -> tuple[int, int]:  # smbus_read_byte_data: write [reg], then read 1
        rc, data = self._send([Segment(ADDR, False, bytes([reg])), Segment(ADDR, True, length=1)])
        return rc, data[0] if data else 0

    def read_block_data(self, reg: int, n: int) -> tuple[int, bytes]:  # smbus_read_block_data: write [reg], read n
        return self._send([Segment(ADDR, False, bytes([reg])), Segment(ADDR, True, length=n)])

    def _writes(self, pairs: list[tuple[int, int]]) -> int:
        for reg, val in pairs:
            rc = self.write_byte_data(reg, val)
            if rc:
                return rc
        return I2C_SUCCESS

    def init(self) -> int:
        """icm20948_init(): bank 0, WHO_AM_I, wake, 10 ms, bank 2 full scale, bank 0."""
        rc = self._writes([(m.REG_BANK_SEL, BANK_0)])
        if rc:
            return rc
        rc, whoami = self.read_byte_data(m.WHO_AM_I)
        if rc:
            return rc
        self.out.append(f"ICM-20948 WHO_AM_I = 0x{whoami:02X} (expected 0xEA)")
        rc = self._writes([(m.PWR_MGMT_1, 0x01), (m.PWR_MGMT_2, 0x00)])
        if rc:
            return rc
        self.clock.advance(0.010)  # usleep(10000)
        rc = self._writes(
            [(m.REG_BANK_SEL, BANK_2), (m.ACCEL_CONFIG, 0x01), (m.GYRO_CONFIG_1, 0x01), (m.REG_BANK_SEL, BANK_0)]
        )
        if rc:
            return rc
        self.out.append("ICM-20948 initialization complete.")
        return I2C_SUCCESS

    def calibrate(self, samples: int = 100) -> list[float]:
        """calibrate_imu(): the means in g and deg/s, with 5 ms between reads, and the lines it prints."""
        sums = [0.0] * 6
        for _ in range(samples):
            rc, raw = self.read_block_data(m.ACCEL_XOUT_H, 12)
            assert rc == I2C_SUCCESS
            sums = [s + v for s, v in zip(sums, convert(raw), strict=True)]
            self.clock.advance(0.005)  # usleep(5000)
        offsets = [s / samples for s in sums]
        self.out.append("Calibration complete:")
        self.out.append(
            f"  Accel offsets: X={offsets[0] * G:+7.3f} m/s^2, Y={offsets[1] * G:+7.3f} m/s^2, "
            f"Z={offsets[2] * G:+7.3f} m/s^2"
        )
        self.out.append(
            f"  Gyro offsets:  X={offsets[3]:+7.2f} dps, Y={offsets[4]:+7.2f} dps, Z={offsets[5]:+7.2f} dps"
        )
        return offsets

    def loop(self, iterations: int, offsets: list[float]) -> list[float]:
        """The main loop: offset-corrected readings through the moving average (alpha 0.1), 20 ms apart."""
        filt: list[float] | None = None
        for _ in range(iterations):
            rc, raw = self.read_block_data(m.ACCEL_XOUT_H, 12)
            assert rc == I2C_SUCCESS
            cur = [v - o for v, o in zip(convert(raw), offsets, strict=True)]
            filt = cur if filt is None else [0.1 * c + 0.9 * f for c, f in zip(cur, filt, strict=True)]
            self.out.append(
                f"ACCEL: X={filt[0] * G:7.3f} m/s^2, Y={filt[1] * G:7.3f} m/s^2, Z={filt[2] * G:7.3f} m/s^2"
            )
            self.clock.advance(0.020)  # usleep(LOOP_DELAY_US)
        assert filt is not None
        return filt


# --- the sample's own sequence --------------------------------------------------------------------------------------


def test_sample_init_prints_the_who_am_i_and_completes() -> None:
    clock, chip, bus = setup()
    s = Sample(bus, clock)
    assert s.init() == I2C_SUCCESS
    assert s.out == ["ICM-20948 WHO_AM_I = 0xEA (expected 0xEA)", "ICM-20948 initialization complete."]
    assert chip.bank == 0
    st = chip.state()
    assert st["measuring"] is True and st["sleeping"] is False


def test_sample_calibration_prints_two_g_of_gravity_on_z() -> None:
    """The sample assumes +-4 g (8192 LSB per g), but writes 0x01 to ACCEL_CONFIG, which is +-2 g (16384 LSB per g).
    A level board therefore reads 2 g on z, and the calibration prints about 19.6 m/s^2 where 9.8 is expected."""
    clock, _, bus = setup()
    s = Sample(bus, clock)
    assert s.init() == I2C_SUCCESS
    offsets = s.calibrate()
    assert offsets[2] == pytest.approx(2.0, abs=0.01)
    assert abs(offsets[0]) < 0.005 and abs(offsets[1]) < 0.005
    assert all(abs(v) < 0.2 for v in offsets[3:])
    z_line = next(line for line in s.out if "Accel offsets" in line)
    match = re.search(r"Z=([+-]?\d+\.\d+) m/s\^2", z_line)
    assert match is not None
    assert 19.5 < float(match.group(1)) < 19.7


def test_sample_loop_reads_about_zero_once_the_offsets_are_taken_away() -> None:
    clock, _, bus = setup()
    s = Sample(bus, clock)
    assert s.init() == I2C_SUCCESS
    offsets = s.calibrate()
    filt = s.loop(50, offsets)
    assert all(abs(v) < 0.02 for v in filt[:3])  # g
    assert all(abs(v) < 0.5 for v in filt[3:])  # deg/s
    assert len(s.out) == 2 + 3 + 50


# --- the chip -----------------------------------------------------------------------------------------------------


def test_who_am_i_is_one_combined_transaction() -> None:
    _, _, bus = setup()
    res = bus.transfer([Segment(ADDR, False, bytes([m.WHO_AM_I])), Segment(ADDR, True, length=1)])
    assert [r.ok for r in res] == [True, True]
    assert res[1].data == b"\xea"


def test_the_address_follows_the_ad0_pin() -> None:
    clock = FakeClock()
    assert m.Icm20948(clock).address == 0x69
    _, _, bus = setup(address=0x68)
    assert rd(bus, m.WHO_AM_I, addr=0x68) == b"\xea"
    assert rd(bus, m.WHO_AM_I) is None  # nothing answers at 0x69 on this bus
    with pytest.raises(ValueError):
        m.Icm20948(clock, address=0x6A)


def test_power_on_the_device_is_asleep_and_its_outputs_read_zero() -> None:
    _, chip, bus = setup()
    assert rd(bus, m.PWR_MGMT_1) == bytes([m.PWR_MGMT_1_POWER_ON])
    assert rd(bus, m.ACCEL_XOUT_H, 14) == bytes(14)
    st = chip.state()
    assert st["sleeping"] is True and st["measuring"] is False


def test_reg_bank_sel_is_at_0x7f_in_every_bank_and_reads_back_the_bank() -> None:
    _, chip, bus = setup()
    for bank in (BANK_0, BANK_1, BANK_2, BANK_3):
        assert wr(bus, m.REG_BANK_SEL, bank)
        assert rd(bus, m.REG_BANK_SEL) == bytes([bank])
    assert chip.bank == 3


def test_the_same_address_is_a_different_register_in_another_bank() -> None:
    _, _, bus = setup()
    assert rd(bus, m.WHO_AM_I) == b"\xea"
    assert wr(bus, m.REG_BANK_SEL, BANK_2)
    assert rd(bus, m.WHO_AM_I) == b"\x00"  # GYRO_SMPLRT_DIV in bank 2
    assert rd(bus, m.ACCEL_CONFIG) == b"\x01"
    assert wr(bus, m.REG_BANK_SEL, BANK_1)
    assert rd(bus, m.ACCEL_CONFIG) == b"\x00"


def test_burst_reads_auto_increment_and_the_output_is_big_endian() -> None:
    clock, _, bus = setup()
    awake(bus, clock)
    block = rd(bus, m.ACCEL_XOUT_H, 14)
    assert block is not None
    parts = [rd(bus, m.ACCEL_XOUT_H, 6), rd(bus, m.GYRO_XOUT_H, 6), rd(bus, m.TEMP_OUT_H, 2)]
    assert block == b"".join(p for p in parts if p is not None)
    az = int.from_bytes(block[4:6], "big", signed=True)
    assert abs(az - 16384) <= 60  # 1 g at +-2 g, within the noise


@pytest.mark.parametrize(("config", "g"), [(0x01, 2), (0x03, 4), (0x05, 8), (0x07, 16)])
def test_accel_full_scale_sets_the_counts_per_g(config: int, g: int) -> None:
    clock, chip, bus = setup()
    awake(bus, clock)
    assert wr(bus, m.REG_BANK_SEL, BANK_2) and wr(bus, m.ACCEL_CONFIG, config)
    assert wr(bus, m.REG_BANK_SEL, BANK_0)
    assert chip.state()["accel_fs_g"] == g
    raw = rd(bus, m.ACCEL_XOUT_H, 6)
    assert raw is not None
    z = int.from_bytes(raw[4:6], "big", signed=True)
    assert z == pytest.approx(16384 * 2 / g, rel=0.01)  # 1 g in counts for this range
    assert chip.state()["accel_g"][2] == pytest.approx(1.0, abs=0.01)


@pytest.mark.parametrize(("config", "dps"), [(0x01, 250), (0x03, 500), (0x05, 1000), (0x07, 2000)])
def test_gyro_full_scale_sets_the_range(config: int, dps: int) -> None:
    clock, chip, bus = setup()
    awake(bus, clock)
    assert wr(bus, m.REG_BANK_SEL, BANK_2) and wr(bus, m.GYRO_CONFIG_1, config)
    assert wr(bus, m.REG_BANK_SEL, BANK_0)
    assert chip.state()["gyro_fs_dps"] == dps


def test_the_full_scale_registers_exist_only_in_bank_2() -> None:
    _, chip, bus = setup()
    assert wr(bus, m.ACCEL_CONFIG, 0x07)  # bank 0 at 0x14 is nothing
    assert chip.accel_config == m.FS_CONFIG_RESET


def test_unknown_registers_read_zero_and_writes_to_them_go_nowhere() -> None:
    _, _, bus = setup()
    for bank in (BANK_0, BANK_1, BANK_2, BANK_3):
        assert wr(bus, m.REG_BANK_SEL, bank)
        for reg in range(0x7F):  # 0x7F is the bank select itself
            got = rd(bus, reg)
            assert got is not None
            if bank in (BANK_1, BANK_3):
                assert got == b"\x00"
    assert wr(bus, m.REG_BANK_SEL, BANK_0) and wr(bus, 0x55, 0x12)
    assert rd(bus, 0x55) == b"\x00"
    assert rd(bus, m.WHO_AM_I) == b"\xea"


def test_writes_to_read_only_registers_are_ignored() -> None:
    clock, _, bus = setup()
    awake(bus, clock)
    assert wr(bus, m.WHO_AM_I, 0x00)
    assert rd(bus, m.WHO_AM_I) == b"\xea"
    before = rd(bus, m.ACCEL_XOUT_H, 2)
    assert wr(bus, m.ACCEL_XOUT_H, 0x12)
    assert rd(bus, m.ACCEL_XOUT_H, 2) == before


def test_device_reset_restores_the_defaults_and_puts_the_device_back_to_sleep() -> None:
    clock, chip, bus = setup()
    awake(bus, clock)
    assert wr(bus, m.REG_BANK_SEL, BANK_2) and wr(bus, m.ACCEL_CONFIG, 0x07) and wr(bus, m.GYRO_CONFIG_1, 0x07)
    assert wr(bus, m.REG_BANK_SEL, BANK_0) and wr(bus, m.PWR_MGMT_2, 0x3F)
    assert wr(bus, m.PWR_MGMT_1, m.DEVICE_RESET | 0x01)
    assert rd(bus, m.REG_BANK_SEL) == b"\x00"
    assert rd(bus, m.PWR_MGMT_2) == b"\x00"
    assert rd(bus, m.PWR_MGMT_1) == bytes([m.PWR_MGMT_1_POWER_ON])
    assert chip.state()["sleeping"] is True
    assert wr(bus, m.REG_BANK_SEL, BANK_2)
    assert rd(bus, m.ACCEL_CONFIG) == b"\x01"


def test_sleep_holds_the_last_sample_and_waking_resumes() -> None:
    clock, chip, bus = setup()
    awake(bus, clock, 0.1)
    held = rd(bus, m.ACCEL_XOUT_H, 14)
    assert wr(bus, m.PWR_MGMT_1, 0x41)  # SLEEP, CLKSEL 1
    clock.advance(1.0)
    assert rd(bus, m.ACCEL_XOUT_H, 14) == held
    assert chip.state()["sleeping"] is True
    assert wr(bus, m.PWR_MGMT_1, 0x01)
    clock.advance(0.002)
    assert rd(bus, m.ACCEL_XOUT_H, 14) != held


def test_clock_select_7_stops_the_measurements_without_sleep() -> None:
    clock, chip, bus = setup()
    awake(bus, clock)
    assert wr(bus, m.PWR_MGMT_1, 0x07)
    frozen = rd(bus, m.ACCEL_XOUT_H, 14)
    clock.advance(1.0)
    assert rd(bus, m.ACCEL_XOUT_H, 14) == frozen
    st = chip.state()
    assert st["measuring"] is False and st["sleeping"] is False


def test_the_board_sits_level_and_still() -> None:
    clock, chip, bus = setup()
    awake(bus, clock, 0.05)
    st = chip.state()
    assert st["measuring"] is True
    ax, ay, az = st["accel_g"]
    assert abs(ax) < 0.01 and abs(ay) < 0.01
    assert az == pytest.approx(1.0, abs=0.01)
    assert all(abs(v) < 0.5 for v in st["gyro_dps"])
    assert st["temp_c"] == pytest.approx(24.0, abs=0.01)


def test_temperature_follows_the_datasheet_formula() -> None:
    clock, _, bus = setup()
    awake(bus, clock)
    raw = rd(bus, m.TEMP_OUT_H, 2)
    assert raw is not None
    t = int.from_bytes(raw, "big", signed=True) / m.TEMP_SENSITIVITY + 21
    assert t == pytest.approx(24.0, abs=0.01)


def test_the_noise_is_deterministic_and_small() -> None:
    clock_a, _, bus_a = setup()
    clock_b, _, bus_b = setup()
    awake(bus_a, clock_a)
    awake(bus_b, clock_b)
    for _ in range(200):
        clock_a.advance(0.001)
        clock_b.advance(0.001)
        a = rd(bus_a, m.ACCEL_XOUT_H, 6)
        assert a == rd(bus_b, m.ACCEL_XOUT_H, 6)
        assert a is not None
        assert abs(int.from_bytes(a[4:6], "big", signed=True) - 16384) <= 60


def test_state_is_json_serialisable_for_the_panel() -> None:
    clock, chip, bus = setup()
    awake(bus, clock)
    st = json.loads(json.dumps(chip.state()))
    assert st["bank"] == 0 and st["accel_fs_g"] == 2 and st["gyro_fs_dps"] == 250 and st["sleeping"] is False
    assert set(st) == {"bank", "sleeping", "measuring", "accel_fs_g", "gyro_fs_dps", "accel_g", "gyro_dps", "temp_c"}


def test_describe_names_the_register_and_its_value() -> None:
    assert m.describe([(False, b"\x00", True), (True, b"\xea", True)]) == "ICM-20948 bank0 WHO_AM_I = 0xEA"
    assert m.describe([(False, b"\x7f\x20", True)]) == "ICM-20948 REG_BANK_SEL <- 0x20 (bank 2)"
    assert m.describe([(False, b"\x14\x01", True)], bank=2) == "ICM-20948 bank2 ACCEL_CONFIG <- 0x01"
    assert m.describe([(False, b"\x00", False)]) == "ICM-20948 no ACK"


def test_describe_decodes_the_accel_and_gyro_burst() -> None:
    raw = struct.pack(">6h", 0, 0, 16384, 0, 0, 0)
    line = m.describe([(False, b"\x2d", True), (True, raw, True)])
    assert line == (
        "ICM-20948 ACCEL_XOUT_H..: x 0.00 g, y 0.00 g, z 1.00 g; GYRO_XOUT_H..: x 0.00 dps, y 0.00 dps, z 0.00 dps"
    )
    raw4 = struct.pack(">6h", 0, 0, 8192, 0, 0, 0)
    line4 = m.describe([(False, b"\x2d", True), (True, raw4, True)], accel_fs_g=4)
    assert line4.startswith("ICM-20948 ACCEL_XOUT_H..: x 0.00 g, y 0.00 g, z 1.00 g")
