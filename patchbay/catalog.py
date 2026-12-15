"""The parts on Patchbay's bench, by bus: what the back end wires at start, and what the control socket can patch in.

I2C bus 1 carries one chip per address, so every I2C sample in QNX's repository finds its chip at the address its
source names. SPI bus 0 has two chip selects; QNX's samples expect the MCP3008 or the MAX7219 on chip select 0 and the
joystick game expects both (MCP3008 on 0, MAX7219 on 1), as a person would wire one breakout at a time. The control
socket's "patch" command moves a cord between them.
"""

from __future__ import annotations

from collections.abc import Callable

from . import gpio_inputs, gpio_outputs  # noqa: F401  (register their samples' GPIO wirings)
from .chips.bh1750 import Bh1750
from .chips.bno055 import Bno055
from .chips.icm20948 import Icm20948
from .chips.lcd1602 import Lcd1602
from .chips.max7219 import Max7219
from .chips.mcp3008 import Mcp3008
from .chips.pca9685 import Pca9685
from .chips.pcf8591 import Pcf8591
from .chips.sht3x import Sht3x
from .chips.sn3218a import Sn3218a
from .clock import Clock
from .i2c_bus import I2cChip
from .spi_bus import SpiChip

SPI_CHIPS: dict[str, Callable[[Clock], SpiChip]] = {"mcp3008": Mcp3008, "max7219": Max7219}
SPI_WIRING = {0: "mcp3008", 1: "max7219"}


def i2c_chips(clock: Clock) -> list[I2cChip]:
    return [
        Bno055(clock),
        Sht3x(clock),
        Bh1750(clock),
        Lcd1602(clock),
        Pcf8591(clock),
        Sn3218a(clock),
        Icm20948(clock),
        Pca9685(clock, 0x40),  # pca9685-servo-controller
        Pca9685(clock, 0x60),  # adafruit-dc-stepper-hat: the Motor HAT's PCA9685
    ]


def chip_state(chip: object) -> dict[str, object]:
    """A chip's own state() if it has one, else its name only."""
    state = getattr(chip, "state", None)
    if callable(state):
        out = state()
        if isinstance(out, dict):
            return out
    return {}
