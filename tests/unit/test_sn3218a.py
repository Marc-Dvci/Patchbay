"""The SN3218A model, driven through I2cBus as the QNX sample sn3218a-rgb-led drives it."""

from __future__ import annotations

from patchbay.chips import sn3218a as s
from patchbay.clock import FakeClock
from patchbay.i2c_bus import I2cBus, Segment

ADDR = s.SN3218_ADDR
OFF = (0, 0, 0)
PATTERN = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255)]


def setup() -> tuple[FakeClock, s.Sn3218a, I2cBus]:
    clock = FakeClock(10.0)
    chip = s.Sn3218a(clock)
    bus = I2cBus()
    bus.attach(chip)
    return clock, chip, bus


def wr(bus: I2cBus, *data: int) -> bool:
    """One write transaction: the register address, then the data bytes."""
    return bus.transfer([Segment(ADDR, False, bytes(data))])[0].ok


class SampleRun:
    """The sample's C code: its g_brightness array and the rpi_i2c calls it makes. Each smbus_write_byte_data call is
    one write transaction of two bytes; the usleep and sleep calls advance the clock."""

    def __init__(self, clock: FakeClock, bus: I2cBus) -> None:
        self.clock = clock
        self.bus = bus
        self.brightness = [0] * 18

    def write_byte(self, reg: int, value: int) -> None:
        assert wr(self.bus, reg, value)

    def write_block_loop(self, start: int, data: list[int]) -> None:
        for i, value in enumerate(data):
            self.write_byte(start + i, value)
            self.clock.advance(0.001)  # usleep(1000)

    def reset(self) -> None:
        self.write_byte(0x17, 0xFF)
        self.clock.advance(0.01)

    def init(self) -> None:
        self.reset()
        self.write_byte(0x00, 0x01)
        self.clock.advance(0.01)
        self.write_block_loop(0x13, [0x3F, 0x3F, 0x3F])
        self.clock.advance(0.01)
        self.brightness = [0] * 18
        self.write_block_loop(0x01, self.brightness)
        self.write_byte(0x16, 0x00)

    def set_rgb(self, led: int, r: int, g: int, b: int) -> None:
        self.brightness[3 * led : 3 * led + 3] = [r, g, b]

    def update(self) -> None:
        self.write_block_loop(0x01, self.brightness)
        self.write_byte(0x16, 0x00)

    def cleanup(self) -> None:
        self.brightness = [0] * 18
        self.update()
        self.reset()


def test_the_samples_init_test_pattern_colour_cycle_and_cleanup_light_the_leds_it_means_to() -> None:
    clock, chip, bus = setup()
    run = SampleRun(clock, bus)
    run.init()
    assert chip.state()["shutdown"] is False
    assert chip.enable_applied == [0x3F, 0x3F, 0x3F]
    assert chip.state()["outputs"] == [0] * 18

    for led, colour in enumerate(PATTERN):
        run.set_rgb(led, *colour)
    run.write_block_loop(0x01, run.brightness)
    assert chip.state()["leds"] == [OFF] * 6  # the 18 PWM writes alone do not reach the outputs
    run.write_byte(0x16, 0x00)
    assert chip.state()["leds"] == PATTERN

    for colour in [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0, 0, 0)]:
        for led in range(6):
            run.set_rgb(led, *colour)
        run.update()
        assert chip.state()["leds"] == [colour] * 6
        clock.advance(1.0)  # the sample's sleep(1)

    run.cleanup()
    assert chip.state()["shutdown"] is True
    assert chip.state()["outputs"] == [0] * 18
    assert all(entry == (ADDR, False, 2, True) for entry in bus.log)


def test_pwm_and_enable_writes_reach_the_outputs_only_at_the_update() -> None:
    clock, chip, bus = setup()
    assert wr(bus, 0x00, 0x01)
    assert wr(bus, 0x13, 0x3F)
    assert wr(bus, 0x01, 200)
    assert chip.pwm_pending[0] == 200 and chip.pwm_applied[0] == 0
    assert chip.state()["outputs"][0] == 0
    clock.advance(0.5)
    assert wr(bus, 0x16, 0x00)
    assert chip.state()["outputs"][0] == 200
    assert chip.state()["latched_at"] == 10.5
    assert wr(bus, 0x01, 50)
    assert chip.state()["outputs"][0] == 200  # pending only, until the next update


def test_enable_masks_gate_their_six_outputs_and_ignore_bits_6_and_7() -> None:
    _, chip, bus = setup()
    assert wr(bus, 0x00, 0x01)
    assert wr(bus, 0x01, *[100] * 18)  # one write, the address running on through all 18 PWM registers
    assert wr(bus, 0x13, 0x21)  # bits 0 and 5: OUT1 and OUT6
    assert wr(bus, 0x14, 0x40)  # bit 6 only: no output, so OUT7-12 stay off
    assert wr(bus, 0x15, 0xFF)  # bits 0 to 5: OUT13-18
    assert chip.state()["outputs"] == [0] * 18  # nothing latched yet
    assert wr(bus, 0x16, 0x00)
    lit = {0, 5, 12, 13, 14, 15, 16, 17}
    assert chip.state()["outputs"] == [100 if i in lit else 0 for i in range(18)]


def test_a_write_runs_on_through_the_register_map() -> None:
    _, chip, bus = setup()
    assert wr(bus, 0x11, 1, 2, 3, 4)  # OUT17 and OUT18, then the LED control registers 0x13 and 0x14
    assert chip.pwm_pending[16:] == [1, 2]
    assert chip.enable_pending[:2] == [3, 4]


def test_a_block_write_of_18_values_lands_like_the_samples_18_single_writes() -> None:
    _, chip, bus = setup()
    _, loop_chip, loop_bus = setup()
    values = [(i * 37) % 256 for i in range(18)]
    assert wr(bus, 0x01, *values)
    for i, value in enumerate(values):
        assert wr(loop_bus, 0x01 + i, value)
    assert chip.pwm_pending == loop_chip.pwm_pending == values


def test_a_byte_addressed_past_0x17_is_not_acknowledged_and_changes_nothing() -> None:
    _, chip, bus = setup()
    before = chip.state()
    assert not wr(bus, 0x18, 0x55)
    assert not wr(bus, 0xFF)
    assert chip.state() == before
    assert chip.pwm_pending == [0] * 18


def test_a_write_that_runs_past_the_reset_register_is_nacked_after_the_reset() -> None:
    _, chip, bus = setup()
    assert wr(bus, 0x00, 0x01)
    assert not wr(bus, 0x17, 0xFF, 0x00)  # the reset happens, then the byte addressed to 0x18 is NACKed
    assert chip.in_shutdown


def test_the_shutdown_register_takes_effect_at_once_and_is_not_latched() -> None:
    _, chip, bus = setup()
    assert wr(bus, 0x00, 0x01)
    assert wr(bus, 0x13, 0x3F)
    assert wr(bus, 0x01, 200)
    assert wr(bus, 0x16, 0x00)
    assert chip.state()["outputs"][0] == 200
    assert wr(bus, 0x00, 0x00)
    assert chip.state()["shutdown"] is True and chip.state()["outputs"][0] == 0
    assert wr(bus, 0x00, 0x01)
    assert chip.state()["outputs"][0] == 200  # no update was needed to bring it back
    assert wr(bus, 0x00, 0x02)  # only bit 0 selects the mode
    assert chip.in_shutdown


def test_the_reset_register_returns_every_register_to_its_default() -> None:
    _, chip, bus = setup()
    assert wr(bus, 0x00, 0x01)
    assert wr(bus, 0x13, 0x3F)
    assert wr(bus, 0x01, 255)
    assert wr(bus, 0x16, 0x00)
    assert chip.state()["outputs"][0] == 255
    assert wr(bus, 0x17, 0xFF)
    assert chip.state() == {"shutdown": True, "outputs": [0] * 18, "leds": [OFF] * 6, "latched_at": None}
    assert chip.pwm_pending == [0] * 18 and chip.enable_applied == [0, 0, 0]


def test_reads_are_not_acknowledged() -> None:
    _, _, bus = setup()
    res = bus.transfer([Segment(ADDR, True, length=1)])[0]
    assert not res.ok and res.data == b""
    assert not bus.transfer([Segment(ADDR, True, length=2)])[0].ok


def test_describe_names_each_kind_of_transaction() -> None:
    block = bytes([0x01, 255, 0, 0] + [0] * 15)
    assert s.describe([(False, block, True)]) == "SN3218A PWM OUT1..OUT18 = 255 0 0 ..."
    assert s.describe([(False, bytes([0x05, 128]), True)]) == "SN3218A PWM OUT5 = 128"
    assert s.describe([(False, bytes([0x13, 0x3F, 0x3F, 0x3F]), True)]) == "SN3218A enable OUT1-18"
    assert s.describe([(False, bytes([0x13, 0x01]), True)]) == "SN3218A enable OUT1; disable OUT2-6"
    assert s.describe([(False, bytes([0x16, 0x00]), True)]) == "SN3218A update"
    assert s.describe([(False, bytes([0x17, 0xFF]), True)]) == "SN3218A reset"
    assert s.describe([(False, bytes([0x00, 0x01]), True)]) == "SN3218A normal operation"
    assert s.describe([(False, bytes([0x18, 0x01]), False)]) == "SN3218A register 0x18 unmapped NACKed"
    assert s.describe([(True, b"", False)]) == "SN3218A read NACKed"
    assert s.describe([]) == "SN3218A no transfer"
