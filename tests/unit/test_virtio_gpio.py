"""The virtio GPIO device against the specification's request and event queues, through a real split ring."""

from __future__ import annotations

import io
import json
import struct
import weakref
from collections.abc import Callable

import pytest

from patchbay import gpio_board as gb
from patchbay import virtio_gpio as vg
from patchbay.clock import FakeClock
from patchbay.events import EventLog
from patchbay.vring import DeviceRing
from tests.ringkit import Arena, DriverRing

_RINGS: weakref.WeakKeyDictionary[DriverRing, DeviceRing] = weakref.WeakKeyDictionary()


def dev_ring(d: DriverRing) -> DeviceRing:
    """The device's view of a driver ring, made once and kept, as the server keeps it."""
    if d not in _RINGS:
        _RINGS[d] = d.device()
    return _RINGS[d]


class Wire:
    """A part for the tests: records what the guest drives on `out_pin` and drives `in_pin` from a list of
    (time, level) changes."""

    name = "wire"

    def __init__(self, out_pin: int, in_pin: int, changes: list[tuple[float, int]]) -> None:
        self.out_pin, self.in_pin, self.changes = out_pin, in_pin, changes
        self.seen: list[tuple[int, float]] = []

    def pins(self) -> tuple[int, ...]:
        return (self.out_pin, self.in_pin)

    def drive(self, pin: int, now: float, outputs: Callable[[int], int | None]) -> int | None:
        if pin != self.in_pin:
            return None
        level = None
        for t, v in self.changes:
            if t <= now:
                level = v
        return level

    def on_output(self, pin: int, level: int, now: float) -> None:
        self.seen.append((level, now))

    def next_change(self, now: float) -> float | None:
        later = [t for t, _ in self.changes if t > now]
        return min(later) if later else None

    def state(self) -> dict[str, object]:
        return {"seen": len(self.seen)}


def rig(
    changes: list[tuple[float, int]] | None = None,
) -> tuple[FakeClock, vg.VirtioGpio, Wire, Arena, DriverRing, DriverRing]:
    clock = FakeClock(100.0)
    board = gb.GpioBoard(clock)
    wire = Wire(16, 20, changes if changes is not None else [(101.0, 0), (102.0, 1)])
    board.parts = [wire]
    board.lines[20].idle = 1
    a = Arena()
    return clock, vg.VirtioGpio(board, clock), wire, a, DriverRing(a, size=8), DriverRing(a, size=8)


def req(kind: int, gpio: int = 0, value: int = 0) -> bytes:
    return struct.pack("<HHI", kind, gpio, value)


def ask(dev: vg.VirtioGpio, a: Arena, d: DriverRing, kind: int, gpio: int = 0, value: int = 0) -> tuple[int, int]:
    _, ins = d.add([req(kind, gpio, value)], [2])
    done = dev.kick_queue(0, dev_ring(d))
    assert len(done) == 1 and done[0][1] == 2
    status, val = a.read(ins[0], 2)
    return status, val


def test_config_names_28_lines_and_get_names_lists_them() -> None:
    _, dev, _, a, d, _ = rig()
    ngpio, size = struct.unpack("<H2xI", dev.config)
    assert ngpio == 28 and size == len(vg.line_names(28))
    _, ins = d.add([req(vg.MSG_GET_NAMES)], [1 + size])
    dev.kick_queue(0, dev_ring(d))
    reply = a.read(ins[0], 1 + size)
    assert reply[0] == vg.STATUS_OK
    assert reply[1:].split(b"\0")[:3] == [b"GPIO0", b"GPIO1", b"GPIO2"]
    _, ins = d.add([req(vg.MSG_GET_NAMES)], [8])  # too small for the names
    dev.kick_queue(0, dev_ring(d))
    assert a.read(ins[0], 1)[0] == vg.STATUS_ERR


def test_an_output_line_drives_the_part_and_reads_back_its_level() -> None:
    clock, dev, wire, a, d, _ = rig()
    assert ask(dev, a, d, vg.MSG_SET_VALUE, 16, 1) == (vg.STATUS_OK, 0)  # level first, as Linux sets it
    assert wire.seen == []
    assert ask(dev, a, d, vg.MSG_SET_DIRECTION, 16, gb.DIR_OUT)[0] == vg.STATUS_OK
    assert wire.seen == [(1, 100.0)]
    assert ask(dev, a, d, vg.MSG_GET_DIRECTION, 16) == (vg.STATUS_OK, gb.DIR_OUT)
    assert ask(dev, a, d, vg.MSG_GET_VALUE, 16) == (vg.STATUS_OK, 1)
    clock.advance(0.5)
    ask(dev, a, d, vg.MSG_SET_VALUE, 16, 0)
    assert wire.seen[-1] == (0, 100.5)
    assert dev.completed == 5 and dev.failed == 0


def test_an_input_line_reads_the_idle_level_then_what_the_part_drives() -> None:
    clock, dev, _, a, d, _ = rig()
    ask(dev, a, d, vg.MSG_SET_DIRECTION, 20, gb.DIR_IN)
    assert ask(dev, a, d, vg.MSG_GET_VALUE, 20) == (vg.STATUS_OK, 1)  # pull-up, nothing pressed yet
    clock.advance(1.0)
    assert ask(dev, a, d, vg.MSG_GET_VALUE, 20) == (vg.STATUS_OK, 0)
    clock.advance(1.0)
    assert ask(dev, a, d, vg.MSG_GET_VALUE, 20) == (vg.STATUS_OK, 1)


@pytest.mark.parametrize(
    ("kind", "gpio", "value"),
    [
        (vg.MSG_GET_VALUE, 28, 0),  # no such line
        (vg.MSG_SET_DIRECTION, 3, 7),  # no such direction
        (vg.MSG_SET_VALUE, 3, 2),  # not a level
        (vg.MSG_GET_VALUE, 3, 0),  # line not configured
        (vg.MSG_SET_IRQ_TYPE, 3, 5),  # not an interrupt type
        (0x00FF, 3, 0),  # unknown request
    ],
)
def test_requests_the_device_cannot_carry_out_answer_err(kind: int, gpio: int, value: int) -> None:
    _, dev, _, a, d, _ = rig()
    assert ask(dev, a, d, kind, gpio, value)[0] == vg.STATUS_ERR
    assert dev.failed == 1


def test_an_interrupt_type_on_an_output_line_is_refused() -> None:
    _, dev, _, a, d, _ = rig()
    ask(dev, a, d, vg.MSG_SET_DIRECTION, 16, gb.DIR_OUT)
    assert ask(dev, a, d, vg.MSG_SET_IRQ_TYPE, 16, vg.IRQ_EDGE_BOTH)[0] == vg.STATUS_ERR


def test_short_requests_get_an_error_status_or_nothing() -> None:
    _, dev, _, a, d, _ = rig()
    _, ins = d.add([b"\x04\x00"], [2])
    head = dev.kick_queue(0, dev_ring(d))
    assert head and a.read(ins[0], 1)[0] == vg.STATUS_ERR
    d.add([req(vg.MSG_GET_VALUE)], [1])  # no room for status and value: an error status still fits
    assert dev.kick_queue(0, dev_ring(d))[0][1] == 1


def arm(dev: vg.VirtioGpio, a: Arena, d: DriverRing, e: DriverRing, kind: int) -> int:
    ask(dev, a, d, vg.MSG_SET_DIRECTION, 20, gb.DIR_IN)
    assert ask(dev, a, d, vg.MSG_SET_IRQ_TYPE, 20, kind)[0] == vg.STATUS_OK
    _, ins = e.add([struct.pack("<H", 20)], [1])
    return ins[0]


def test_a_falling_edge_returns_the_lines_event_buffer_valid_at_the_time_it_happens() -> None:
    clock, dev, _, a, d, e = rig()
    status = arm(dev, a, d, e, vg.IRQ_EDGE_FALLING)
    ring = dev_ring(e)
    assert dev.kick_queue(1, ring) == []  # held: nothing happened yet
    assert dev.next_deadline() == 101.0
    clock.advance(1.0)
    done = dev.poll_queue(1)
    assert len(done) == 1 and a.read(status, 1)[0] == vg.IRQ_STATUS_VALID
    assert dev.interrupts == 1
    clock.advance(1.0)  # the rising edge: not asked for, and the line is masked anyway
    assert dev.poll_queue(1) == [] and dev.poll_queue(0) == []


def test_an_edge_while_the_line_is_masked_is_latched_until_the_next_buffer() -> None:
    clock, dev, _, a, d, e = rig()
    ask(dev, a, d, vg.MSG_SET_DIRECTION, 20, gb.DIR_IN)
    ask(dev, a, d, vg.MSG_SET_IRQ_TYPE, 20, vg.IRQ_EDGE_BOTH)
    clock.advance(1.0)
    assert dev.poll_queue(1) == []  # no buffer: the edge waits
    _, ins = e.add([struct.pack("<H", 20)], [1])
    done = dev.kick_queue(1, dev_ring(e))
    assert len(done) == 1 and a.read(ins[0], 1)[0] == vg.IRQ_STATUS_VALID


def test_a_level_interrupt_fires_again_on_each_new_buffer_while_the_level_holds() -> None:
    clock, dev, _, a, d, e = rig()
    arm(dev, a, d, e, vg.IRQ_LEVEL_HIGH)
    ring = dev_ring(e)
    assert len(dev.kick_queue(1, ring)) == 1  # the line idles high
    e.add([struct.pack("<H", 20)], [1])
    assert len(dev.kick_queue(1, ring)) == 1
    clock.advance(1.0)  # driven low
    e.add([struct.pack("<H", 20)], [1])
    assert dev.kick_queue(1, ring) == []


def test_type_none_returns_the_held_buffer_invalid_and_odd_buffers_come_back_invalid() -> None:
    _, dev, _, a, d, e = rig()
    status = arm(dev, a, d, e, vg.IRQ_EDGE_RISING)
    ring = dev_ring(e)
    assert dev.kick_queue(1, ring) == []
    _, second = e.add([struct.pack("<H", 20)], [1])  # a second buffer for the same line
    assert len(dev.kick_queue(1, ring)) == 1 and a.read(second[0], 1)[0] == vg.IRQ_STATUS_INVALID
    _, other = e.add([struct.pack("<H", 5)], [1])  # a line with no interrupt type
    assert len(dev.kick_queue(1, ring)) == 1 and a.read(other[0], 1)[0] == vg.IRQ_STATUS_INVALID
    _, short = e.add([b"\x05"], [1])
    assert len(dev.kick_queue(1, ring)) == 1 and a.read(short[0], 1)[0] == vg.IRQ_STATUS_INVALID
    e.add([struct.pack("<H", 20)], [])  # no room for a status
    assert dev.kick_queue(1, ring)[0][1] == 0
    ask(dev, a, d, vg.MSG_SET_IRQ_TYPE, 20, vg.IRQ_NONE)
    done = dev.poll_queue(1)
    assert len(done) == 1 and a.read(status, 1)[0] == vg.IRQ_STATUS_INVALID
    assert dev.next_deadline() is None


def test_reset_forgets_types_buffers_and_latches() -> None:
    clock, dev, _, a, d, e = rig()
    arm(dev, a, d, e, vg.IRQ_EDGE_BOTH)
    dev.kick_queue(1, dev_ring(e))
    dev.reset()
    assert dev.irq_type == {} and dev.queued == {} and dev.next_deadline() is None
    clock.advance(1.0)
    assert dev.poll_queue(1) == []


def test_the_single_queue_contract_serves_the_request_queue() -> None:
    _, dev, _, a, d, _ = rig()
    _, ins = d.add([req(vg.MSG_SET_DIRECTION, 20, gb.DIR_IN)], [2])
    assert len(dev.kick(dev_ring(d))) == 1 and dev.poll() == []
    assert a.read(ins[0], 1)[0] == vg.STATUS_OK


def test_trace_and_events_say_what_each_request_did() -> None:
    clock, dev, _, a, d, e = rig()
    dev.trace = io.StringIO()
    dev.events = EventLog(None, clock)
    arm(dev, a, d, e, vg.IRQ_EDGE_FALLING)
    dev.kick_queue(1, dev_ring(e))
    ask(dev, a, d, vg.MSG_GET_VALUE, 20)
    ask(dev, a, d, vg.MSG_SET_VALUE, 16, 1)
    ask(dev, a, d, vg.MSG_SET_VALUE, 16, 3)
    ask(dev, a, d, vg.MSG_GET_NAMES)
    clock.advance(1.0)
    dev.poll_queue(1)
    text = dev.trace.getvalue()
    assert "gpio GPIO20 SET_DIRECTION in" in text and "gpio GPIO20 SET_IRQ_TYPE falling" in text
    assert "gpio GPIO20 GET_VALUE = 1" in text and "gpio GPIO16 SET_VALUE 3 refused" in text
    described = [ev["what"] for ev in dev.events.memory]
    assert "GPIO20 interrupt (falling), level 0" in described
    assert "GPIO16 SET_VALUE 1" in described


def test_the_board_refuses_unknown_wirings_and_parts_off_the_header() -> None:
    clock = FakeClock()
    board = gb.GpioBoard(clock)
    with pytest.raises(ValueError, match="no wiring named"):
        board.wire("no-such-sample")
    gb.PROFILES["test-off-header"] = lambda c: [(Wire(30, 31, []), {})]
    try:
        with pytest.raises(ValueError, match="not on the header"):
            board.wire("test-off-header")
    finally:
        del gb.PROFILES["test-off-header"]
    gb.PROFILES["test-wire"] = lambda c: [(Wire(16, 20, [(5.0, 0)]), {20: 1})]
    try:
        board.wire("test-wire")
        board.set_direction(20, gb.DIR_IN)
        board.set_direction(16, gb.DIR_OUT)
        assert board.profile == "test-wire" and board.level(20) == 1 and board.next_change() == 5.0
        state = board.state()
        json.dumps(state)
        assert state["lines"] == {"16": {"dir": "out", "level": 0}, "20": {"dir": "in", "level": 1}}
    finally:
        del gb.PROFILES["test-wire"]
