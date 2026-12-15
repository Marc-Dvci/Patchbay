"""The virtio GPIO device (virtio specification, GPIO device section), device ID 41, a request queue and an event queue.

Layouts as Linux carries them in include/uapi/linux/virtio_gpio.h:
  config     le16 ngpio; u8 padding[2]; le32 gpio_names_size
  requestq   device-readable  struct virtio_gpio_request { le16 type; le16 gpio; le32 value; }
             device-writable  struct virtio_gpio_response { u8 status; u8 value; }
                              (GET_NAMES: u8 status, then gpio_names_size bytes of NUL-terminated names)
  eventq     device-readable  struct virtio_gpio_irq_request { le16 gpio; }
             device-writable  struct virtio_gpio_irq_response { u8 status; }
The event queue exists when VIRTIO_GPIO_F_IRQ is negotiated. The driver sets a line's interrupt type with SET_IRQ_TYPE,
then queues one buffer for that line; the device returns it with status VALID when the interrupt fires. Until the
driver queues the next buffer the line's interrupt is masked. An edge that comes while it is masked is latched and
reported as soon as a buffer arrives; a level interrupt fires again on a new buffer while its level holds. Setting
the type to NONE returns the line's queued buffer with status INVALID.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TextIO

from .clock import Clock
from .events import EventLog
from .gpio_board import DIR_IN, DIR_NONE, DIR_OUT, GpioBoard
from .vring import Chain, DeviceRing

DEVICE_ID = 41
F_IRQ = 1 << 0

MSG_GET_NAMES = 0x0001
MSG_GET_DIRECTION = 0x0002
MSG_SET_DIRECTION = 0x0003
MSG_GET_VALUE = 0x0004
MSG_SET_VALUE = 0x0005
MSG_SET_IRQ_TYPE = 0x0006

STATUS_OK = 0
STATUS_ERR = 1

IRQ_NONE = 0x00
IRQ_EDGE_RISING = 0x01
IRQ_EDGE_FALLING = 0x02
IRQ_EDGE_BOTH = 0x03
IRQ_LEVEL_HIGH = 0x04
IRQ_LEVEL_LOW = 0x08
IRQ_TYPES = {IRQ_NONE, IRQ_EDGE_RISING, IRQ_EDGE_FALLING, IRQ_EDGE_BOTH, IRQ_LEVEL_HIGH, IRQ_LEVEL_LOW}

IRQ_STATUS_INVALID = 0
IRQ_STATUS_VALID = 1

REQUEST = struct.Struct("<HHI")
IRQ_REQUEST = struct.Struct("<H")
CONFIG = struct.Struct("<H2xI")

NAMES = {
    MSG_GET_NAMES: "GET_NAMES",
    MSG_GET_DIRECTION: "GET_DIRECTION",
    MSG_SET_DIRECTION: "SET_DIRECTION",
    MSG_GET_VALUE: "GET_VALUE",
    MSG_SET_VALUE: "SET_VALUE",
    MSG_SET_IRQ_TYPE: "SET_IRQ_TYPE",
}
DIRECTIONS = {DIR_NONE: "none", DIR_OUT: "out", DIR_IN: "in"}
IRQ_NAMES = {
    IRQ_NONE: "none",
    IRQ_EDGE_RISING: "rising",
    IRQ_EDGE_FALLING: "falling",
    IRQ_EDGE_BOTH: "both edges",
    IRQ_LEVEL_HIGH: "level high",
    IRQ_LEVEL_LOW: "level low",
}


def line_names(ngpio: int) -> bytes:
    """GPIO0..GPIO{n-1}, each NUL-terminated, as GET_NAMES returns them."""
    return b"".join(f"GPIO{i}".encode() + b"\0" for i in range(ngpio))


@dataclass
class VirtioGpio:
    board: GpioBoard
    clock: Clock
    device_id: int = DEVICE_ID
    device_features: int = F_IRQ
    num_queues: int = 2
    irq_type: dict[int, int] = field(default_factory=dict)
    queued: dict[int, Chain] = field(default_factory=dict)  # the one event buffer each line may have with the device
    latched: set[int] = field(default_factory=set)
    last_level: dict[int, int] = field(default_factory=dict)
    to_return: list[tuple[int, int]] = field(default_factory=list)  # event buffers to hand back at the next look
    completed: int = 0
    failed: int = 0
    interrupts: int = 0
    trace: TextIO | None = None
    events: EventLog | None = None

    @property
    def config(self) -> bytes:
        return CONFIG.pack(self.board.ngpio, len(line_names(self.board.ngpio)))

    def reset(self) -> None:
        """The front end stopped the queues: buffers in flight are gone with them."""
        self.irq_type.clear()
        self.queued.clear()
        self.latched.clear()
        self.last_level.clear()
        self.to_return.clear()

    # --- the server's single-queue contract, kept for the request queue -----------------------------------------
    def kick(self, ring: DeviceRing) -> list[tuple[int, int]]:
        return self.kick_queue(0, ring)

    def poll(self) -> list[tuple[int, int]]:
        return self.poll_queue(0)

    def next_deadline(self) -> float | None:
        if not self.irq_type:
            return None
        return self.board.next_change()

    # --- both queues ------------------------------------------------------------------------------------------------
    def kick_queue(self, idx: int, ring: DeviceRing) -> list[tuple[int, int]]:
        done: list[tuple[int, int]] = []
        while (chain := ring.pop()) is not None:
            done.append(self._request(chain) if idx == 0 else self._event_buffer(chain))
        done = [d for d in done if d[0] >= 0]
        if idx == 1:
            done += self.poll_queue(1)
        return done

    def poll_queue(self, idx: int) -> list[tuple[int, int]]:
        if idx != 1:
            return []
        self._scan()
        out, self.to_return = self.to_return, []
        return out

    # --- requests ---------------------------------------------------------------------------------------------------
    def _request(self, chain: Chain) -> tuple[int, int]:
        raw = chain.read_all()
        room = chain.writable_len
        if room < 2 or len(raw) < REQUEST.size:
            self.failed += 1
            return (chain.head, chain.write_all(bytes([STATUS_ERR]))) if room else (chain.head, 0)
        kind, gpio, value = REQUEST.unpack_from(raw)
        status, out = self._run(kind, gpio, value, room - 1)
        if status == STATUS_OK:
            self.completed += 1
        else:
            self.failed += 1
        self._trace(kind, gpio, value, status, out)
        body = bytes([status]) + out
        body += bytes(max(0, room - len(body)))
        return chain.head, chain.write_all(body[:room])

    def _run(self, kind: int, gpio: int, value: int, room: int) -> tuple[int, bytes]:
        b = self.board
        if kind == MSG_GET_NAMES:
            names = line_names(b.ngpio)
            return (STATUS_OK, names) if room >= len(names) else (STATUS_ERR, b"")
        if not 0 <= gpio < b.ngpio:
            return STATUS_ERR, b"\0"
        line = b.lines[gpio]
        if kind == MSG_GET_DIRECTION:
            return STATUS_OK, bytes([line.direction])
        if kind == MSG_SET_DIRECTION:
            if value not in DIRECTIONS:
                return STATUS_ERR, b"\0"
            b.set_direction(gpio, value)
            if gpio in self.irq_type:
                self.last_level[gpio] = b.level(gpio)
            return STATUS_OK, b"\0"
        if kind == MSG_GET_VALUE:
            if line.direction == DIR_NONE:
                return STATUS_ERR, b"\0"
            return STATUS_OK, bytes([b.level(gpio)])
        if kind == MSG_SET_VALUE:
            if value not in (0, 1):
                return STATUS_ERR, b"\0"
            b.set_output(gpio, value)  # stored on an input too: a driver may set the level before the direction
            return STATUS_OK, b"\0"
        if kind == MSG_SET_IRQ_TYPE:
            if value not in IRQ_TYPES or line.direction == DIR_OUT:
                return STATUS_ERR, b"\0"
            if value == IRQ_NONE:
                self.irq_type.pop(gpio, None)
                self.latched.discard(gpio)
                chain = self.queued.pop(gpio, None)
                if chain is not None:
                    self.to_return.append((chain.head, chain.write_all(bytes([IRQ_STATUS_INVALID]))))
            else:
                self.irq_type[gpio] = value
                self.latched.discard(gpio)
                self.last_level[gpio] = b.level(gpio)
            return STATUS_OK, b"\0"
        return STATUS_ERR, b"\0"

    # --- interrupts -------------------------------------------------------------------------------------------------
    def _event_buffer(self, chain: Chain) -> tuple[int, int]:
        raw = chain.read_all()
        if chain.writable_len < 1:
            return chain.head, 0
        if len(raw) < IRQ_REQUEST.size:
            return chain.head, chain.write_all(bytes([IRQ_STATUS_INVALID]))
        (gpio,) = IRQ_REQUEST.unpack_from(raw)
        if gpio not in self.irq_type or gpio in self.queued:
            return chain.head, chain.write_all(bytes([IRQ_STATUS_INVALID]))
        self.queued[gpio] = chain
        return -1, 0  # held until the interrupt fires

    def _scan(self) -> None:
        """Compare every interrupt line with its last level, latch the edges, and fire what can fire."""
        for gpio, kind in sorted(self.irq_type.items()):
            level = self.board.level(gpio)
            before = self.last_level.get(gpio, level)
            self.last_level[gpio] = level
            rose, fell = before == 0 and level == 1, before == 1 and level == 0
            if (rose and kind & IRQ_EDGE_RISING) or (fell and kind & IRQ_EDGE_FALLING):
                self.latched.add(gpio)
            level_due = (kind & IRQ_LEVEL_HIGH and level == 1) or (kind & IRQ_LEVEL_LOW and level == 0)
            if gpio in self.queued and (gpio in self.latched or level_due):
                chain = self.queued.pop(gpio)
                self.latched.discard(gpio)
                self.interrupts += 1
                self.to_return.append((chain.head, chain.write_all(bytes([IRQ_STATUS_VALID]))))
                if self.events is not None:
                    self.events.emit(
                        {"type": "gpio", "what": f"GPIO{gpio} interrupt ({IRQ_NAMES[kind]}), level {level}"}
                    )

    def _trace(self, kind: int, gpio: int, value: int, status: int, out: bytes) -> None:
        name = NAMES.get(kind, f"type {kind:#x}")
        if kind == MSG_SET_DIRECTION:
            what = f"GPIO{gpio} {name} {DIRECTIONS.get(value, value)}"
        elif kind == MSG_SET_IRQ_TYPE:
            what = f"GPIO{gpio} {name} {IRQ_NAMES.get(value, value)}"
        elif kind == MSG_SET_VALUE:
            what = f"GPIO{gpio} {name} {value}"
        elif kind in (MSG_GET_VALUE, MSG_GET_DIRECTION):
            what = f"GPIO{gpio} {name} = {out[0] if out else '?'}"
        else:
            what = name
        if status != STATUS_OK:
            what += " refused"
        if self.trace is not None:
            print("gpio " + what, file=self.trace, flush=True)
        if self.events is not None and kind in (MSG_SET_DIRECTION, MSG_SET_VALUE, MSG_SET_IRQ_TYPE):
            self.events.emit({"type": "gpio", "what": what, "ok": status == STATUS_OK})
