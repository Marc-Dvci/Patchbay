"""Si-En SN3218A 18-channel LED driver on I2C, as the QNX sample sn3218a-rgb-led drives it.

Source: the SN3218A datasheet from Si-En, cited by name only. The register map is the one the sample states in its
comments and README. What follows from it:
  * 0x00 is the shutdown register: bit 0 at 0 is software shutdown, at 1 it is normal operation;
  * 0x01 to 0x12 are 8-bit PWM registers for OUT1 to OUT18, so OUT n is register n;
  * 0x13, 0x14 and 0x15 are LED control registers, each enabling six outputs with bits D5 to D0;
  * 0x16 is the update register: writing any value loads the PWM and LED control registers into the outputs;
  * 0x17 is the reset register: writing it resets every register to its default (the sample writes 0xFF);
  * reads: the sample never reads the chip, so this model NACKs every read address.
Modelling choices: the default after reset is shutdown, with every PWM and LED control register at 0, since the
sample writes 0x01 to leave shutdown after its reset. Any value written to 0x17 resets. Within one write the register
address advances from 0x00 to 0x17; a byte addressed to 0x18 or above is NACKed, and the bytes before it stay applied.
The shutdown register is not part of the update latch and takes effect at once. Bit n of an LED control register
enables the nth output of its group of six (bit 0 of 0x13 is OUT1), and bits 6 and 7 do nothing. The sample's
channel_map is the identity, so LED k is OUT(3k+1), OUT(3k+2) and OUT(3k+3) as red, green and blue. The chip has no
time behaviour of its own: the sample's usleep calls do not change its state. Gamma, output current and fault
behaviour are left out.
"""

from __future__ import annotations

from ..clock import Clock
from ..i2c_bus import I2cChip

SN3218_ADDR = 0x54
OUTPUTS = 18
GROUP = 6  # outputs per LED control register
REG_SHUTDOWN = 0x00
REG_PWM_FIRST = 0x01  # OUT1; OUT n is register n
REG_PWM_LAST = 0x12  # OUT18
REG_ENABLE_FIRST = 0x13  # OUT1-6
REG_ENABLE_LAST = 0x15  # OUT13-18
REG_UPDATE = 0x16
REG_RESET = 0x17
LAST_REGISTER = REG_RESET


class Sn3218a(I2cChip):
    name = "SN3218A"
    address = SN3218_ADDR

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._reset()

    def _reset(self) -> None:
        self.shutdown_reg = 0x00
        self.pwm_pending = [0] * OUTPUTS
        self.enable_pending = [0] * (OUTPUTS // GROUP)
        self.pwm_applied = [0] * OUTPUTS
        self.enable_applied = [0] * (OUTPUTS // GROUP)
        self.latched_at: float | None = None

    @property
    def in_shutdown(self) -> bool:
        return (self.shutdown_reg & 0x01) == 0

    def acks_address(self, read: bool) -> bool:
        return not read  # the sample only writes, so every read address is NACKed

    def write(self, data: bytes) -> bool:
        if not data:
            return True
        addr = data[0]
        if addr > LAST_REGISTER:
            return False
        for value in data[1:]:
            if addr > LAST_REGISTER:
                return False
            self._store(addr, value)
            addr += 1
        return True

    def _store(self, addr: int, value: int) -> None:
        if addr == REG_SHUTDOWN:
            self.shutdown_reg = value
        elif REG_PWM_FIRST <= addr <= REG_PWM_LAST:
            self.pwm_pending[addr - REG_PWM_FIRST] = value
        elif REG_ENABLE_FIRST <= addr <= REG_ENABLE_LAST:
            self.enable_pending[addr - REG_ENABLE_FIRST] = value
        elif addr == REG_UPDATE:
            self.pwm_applied = list(self.pwm_pending)
            self.enable_applied = list(self.enable_pending)
            self.latched_at = self.clock.now()
        elif addr == REG_RESET:
            self._reset()

    def _output(self, i: int) -> int:
        if self.in_shutdown:
            return 0
        group, bit = divmod(i, GROUP)
        if ((self.enable_applied[group] >> bit) & 1) == 0:
            return 0
        return self.pwm_applied[i]

    def state(self) -> dict[str, object]:
        outputs = [self._output(i) for i in range(OUTPUTS)]
        leds = [(outputs[3 * k], outputs[3 * k + 1], outputs[3 * k + 2]) for k in range(OUTPUTS // 3)]
        return {"shutdown": self.in_shutdown, "outputs": outputs, "leds": leds, "latched_at": self.latched_at}


def _kind(addr: int) -> str:
    if addr == REG_SHUTDOWN:
        return "shutdown"
    if REG_PWM_FIRST <= addr <= REG_PWM_LAST:
        return "pwm"
    if REG_ENABLE_FIRST <= addr <= REG_ENABLE_LAST:
        return "enable"
    if addr == REG_UPDATE:
        return "update"
    return "reset"  # the caller only passes addresses up to LAST_REGISTER


def _span(first: int, last: int) -> str:
    return f"OUT{first}" if first == last else f"OUT{first}-{last}"


def _spans(outs: list[int]) -> str:
    spans: list[str] = []
    first = prev = outs[0]
    for n in outs[1:]:
        if n != prev + 1:
            spans.append(_span(first, prev))
            first = n
        prev = n
    spans.append(_span(first, prev))
    return ", ".join(spans)


def _run_text(kind: str, run: list[tuple[int, int]]) -> str:
    if kind == "shutdown":
        return "normal operation" if run[0][1] & 0x01 else "software shutdown"
    if kind == "pwm":
        first, last = run[0][0], run[-1][0]
        values = [value for _, value in run]
        if first == last:
            return f"PWM OUT{first} = {values[0]}"
        shown = " ".join(str(v) for v in values[:3])
        return f"PWM OUT{first}..OUT{last} = {shown}" + (" ..." if len(values) > 3 else "")
    if kind == "enable":
        on: list[int] = []
        off: list[int] = []
        for addr, value in run:
            group = addr - REG_ENABLE_FIRST
            for bit in range(GROUP):
                out = group * GROUP + bit + 1
                if (value >> bit) & 1:
                    on.append(out)
                else:
                    off.append(out)
        parts: list[str] = []
        if on:
            parts.append("enable " + _spans(on))
        if off:
            parts.append("disable " + _spans(off))
        return "; ".join(parts)
    return kind  # "update" or "reset"


def _run_texts(steps: list[tuple[int, int]]) -> list[str]:
    texts: list[str] = []
    start = 0
    while start < len(steps):
        kind = _kind(steps[start][0])
        end = start
        while end < len(steps) and _kind(steps[end][0]) == kind:
            end += 1
        texts.append(_run_text(kind, steps[start:end]))
        start = end
    return texts


def _describe_write(data: bytes) -> str:
    if not data:
        return "empty write"
    addr = data[0]
    if addr > LAST_REGISTER:
        return f"register 0x{addr:02X} unmapped"
    if len(data) == 1:
        return f"select register 0x{addr:02X}"
    steps: list[tuple[int, int]] = []
    unmapped: int | None = None
    for value in data[1:]:
        if addr > LAST_REGISTER:
            unmapped = addr
            break
        steps.append((addr, value))
        addr += 1
    texts = _run_texts(steps)
    if unmapped is not None:
        texts.append(f"register 0x{unmapped:02X} unmapped")
    return "; ".join(texts)


def describe(ops: list[tuple[bool, bytes, bool]]) -> str:
    """One short line for one combined transaction to this chip. Each op is (is_read, data, ok): for a write, data is
    what the master sent after the address byte; for a read, data is what the chip returned (empty when NACKed)."""
    parts: list[str] = []
    for is_read, data, ok in ops:
        if is_read:
            parts.append("read NACKed" if not ok else f"read {data.hex()}")
        else:
            parts.append(_describe_write(data) + ("" if ok else " NACKed"))
    return "SN3218A " + ("; ".join(parts) if parts else "no transfer")
