"""Runs every QNX sample program Patchbay can host, unmodified, in a booted guest, and records what each one did.

    python3 scripts/samples.py [--out docs/results/samples] [--only NAME,...]

Needs a guest started with scripts/run_guest.sh start. For each program: wire the bench the way the sample's README
wires the board (move an SPI cord, or wire the sample's circuit to the GPIO header), start the program in the guest,
let it run, read what the chips and parts show through the back end's control socket while it runs, stop it, and
write one file with its output, the bench's state and the bus transactions the back end decoded during the run.
`summary.md` lists every program with the line that shows it worked.

The guest runs under software emulation (QEMU, TCG): the files record outcomes, not timing.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = [str(ROOT / "scripts" / "run_guest.sh")]
WORK = Path.home() / "Patchbay-work" / "run"


@dataclass
class Sample:
    name: str  # the binary in the guest
    folder: str  # the sample's folder upstream
    bus: str  # i2c, spi or gpio
    seconds: float
    shows: str  # the state key (bus/chip or part) whose value proves the run
    args: str = ""
    spi_cs0: str = "mcp3008"
    wiring: str = ""
    state_at: float = 0.0  # when to read the state, seconds after start (default: just before stopping)
    expect: list[str] = field(default_factory=list)  # words the program's output must contain


SAMPLES = [
    Sample("imu-bno055", "adafruit-imu-bno055", "i2c", 8, "BNO055@0x28", expect=["Chip ID: 0xA0"]),
    Sample("temp-humidity-sht3x", "temp-humidity-sht3x", "i2c", 6, "SHT3x@0x44", expect=["Temp"]),
    Sample("imu-icm-20948", "imu-icm20948", "i2c", 8, "ICM-20948@0x69", expect=["Accel"]),
    Sample("lcd-1602", "lcd-1602", "i2c", 30, "LCD1602@0x27", state_at=12),
    Sample("light-sensor-bh-1750", "light-sensor-bh-1750", "i2c", 5, "BH1750@0x23", expect=["lux"]),
    Sample("sn3218a-rgb-led", "sn3218a-rgb-led", "i2c", 8, "SN3218A@0x54", expect=["initialization complete"]),
    Sample(
        "pca9685-servo-controller",
        "pca9685-servo-controller",
        "i2c",
        4,
        "PCA9685@0x40",
        args="-f 50 0 0 307",
        state_at=0.0,
        expect=["Setting"],
    ),
    Sample(
        "adafruit-dc-motor-test",
        "adafruit-dc-stepper-hat",
        "i2c",
        12,
        "PCA9685@0x60",
        state_at=3,
        expect=["Spinning forwards"],
    ),
    Sample("adafruit-stepper-test", "adafruit-dc-stepper-hat", "i2c", 20, "PCA9685@0x60", state_at=2),
    Sample("pcf8591-10kpot", "pcf8591", "i2c", 5, "PCF8591@0x48", expect=["POT value"]),
    Sample("pcf8591-10kpot-led-control", "pcf8591", "i2c", 5, "PCF8591@0x48", expect=["Outputting value to DAC"]),
    Sample("pcf8591-ggboard", "pcf8591", "i2c", 5, "PCF8591@0x48", expect=["Photoresistor"]),
    Sample("mcp-3008-joystick", "mcp-3008-joystick", "spi", 6, "cs0 MCP3008", expect=["Joystick"]),
    Sample(
        "led-max7219-matrix-8x8", "led-max7219-matrix-8x8", "spi", 12, "cs0 MAX7219", spi_cs0="max7219", state_at=1.5
    ),
    Sample("joystick-matrix-game", "joystick-matrix-game", "spi", 20, "cs1 MAX7219"),
    Sample("led-blink", "led-blink", "gpio", 6, "gpio", wiring="led-blink"),
    Sample("led-rgb", "led-rgb-4-wire", "gpio", 8, "gpio", wiring="led-rgb-4-wire"),
    Sample("7-segment-display", "7-segment-display", "gpio", 8, "gpio", wiring="7-segment-display"),
    Sample(
        "4-digit-7-segment-display", "4-digit-7-segment-display", "gpio", 10, "gpio", wiring="4-digit-7-segment-display"
    ),
    Sample("keypad-numeric", "keypad-numeric", "gpio", 15, "gpio", wiring="keypad-numeric"),
    Sample("pir-sensor", "pir-sensor", "gpio", 15, "gpio", wiring="pir-sensor"),
    Sample("led-button", "led-button", "gpio", 15, "gpio", wiring="led-button"),
    Sample("electromagnet-relay", "eletromagnet-relay", "gpio", 15, "gpio", wiring="eletromagnet-relay"),
    Sample("rotary-encoder", "rotary-encoder", "gpio", 15, "gpio", wiring="rotary-encoder"),
]


def guest(cmd: str, timeout: float = 120) -> str:
    p = subprocess.run([*RUN, "ssh", cmd], capture_output=True, text=True, timeout=timeout)
    return (p.stdout + p.stderr).replace("\r", "")


def ctl(*args: str) -> dict[str, object]:
    p = subprocess.run([*RUN, "ctl", *args], capture_output=True, text=True, timeout=30)
    try:
        out: dict[str, object] = json.loads(p.stdout.strip().splitlines()[-1])
        return out
    except (IndexError, json.JSONDecodeError):
        return {"ok": False, "error": p.stdout + p.stderr}


def events_path() -> Path:
    return Path((WORK / "events.path").read_text().strip())


def pick(state: dict[str, object], s: Sample) -> object:
    bus = state.get(s.bus, {})
    if s.bus == "gpio":
        return bus
    assert isinstance(bus, dict)
    return bus.get(s.shows, {})


def run_one(s: Sample, out_dir: Path) -> tuple[bool, str]:
    if s.bus == "spi":
        ctl("patch", "0", s.spi_cs0)
    if s.wiring:
        ctl("wire", s.wiring)
    ev = events_path()
    start_line = len(ev.read_text(encoding="utf-8").splitlines()) if ev.exists() else 0
    # Over a terminal, so the program's stdout is line-buffered and every line it printed arrives before it stops.
    proc = subprocess.Popen(
        [*RUN, "ssh-tty", f"cd /tmp && {s.name} {s.args}".rstrip()],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )
    t0 = time.monotonic()
    when = s.state_at if s.state_at else max(s.seconds - 1.0, 0.5)
    time.sleep(max(when - (time.monotonic() - t0), 0.0))
    state = ctl("state").get("state", {})
    assert isinstance(state, dict)
    time.sleep(max(s.seconds - (time.monotonic() - t0), 0.0))
    guest(f"slay -f {s.name} >/dev/null 2>&1; sleep 1")
    try:
        raw, _ = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        raw, _ = proc.communicate()
    output = raw.decode("utf-8", errors="replace").replace("\r", "")
    lines = ev.read_text(encoding="utf-8").splitlines()[start_line:] if ev.exists() else []
    described = []
    for line in lines:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("what") and e.get("type") in (s.bus, "gpio" if s.bus == "gpio" else s.bus):
            described.append(str(e["what"]))
    shown = pick(state, s)
    ok = bool(output.strip()) or s.name in ("adafruit-stepper-test", "led-max7219-matrix-8x8", "joystick-matrix-game")
    ok = ok and all(w in output for w in s.expect) and bool(described)
    if s.bus == "spi":
        ctl("patch", "0", "mcp3008")
    text = [
        f"# {s.name}",
        "",
        f"QNX sample: qnx/Raspberry-Pi-Hardware-Component-Samples/{s.folder}, unmodified, at the pinned commit",
        f"Command in the guest: {s.name} {s.args}".rstrip(),
        f"Bench: {s.bus}"
        + (f", SPI chip select 0 patched to {s.spi_cs0}" if s.bus == "spi" else "")
        + (f", GPIO header wired for {s.wiring}" if s.wiring else ""),
        f"Ran for {s.seconds:g} s in QEMU (TCG); state read at {when:g} s",
        "",
        "## What the program printed",
        "",
        "```",
        output.strip()[:6000],
        "```",
        "",
        f"## What the bench showed ({s.shows})",
        "",
        "```json",
        json.dumps(shown, indent=1)[:6000],
        "```",
        "",
        f"## Bus transactions the back end decoded ({len(described)}; first and last 15)",
        "",
        "```",
        *(described[:15] + (["..."] if len(described) > 30 else []) + (described[-15:] if len(described) > 15 else [])),
        "```",
        "",
    ]
    (out_dir / f"{s.name}.txt").write_text("\n".join(text), encoding="utf-8")
    first = next((ln for ln in output.splitlines() if ln.strip()), "(no output)")
    return ok, first.strip()[:100]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "results" / "samples"))
    ap.add_argument("--only", help="comma-separated program names")
    a = ap.parse_args()
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(a.only.split(",")) if a.only else None
    rows = []
    for s in SAMPLES:
        if wanted and s.name not in wanted:
            continue
        ok, first = run_one(s, out_dir)
        print(f"{s.name}: {'ok' if ok else 'CHECK'}: {first}", flush=True)
        rows.append((s, ok, first))
    if not wanted:
        md = ["| Program | Bus | Ran | First line it printed |", "|---|---|---|---|"]
        for s, ok, first in rows:
            md.append(f"| [`{s.name}`]({s.name}.txt) | {s.bus.upper()} | {'yes' if ok else 'check'} | `{first}` |")
        (out_dir / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
