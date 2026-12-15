"""InvenSense (TDK) ICM-20948 nine-axis motion tracker, I2C interface at 0x69 (AD0 high) or 0x68 (AD0 low).

Source: InvenSense / TDK, "ICM-20948 datasheet". What follows from it:
  * register addresses are 7 bits, read in the user bank that REG_BANK_SEL (0x7F) selects. REG_BANK_SEL is at 0x7F in
    every bank; its bits 5:4 are USER_BANK, so 0x00 is bank 0 and 0x20 is bank 2;
  * WHO_AM_I (bank 0, 0x00) reads 0xEA;
  * PWR_MGMT_1 (bank 0, 0x06): DEVICE_RESET (bit 7) restores the register defaults and clears itself, SLEEP (bit 6)
    stops the measurements, CLKSEL (bits 2:0) selects the clock source;
  * FS_SEL in bits 2:1 of ACCEL_CONFIG (bank 2, 0x14) and GYRO_CONFIG_1 (bank 2, 0x01) sets the full scale. FS_SEL 0 to
    3 gives +-2, 4, 8, 16 g and +-250, 500, 1000, 2000 dps, with 16384, 8192, 4096, 2048 LSB per g and 131, 65.5, 32.8,
    16.4 LSB per dps. FCHOICE is bit 0 of both registers;
  * ACCEL_XOUT_H (bank 0, 0x2D) to GYRO_ZOUT_L (0x38), and TEMP_OUT_H and TEMP_OUT_L (0x39, 0x3A), are big-endian two's
    complement; the register address auto-increments on burst reads and writes;
  * TEMP_degC = (TEMP_OUT - RoomTemp_Offset) / Temp_Sensitivity + 21, with Temp_Sensitivity 333.87 LSB per degC.
Modelling choices:
  * the device powers up asleep (PWR_MGMT_1 0x41), as the sample's own wake-up write implies, with the full scales at
    +-2 g and +-250 dps (the 0x01 reset of the configuration registers); RoomTemp_Offset is taken as 0;
  * outputs refresh every 1 ms of measurement time, stop while the device sleeps or CLKSEL is 7, and hold the last
    sample;
  * the board sits still and level: accel (0, 0, +1 g) and gyro 0, each with deterministic noise of about 3 mg and
    0.1 deg/s; the temperature is 24 degC;
  * PWR_MGMT_2, TEMP_DIS, LP_EN, FCHOICE and the DLPF settings are stored and read back, but change nothing;
  * the magnetometer is not modelled: the sample reaches it neither through the bypass nor through the internal I2C
    master.
"""

from __future__ import annotations

import struct

from ..clock import Clock
from ..i2c_bus import I2cChip

ADDRESSES = (0x68, 0x69)

REG_BANK_SEL = 0x7F
WHO_AM_I = 0x00  # bank 0
WHO_AM_I_VALUE = 0xEA
PWR_MGMT_1 = 0x06  # bank 0
PWR_MGMT_2 = 0x07  # bank 0
ACCEL_XOUT_H = 0x2D  # bank 0
GYRO_XOUT_H = 0x33  # bank 0
TEMP_OUT_H = 0x39  # bank 0
TEMP_OUT_L = 0x3A  # bank 0
OUTPUT_LEN = TEMP_OUT_L + 1 - ACCEL_XOUT_H  # 14 bytes, ACCEL_XOUT_H to TEMP_OUT_L
GYRO_CONFIG_1 = 0x01  # bank 2
ACCEL_CONFIG = 0x14  # bank 2

DEVICE_RESET = 0x80
SLEEP = 0x40
CLKSEL_MASK = 0x07
CLKSEL_STOP = 0x07
PWR_MGMT_1_POWER_ON = 0x41  # SLEEP set, CLKSEL 1 (automatic clock)
FS_CONFIG_RESET = 0x01  # FCHOICE set, FS_SEL 0

ACCEL_FS_G = (2, 4, 8, 16)
ACCEL_LSB_PER_G = (16384, 8192, 4096, 2048)
GYRO_FS_DPS = (250, 500, 1000, 2000)
GYRO_LSB_PER_DPS = (131.0, 65.5, 32.8, 16.4)

TEMP_SENSITIVITY = 333.87  # LSB per degC
TEMP_REF_C = 21.0
ROOM_TEMP_OFFSET = 0  # RoomTemp_Offset, in LSB
BOARD_TEMP_C = 24.0

SAMPLE_PERIOD_S = 0.001  # the outputs refresh every 1 ms of measurement time
ACCEL_NOISE_G = 0.003
GYRO_NOISE_DPS = 0.1

MASK64 = (1 << 64) - 1

REGISTER_NAMES: dict[tuple[int, int], str] = {
    (0, WHO_AM_I): "WHO_AM_I",
    (0, PWR_MGMT_1): "PWR_MGMT_1",
    (0, PWR_MGMT_2): "PWR_MGMT_2",
    (0, ACCEL_XOUT_H): "ACCEL_XOUT_H",
    (0, GYRO_XOUT_H): "GYRO_XOUT_H",
    (0, TEMP_OUT_H): "TEMP_OUT_H",
    (2, GYRO_CONFIG_1): "GYRO_CONFIG_1",
    (2, ACCEL_CONFIG): "ACCEL_CONFIG",
}


def _fs_index(config: int) -> int:
    """FS_SEL, bits 2:1 of ACCEL_CONFIG or GYRO_CONFIG_1."""
    return (config >> 1) & 0x03


def _noise(n: int, channel: int) -> float:
    """A deterministic value in [-1, 1) for output sample n and one channel (a splitmix64 hash)."""
    z = (n * 0x9E3779B97F4A7C15 + (channel + 1) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    z ^= z >> 31
    return z / 2.0**63 - 1.0


def _clip16(v: float) -> int:
    return max(-32768, min(32767, round(v)))


def _name(bank: int, reg: int) -> str:
    if reg == REG_BANK_SEL:
        return "REG_BANK_SEL"
    return REGISTER_NAMES.get((bank, reg), f"reg 0x{reg:02X}")


def _s16(data: bytes, i: int) -> int:
    return int.from_bytes(data[i : i + 2], "big", signed=True)


class Icm20948(I2cChip):
    name = "ICM-20948"

    def __init__(self, clock: Clock, address: int = 0x69) -> None:
        if address not in ADDRESSES:
            raise ValueError("the ICM-20948 answers at 0x68 or 0x69 (AD0 pin)")
        self.address = address
        self.clock = clock
        self.pointer = 0
        self._reset(clock.now())

    # --- state -----------------------------------------------------------------------------------------------------
    def _reset(self, now: float) -> None:
        self.bank = 0
        self.pwr1 = PWR_MGMT_1_POWER_ON
        self.pwr2 = 0x00
        self.accel_config = FS_CONFIG_RESET
        self.gyro_config_1 = FS_CONFIG_RESET
        self._banked = 0.0  # measurement seconds from earlier running spells
        self._since: float | None = None  # clock time at which the current running spell began
        self._set_running(now, self._running())

    def _running(self) -> bool:
        return (self.pwr1 & SLEEP) == 0 and (self.pwr1 & CLKSEL_MASK) != CLKSEL_STOP

    def _set_running(self, now: float, running: bool) -> None:
        if running and self._since is None:
            self._since = now
        elif not running and self._since is not None:
            self._banked += now - self._since
            self._since = None

    def _measured(self, now: float) -> float:
        return self._banked if self._since is None else self._banked + (now - self._since)

    def _frame(self, now: float) -> bytes:
        """ACCEL_XOUT_H to TEMP_OUT_L as of the last completed sample: 14 bytes, big-endian."""
        n = int(self._measured(now) / SAMPLE_PERIOD_S)
        if n == 0:
            return bytes(OUTPUT_LEN)
        accel_lsb = ACCEL_LSB_PER_G[_fs_index(self.accel_config)]
        gyro_lsb = GYRO_LSB_PER_DPS[_fs_index(self.gyro_config_1)]
        accel = [ACCEL_NOISE_G * _noise(n, c) for c in range(3)]
        accel[2] += 1.0  # gravity on z, the board level
        gyro = [GYRO_NOISE_DPS * _noise(n, c) for c in range(3, 6)]
        temp = (BOARD_TEMP_C - TEMP_REF_C) * TEMP_SENSITIVITY + ROOM_TEMP_OFFSET
        raw = [_clip16(a * accel_lsb) for a in accel] + [_clip16(g * gyro_lsb) for g in gyro] + [_clip16(temp)]
        return struct.pack(">7h", *raw)

    # --- registers -------------------------------------------------------------------------------------------------
    def _read_reg(self, reg: int, frame: bytes) -> int:
        if reg == REG_BANK_SEL:
            return self.bank << 4
        if self.bank == 0:
            if ACCEL_XOUT_H <= reg < ACCEL_XOUT_H + OUTPUT_LEN:
                return frame[reg - ACCEL_XOUT_H]
            if reg == WHO_AM_I:
                return WHO_AM_I_VALUE
            if reg == PWR_MGMT_1:
                return self.pwr1
            if reg == PWR_MGMT_2:
                return self.pwr2
        elif self.bank == 2:
            if reg == ACCEL_CONFIG:
                return self.accel_config
            if reg == GYRO_CONFIG_1:
                return self.gyro_config_1
        return 0

    def _write_reg(self, reg: int, value: int, now: float) -> bool:
        """Returns True when the write reset the device, which ends the burst."""
        if reg == REG_BANK_SEL:
            self.bank = (value >> 4) & 0x03
        elif self.bank == 0 and reg == PWR_MGMT_1:
            if value & DEVICE_RESET:
                self._reset(now)
                return True
            self.pwr1 = value & 0x7F
            self._set_running(now, self._running())
        elif self.bank == 0 and reg == PWR_MGMT_2:
            self.pwr2 = value & 0x3F
        elif self.bank == 2 and reg == ACCEL_CONFIG:
            self.accel_config = value & 0x3F
        elif self.bank == 2 and reg == GYRO_CONFIG_1:
            self.gyro_config_1 = value & 0x3F
        return False

    # --- bus -------------------------------------------------------------------------------------------------------
    def acks_address(self, read: bool) -> bool:
        return True

    def write(self, data: bytes) -> bool:
        if not data:
            return True
        self.pointer = data[0] & 0x7F
        now = self.clock.now()
        for value in data[1:]:
            if self._write_reg(self.pointer, value, now):
                break
            self.pointer = (self.pointer + 1) & 0x7F
        return True

    def read(self, n: int) -> bytes:
        frame = self._frame(self.clock.now())  # one frame for the whole burst, so its bytes belong together
        out = bytearray()
        for _ in range(n):
            out.append(self._read_reg(self.pointer, frame))
            self.pointer = (self.pointer + 1) & 0x7F
        return bytes(out)

    # --- panel -----------------------------------------------------------------------------------------------------
    def state(self) -> dict[str, object]:
        ax, ay, az, gx, gy, gz, t = struct.unpack(">7h", self._frame(self.clock.now()))
        accel_fs = _fs_index(self.accel_config)
        gyro_fs = _fs_index(self.gyro_config_1)
        accel_lsb = ACCEL_LSB_PER_G[accel_fs]
        gyro_lsb = GYRO_LSB_PER_DPS[gyro_fs]
        return {
            "bank": self.bank,
            "sleeping": (self.pwr1 & SLEEP) != 0,
            "measuring": self._since is not None,
            "accel_fs_g": ACCEL_FS_G[accel_fs],
            "gyro_fs_dps": GYRO_FS_DPS[gyro_fs],
            "accel_g": [round(v / accel_lsb, 3) for v in (ax, ay, az)],
            "gyro_dps": [round(v / gyro_lsb, 3) for v in (gx, gy, gz)],
            "temp_c": round(t / TEMP_SENSITIVITY + TEMP_REF_C, 2),
        }


def _xyz(data: bytes, at: int, lsb: float, unit: str) -> str:
    vals = [_s16(data, at + 2 * i) / lsb for i in range(3)]
    return ", ".join(f"{axis} {v:.2f} {unit}" for axis, v in zip("xyz", vals, strict=True))


def _describe_read(bank: int, reg: int, data: bytes, accel_lsb: float, gyro_lsb: float) -> str:
    if bank == 0 and reg == ACCEL_XOUT_H and len(data) >= 6:
        text = "ACCEL_XOUT_H..: " + _xyz(data, 0, accel_lsb, "g")
        if len(data) >= 12:
            text += "; GYRO_XOUT_H..: " + _xyz(data, 6, gyro_lsb, "dps")
        return text
    if bank == 0 and reg == TEMP_OUT_H and len(data) >= 2:
        return f"TEMP_OUT_H..: {_s16(data, 0) / TEMP_SENSITIVITY + TEMP_REF_C:.2f} degC"
    label = f"bank{bank} {_name(bank, reg)}"
    if not data:
        return f"{label}: no data"
    if len(data) == 1:
        return f"{label} = 0x{data[0]:02X}"
    return f"{label}..: " + " ".join(f"0x{b:02X}" for b in data)


def describe(ops: list[tuple[bool, bytes, bool]], *, bank: int = 0, accel_fs_g: int = 2, gyro_fs_dps: int = 250) -> str:
    """One line for one combined transaction to the chip. Each op is (is_read, data, ok): the bytes written after the
    address, or the bytes read back. `bank`, `accel_fs_g` and `gyro_fs_dps` describe the chip before the transaction."""
    accel_lsb = ACCEL_LSB_PER_G[ACCEL_FS_G.index(accel_fs_g)]
    gyro_lsb = GYRO_LSB_PER_DPS[GYRO_FS_DPS.index(gyro_fs_dps)]
    parts: list[str] = []
    cur_bank = bank
    pointer = 0
    for is_read, data, ok in ops:
        if not ok:
            parts.append("no ACK")
            break
        if not is_read:
            if not data:
                continue
            pointer = data[0] & 0x7F
            for value in data[1:]:
                if pointer == REG_BANK_SEL:
                    cur_bank = (value >> 4) & 0x03
                    parts.append(f"REG_BANK_SEL <- 0x{value:02X} (bank {cur_bank})")
                else:
                    parts.append(f"bank{cur_bank} {_name(cur_bank, pointer)} <- 0x{value:02X}")
                pointer = (pointer + 1) & 0x7F
        else:
            parts.append(_describe_read(cur_bank, pointer, data, accel_lsb, gyro_lsb))
            pointer = (pointer + len(data)) & 0x7F
    if not parts:
        parts.append(f"pointer 0x{pointer:02X}")
    return "ICM-20948 " + "; ".join(parts)
