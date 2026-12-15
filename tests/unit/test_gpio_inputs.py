"""The five input samples of QNX's GPIO sample set, replayed through the board: what each sample reads, prints and
does while its parts run their schedules."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from patchbay import gpio_inputs
from patchbay.clock import FakeClock
from patchbay.gpio_board import DIR_IN, DIR_OUT, PROFILES, GpioBoard, Part

HIGH, LOW = 1, 0  # rpi_gpio_output(GPIO_HIGH / GPIO_LOW) reaches the board as level 1 / 0 (rpi_gpio.c)
START = 100.0  # the clock when a profile is wired

INPUT_SAMPLES = {
    "led-button": (20,),
    "eletromagnet-relay": (19,),
    "pir-sensor": (21,),
    "keypad-numeric": (12, 16, 20, 21),
    "rotary-encoder": (17, 18, 27),
}
OUTPUT_PINS = {
    "led-button": (16,),  # led-button/c/src/led-button.c: LED_GPIO_PIN
    "eletromagnet-relay": (17,),  # eletromagnet-relay/c/src/eletromagnet-relay.c: RELAY_GPIO_PIN
    "pir-sensor": (20,),  # pir-sensor/c/src/pir-sensor.c: GPIO_LED_PIN
    "keypad-numeric": (18, 23, 24, 25),  # keypad-numeric/c/src/keypad-numeric.c: ROW_PINS
}
BUTTON_PIN = 20  # led-button: GPIO_BUTTON
LED_PIN = 16
RELAY_BUTTON_PIN = 19  # eletromagnet-relay: BUTTON_GPIO_PIN
RELAY_PIN = 17
PIR_PIN, PIR_LED = 21, 20  # pir-sensor: GPIO_PIR_PIN, GPIO_LED_PIN
ROWS = (18, 23, 24, 25)  # keypad-numeric: ROW_PINS
COLS = (12, 16, 20, 21)  # keypad-numeric: COL_PINS
KEYS = ("123A", "456B", "789C", "*0#D")  # keypad-numeric: KEYS, row by row
CLK, DT, SW = 17, 18, 27  # rotary-encoder: CLK_GPIO, DT_GPIO, SW_GPIO


def wired(profile: str) -> tuple[FakeClock, GpioBoard]:
    clock = FakeClock(START)
    board = GpioBoard(clock)
    board.wire(profile)
    return clock, board


def configure(board: GpioBoard, profile: str) -> None:
    """The samples' init: inputs as inputs, and outputs as outputs at the low level they start at, so the keypad's rows
    are low for the scan and the LED and relay are off."""
    for pin in INPUT_SAMPLES[profile]:
        board.set_direction(pin, DIR_IN)
    for pin in OUTPUT_PINS.get(profile, ()):
        board.set_direction(pin, DIR_OUT)
        board.set_output(pin, LOW)


def _part[T](board: GpioBoard, name: str, kind: type[T]) -> T:
    part: Part = next(p for p in board.parts if p.name == name)
    assert isinstance(part, kind)
    return part


def usleep(clock: FakeClock, microseconds: int) -> None:
    clock.advance(microseconds / 1_000_000)


def changes(
    board: GpioBoard, clock: FakeClock, watch: tuple[int, ...], horizon: float
) -> Iterator[tuple[float, dict[int, int]]]:
    """Steps the clock from one board.next_change() to the next, up to horizon, and yields (time, the watched lines that
    changed with their new levels). Each step must change a watched line, steps must go forward, and one line's
    changes must be at least 20 ms apart: the spacing the device relies on."""
    last = {pin: board.level(pin) for pin in watch}
    previous = clock.now()
    last_change: dict[int, float] = {}
    while (when := board.next_change()) is not None and when <= horizon:
        assert when > previous, f"next_change went back to {when} from {previous}"
        previous = when
        clock.t = when
        now = {pin: board.level(pin) for pin in watch}
        moved = {pin: level for pin, level in now.items() if level != last[pin]}
        assert moved, f"next_change said {when - START:.6f} s but no watched line changed"
        for pin in moved:
            if pin in last_change:
                assert when - last_change[pin] >= 0.020, f"GPIO{pin} changed twice within 20 ms"
            last_change[pin] = when
        last = now
        yield when, moved


class LedButtonSample:
    """led-button's handler: a press turns the LED on and the release turns it off. While the LED is off an event
    within 100 ms of the last one is dropped."""

    def __init__(self) -> None:
        self.last = float("-inf")
        self.on = False

    def event(self, now: float) -> bool | None:
        if not self.on and now - self.last < 0.1:
            return None
        self.last = now
        self.on = not self.on
        return self.on


class RelaySample:
    """eletromagnet-relay's handler: an event 100 ms or more after the last one toggles the relay and prints."""

    def __init__(self) -> None:
        self.last = float("-inf")
        self.energised = False
        self.printed: list[str] = []

    def event(self, now: float) -> bool | None:
        if now - self.last < 0.1:
            return None
        self.last = now
        self.energised = not self.energised
        self.printed.append("Magnet activated" if self.energised else "Magnet deactivated")
        return self.energised


class RotarySample:
    """rotary-encoder's handler with its variables: the CLK level it last saw, the position, the last accepted press."""

    def __init__(self, board: GpioBoard) -> None:
        self.last_clk = board.level(CLK)  # read once at start-up
        self.position = 0
        self.last_press = float("-inf")
        self.printed: list[str] = []

    def event(self, board: GpioBoard, pin: int, now: float) -> None:
        if pin == SW:
            if now - self.last_press < 0.2:  # DEBOUNCE_THRESHOLD_NS
                return
            self.last_press = now
            self.printed.append("Button Pressed")
            return
        clk, dt = board.level(CLK), board.level(DT)
        if clk == LOW and self.last_clk == HIGH:
            self.position += -1 if dt == HIGH else 1
            self.printed.append(f"Rotated to {self.position}")
        self.last_clk = clk


def scan_keypad(board: GpioBoard, clock: FakeClock) -> str | None:
    """keypad-numeric's scan_keypad(): each row low in turn, 10 ms to settle, then the four columns. A key found low is
    waited out in 100 ms steps."""
    for r, row in enumerate(ROWS):
        board.set_output(row, LOW)
        usleep(clock, 10_000)
        for c, col in enumerate(COLS):
            if board.level(col) == LOW:
                while board.level(col) == LOW:
                    usleep(clock, 100_000)
                board.set_output(row, HIGH)
                return KEYS[r][c]
        board.set_output(row, HIGH)
    return None


def test_the_button_closes_for_a_few_hundred_milliseconds_every_three_seconds() -> None:
    clock, board = wired("led-button")
    configure(board, "led-button")
    assert board.level(BUTTON_PIN) == HIGH  # the pull-up holds the line high while nothing presses it
    closes = [
        (round(when - START, 6), moved[BUTTON_PIN]) for when, moved in changes(board, clock, (BUTTON_PIN,), START + 7.0)
    ]
    assert closes == [(1.0, LOW), (1.3, HIGH), (4.0, LOW), (4.3, HIGH), (7.0, LOW)]


def test_a_press_on_demand_is_the_next_change_the_board_reports_and_reads_low_while_held() -> None:
    clock, board = wired("led-button")
    configure(board, "led-button")
    button = _part(board, "button", gpio_inputs.Button)
    at = START + 0.2
    button.press(at)
    assert board.next_change() == at
    clock.t = at
    assert board.level(BUTTON_PIN) == LOW
    clock.t = at + 0.3
    assert board.level(BUTTON_PIN) == HIGH


def test_led_button_lights_the_led_while_the_button_is_held_and_clears_it_on_release() -> None:
    clock, board = wired("led-button")
    configure(board, "led-button")
    sample = LedButtonSample()
    led = _part(board, "led", gpio_inputs.IndicatorLed)
    lit: list[tuple[float, bool]] = []
    for when, _ in changes(board, clock, (BUTTON_PIN,), START + 7.5):
        on = sample.event(when)  # led-button reads its pin on every edge: press and release
        if on is not None:
            board.set_output(LED_PIN, HIGH if on else LOW)
        lit.append((round(when - START, 6), led.on))
    assert lit == [(1.0, True), (1.3, False), (4.0, True), (4.3, False), (7.0, True), (7.3, False)]
    assert led.transitions == 6


def test_relay_sample_energises_the_electromagnet_on_each_press_and_prints_both_edges() -> None:
    clock, board = wired("eletromagnet-relay")
    configure(board, "eletromagnet-relay")
    sample = RelaySample()
    coil = _part(board, "relay", gpio_inputs.RelayCoil)
    states: list[tuple[float, bool]] = []
    for when, _ in changes(board, clock, (RELAY_BUTTON_PIN,), START + 6.5):
        energised = sample.event(when)
        if energised is not None:
            board.set_output(RELAY_PIN, HIGH if energised else LOW)
        states.append((round(when - START, 6), coil.on))
    assert states == [(1.0, True), (1.3, False), (4.0, True), (4.3, False)]
    assert sample.printed == ["Magnet activated", "Magnet deactivated"] * 2


def test_pir_sensor_sample_prints_one_line_per_poll_and_lights_its_led_while_motion_is_seen() -> None:
    clock, board = wired("pir-sensor")
    configure(board, "pir-sensor")
    printed: list[str] = []
    for k in range(200):  # the sample's while (running) loop: a poll every 100 ms for 20 s, off the change instants
        clock.t = START + 0.05 + 0.1 * k
        if board.level(PIR_PIN) == HIGH:
            board.set_output(PIR_LED, HIGH)
            printed.append("Motion Detected!!!")
        else:
            board.set_output(PIR_LED, LOW)
            printed.append("No Motion")
    # motion is 3 to 7 s and 15 to 19 s after wiring: 40 polls in each, the rest "No Motion"
    assert printed.count("Motion Detected!!!") == 80
    assert printed.count("No Motion") == 120
    assert _part(board, "led", gpio_inputs.IndicatorLed).transitions == 4


def test_motion_on_demand_is_seen_at_once_and_ends_after_its_seconds() -> None:
    clock, board = wired("pir-sensor")
    configure(board, "pir-sensor")
    sensor = _part(board, "pir", gpio_inputs.Pir)
    sensor.motion(START + 0.5, 1.0)
    assert board.next_change() == START + 0.5
    clock.t = START + 0.6
    assert board.level(PIR_PIN) == HIGH
    clock.t = START + 1.5
    assert board.level(PIR_PIN) == LOW


def test_keypad_scan_loop_prints_each_key_of_the_sequence_once() -> None:
    clock, board = wired("keypad-numeric")
    for row in ROWS:  # init_gpio(): rows set as outputs and driven high
        board.set_direction(row, DIR_OUT)
        board.set_output(row, HIGH)
    for col in COLS:
        board.set_direction(col, DIR_IN)
    printed = ["Keypad ready. Press keys..."]
    # one pass of the 16-key sequence: the sequence starts again at 16.5 s, after this window
    while clock.now() < START + 16.0:  # the sample's while (1), with usleep(200000) after each scan
        key = scan_keypad(board, clock)
        if key is not None:
            printed.append(f"Key Pressed: {key}")
        usleep(clock, 200_000)
    assert printed == ["Keypad ready. Press keys..."] + [f"Key Pressed: {key}" for key in "123A456B789C*0#D"]


def test_keypad_columns_go_low_when_a_press_starts_and_high_when_it_ends() -> None:
    clock, board = wired("keypad-numeric")
    configure(board, "keypad-numeric")  # rows driven low, as the scan drives them
    seen = [
        (round(when - START, 6), col, level)
        for when, moved in changes(board, clock, COLS, START + 16.0)
        for col, level in sorted(moved.items())
    ]
    expected: list[tuple[float, int, int]] = []
    for index, key in enumerate("123A456B789C*0#D"):
        col = next(c for line in KEYS for c, k in enumerate(line) if k == key)
        expected.append((round(0.5 + index, 6), COLS[col], LOW))  # press starts: its column falls
        expected.append((round(0.8 + index, 6), COLS[col], HIGH))  # held 0.3 s: its column rises again
    assert seen == sorted(expected)


def test_press_key_on_demand_drops_its_column_while_its_row_is_low() -> None:
    clock, board = wired("keypad-numeric")
    configure(board, "keypad-numeric")
    keypad = _part(board, "keypad", gpio_inputs.Keypad)
    keypad.press_key("5", START + 0.2, hold=0.2)  # row 1, column 1: GPIO 16
    clock.t = START + 0.3
    assert board.level(16) == LOW
    assert keypad.state() == {"pressed": ["5"]}
    clock.t = START + 0.45  # the scheduled press of 1 starts at 0.5
    assert board.level(16) == HIGH
    assert keypad.state() == {"pressed": []}


def test_rotary_sample_prints_the_three_clockwise_detents_and_misses_the_counter_clockwise_ones_after_them() -> None:
    clock, board = wired("rotary-encoder")
    configure(board, "rotary-encoder")
    sample = RotarySample(board)
    for when, moved in changes(board, clock, (CLK, DT, SW), START + 16.0):
        for pin, level in sorted(moved.items()):
            if level == LOW:  # the sample asked for falling edges on CLK, DT and SW
                sample.event(board, pin, when)
    # decoded as the sample does: its CLK falls for counter-clockwise detents see CLK low at its last event, so the
    # three counter-clockwise detents of each cycle are not counted and the position climbs by three per cycle
    assert sample.printed == [
        "Rotated to 1",
        "Rotated to 2",
        "Rotated to 3",
        "Button Pressed",
        "Rotated to 4",
        "Rotated to 5",
        "Rotated to 6",
        "Button Pressed",
    ]
    assert sample.position == 6


def test_the_knob_is_back_at_zero_after_its_schedule_while_the_sample_reads_three() -> None:
    clock, board = wired("rotary-encoder")
    knob = _part(board, "rotary", gpio_inputs.RotaryEncoder)
    clock.t = START + 2.0
    assert knob.state() == {"position": 3, "pressed": False}
    clock.t = START + 7.0  # three detents counter-clockwise have come back, and the switch was released at 5.3 s
    assert knob.state() == {"position": 0, "pressed": False}


def test_a_turn_on_demand_starts_clear_of_the_schedule_and_moves_the_position() -> None:
    clock, board = wired("rotary-encoder")
    configure(board, "rotary-encoder")
    knob = _part(board, "rotary", gpio_inputs.RotaryEncoder)
    starts = knob.turn((1, 1), START + 0.9)  # the schedule's first detent is at 1.0 s: the turn waits for a clear slot
    assert starts == [pytest.approx(START + 2.05), pytest.approx(START + 2.3)]
    # three schedule detents and two turned ones, four phases each: 20 changes, each one a real change 20 ms apart
    assert len(list(changes(board, clock, (CLK, DT), START + 2.5))) == 20
    clock.t = START + 2.5
    assert knob.state() == {"position": 5, "pressed": False}  # three clockwise from the schedule, plus the two turned


def test_a_bare_button_drives_its_pin_only_while_pressed_and_reads_its_pull_otherwise() -> None:
    clock = FakeClock(0.0)
    button = gpio_inputs.Button("bench", 4, clock, active_low=False, pull=0, every=5.0, first=1.0, hold=0.5)
    assert button.drive(4, 0.5, lambda pin: None) is None  # not yet
    assert button.drive(4, 1.2, lambda pin: None) == 1
    assert button.drive(5, 1.2, lambda pin: None) is None  # another pin is not the button's
    assert button.next_change(0.0) == 1.0
    with pytest.raises(ValueError, match="a pull resistor holds the line at 0 or 1"):
        gpio_inputs.Button("bench", 4, clock, pull=2)


def test_bad_layouts_and_sequences_are_refused() -> None:
    clock = FakeClock(0.0)
    with pytest.raises(ValueError, match="four rows of four keys"):
        gpio_inputs.Keypad("keypad", (1, 2, 3, 4), (5, 6, 7, 8), clock, keys=("123", "456", "789", "*0#D"))
    with pytest.raises(ValueError, match="each once"):
        gpio_inputs.Keypad("keypad", (1, 2, 3, 4), (5, 6, 7, 8), clock, sequence="11")
    with pytest.raises(ValueError, match="clockwise"):
        gpio_inputs.RotaryEncoder("rotary", 17, 18, 27, clock).turn((2,), 0.0)


def test_the_five_input_samples_have_their_profiles() -> None:
    assert set(INPUT_SAMPLES) <= set(PROFILES)


@pytest.mark.parametrize("profile", tuple(INPUT_SAMPLES))
def test_every_scheduled_step_changes_a_line_and_the_steps_and_each_line_are_spaced_as_the_device_needs(
    profile: str,
) -> None:
    clock, board = wired(profile)
    configure(board, profile)
    steps = list(changes(board, clock, INPUT_SAMPLES[profile], START + 30.0))
    assert len(steps) >= 5


@pytest.mark.parametrize("profile", tuple(INPUT_SAMPLES))
def test_state_is_json_serialisable_while_the_parts_are_active(profile: str) -> None:
    clock, board = wired(profile)
    configure(board, profile)
    clock.t = START + 1.1
    assert json.loads(json.dumps(board.state()))["profile"] == profile
