# Results

Every figure here comes from a command in this repository. The guest ran in **QEMU 11.1.3 under software emulation
(QEMU, TCG)** inside WSL2 on Windows, with no KVM. Patchbay claims outcomes only (completed, failed, timed out,
recovered, counts), not timing.

## Kill tests

| Test | Command | Result |
|---|---|---|
| Does QNX already ship virtio I2C or SPI? | `qnxsoftwarecenter_clt -list`, then the `provides` lists in the software center's package metadata (`packages.json` in its server cache) | What the metadata lists for `com.qnx.qnx800.target.driver.virtio` (all versions): the binaries `devb_virtio`, `devc_virtio` and `startup_armv8_fm`. No package in the metadata lists an I2C, SPI or GPIO virtio driver. The listing comes from the package metadata. No public QNX port of a virtio I2C, SPI or GPIO driver was found. |
| Can a QNX guest do one I2C transaction against a simulated chip on this PC? | `scripts/run_guest.sh start`, then `imu-bno055` in the guest | Yes: `BNO055 Chip ID: 0xA0` through `i2c-virtio` and `/dev/i2c1` (QEMU, TCG). |

## The guest sees the three controllers

[`results/guest_devices.txt`](results/guest_devices.txt): PCI `1af4:1062` (virtio I2C, device ID 34), `1af4:106d`
(virtio SPI, device ID 45) and `1af4:1069` (virtio GPIO, device ID 41); `/dev/i2c1`, `/dev/io-spi/spi0/dev0` and
`dev1`, `/dev/gpio/msg`; `i2c-virtio`, `spi-virtio` and `gpio-virtio` running.

## QNX's samples, unmodified

Built from [qnx/Raspberry-Pi-Hardware-Component-Samples](https://github.com/qnx/Raspberry-Pi-Hardware-Component-Samples)
at `fb1f9df` by `scripts/build_samples.sh`, which refuses a modified tree. Output recorded by `scripts/evidence.sh 8`
(8 seconds each, QEMU, TCG, run of 7 Nov 2026 03:44):

| Sample | Device | Output | First lines |
|---|---|---|---|
| `imu-bno055` | `/dev/i2c1`, BNO055 at 0x28 | [457 lines](results/sample_imu-bno055.txt) | `BNO055 Chip ID: 0xA0`, calibration reaches `SYS=3, GYR=3, ACC=3, MAG=3`, then Euler, quaternion, accelerometer, gravity, gyroscope and magnetometer readings |
| `temp-humidity-sht3x` | `/dev/i2c1`, SHT3x at 0x44 | [16 lines](results/sample_temp-humidity-sht3x.txt) | `Temp:` about 22.6 °C, `Humidity:` about 45.5 % |
| `mcp-3008-joystick` | `/dev/io-spi/spi0/dev0`, MCP3008 on chip select 0 | [78 lines](results/sample_mcp-3008-joystick.txt) | `Joystick X:` and `Y:` codes from 0 to 1023 |

The back end's view of the same bus: [`results/backend_trace_tail.txt`](results/backend_trace_tail.txt), for example
`spi  cs0 tx 018000 rx3 ok 000262` (the sample's start bit, channel 0, and the 10-bit answer).

## 24 of QNX's sample programs, unmodified

`scripts/build_samples.sh` builds every program in
[qnx/Raspberry-Pi-Hardware-Component-Samples](https://github.com/qnx/Raspberry-Pi-Hardware-Component-Samples) at
`4d3db29` that talks I2C or SPI, and every GPIO program that works with levels and edges, and refuses a modified
tree. `python3 scripts/samples.py` wires the bench as each sample's README wires the board (it moves the SPI cord
for the MAX7219 sample, and wires each GPIO sample's circuit to the header), runs the program in the guest, reads
what the chips and parts show through the back end's control socket, and writes one file per program to
[`results/samples/`](results/samples/summary.md): the program's output, the bench's state and the bus transactions
the back end decoded. Run of 15 Dec 2026 (QEMU, TCG).

| Program | Bus | What shows it ran |
|---|---|---|
| [`imu-bno055`](results/samples/imu-bno055.txt) | I2C, BNO055 0x28 | `BNO055 Chip ID: 0xA0`, calibration, then orientation readings |
| [`temp-humidity-sht3x`](results/samples/temp-humidity-sht3x.txt) | I2C, SHT3x 0x44 | `Temp: 22.63°C, Humidity: 45.59%` |
| [`imu-icm-20948`](results/samples/imu-icm-20948.txt) | I2C, ICM-20948 0x69 | `WHO_AM_I` check, calibration, then accelerometer and gyroscope lines |
| [`lcd-1602`](results/samples/lcd-1602.txt) | I2C, PCF8574 0x27 and HD44780 | the display reads `Hello, world!` on line 1 with the `C on QNX!` marquee on line 2 |
| [`light-sensor-bh-1750`](results/samples/light-sensor-bh-1750.txt) | I2C, BH1750 0x23 | `lux: 368` |
| [`sn3218a-rgb-led`](results/samples/sn3218a-rgb-led.txt) | I2C, SN3218A 0x54 | `SN3218 initialization complete.`, then the colour cycle latched into the outputs |
| [`pca9685-servo-controller`](results/samples/pca9685-servo-controller.txt) | I2C, PCA9685 0x40 | `-f 50 0 0 307`: PRE_SCALE 121 (50.0 Hz), LED0 off at 307 (1.50 ms) |
| [`adafruit-dc-motor-test`](results/samples/adafruit-dc-motor-test.txt) | I2C, PCA9685 0x60 | `Spinning forwards`, `Spinning backwards`, `Releasing motor` |
| [`adafruit-stepper-test`](results/samples/adafruit-stepper-test.txt) | I2C, PCA9685 0x60 | 1622 transactions: 200 full steps forward and 200 back on the coil channels |
| [`pcf8591-10kpot`](results/samples/pcf8591-10kpot.txt) | I2C, PCF8591 0x48 | `New 10K POT value:` following the potentiometer |
| [`pcf8591-10kpot-led-control`](results/samples/pcf8591-10kpot-led-control.txt) | I2C, PCF8591 0x48 | `Outputting value to DAC`, and the DAC holds the value |
| [`pcf8591-ggboard`](results/samples/pcf8591-ggboard.txt) | I2C, PCF8591 0x48 | photoresistor, thermistor and potentiometer values on every pass |
| [`mcp-3008-joystick`](results/samples/mcp-3008-joystick.txt) | SPI cs0, MCP3008 | `Joystick X:` and `Y:` codes |
| [`led-max7219-matrix-8x8`](results/samples/led-max7219-matrix-8x8.txt) | SPI cs0, MAX7219 | each of the 8 rows lit, then cleared |
| [`joystick-matrix-game`](results/samples/joystick-matrix-game.txt) | SPI cs0 MCP3008, cs1 MAX7219 | the player and the food on the 8x8 matrix, moving with the stick |
| [`led-blink`](results/samples/led-blink.txt) | GPIO16 | the LED changed 9 times |
| [`led-rgb`](results/samples/led-rgb.txt) | GPIO17, 22, 27 | the colour cycle, 12 changes |
| [`7-segment-display`](results/samples/7-segment-display.txt) | GPIO, 8 segments | the digit counts up (`6` when read) |
| [`4-digit-7-segment-display`](results/samples/4-digit-7-segment-display.txt) | GPIO, 8 segments and 4 digits | the multiplexed display reads `0036` |
| [`keypad-numeric`](results/samples/keypad-numeric.txt) | GPIO, 4x4 matrix | `Key Pressed:` for 15 keys |
| [`pir-sensor`](results/samples/pir-sensor.txt) | GPIO21 in, GPIO20 out | `Motion Detected!!!` while the sensor is high, and the LED with it |
| [`led-button`](results/samples/led-button.txt) | GPIO20 edges, GPIO16 out | the LED follows the button through 10 changes, on interrupts |
| [`electromagnet-relay`](results/samples/electromagnet-relay.txt) | GPIO19 edges, GPIO17 out | `Magnet activated`, `Magnet deactivated`, on interrupts |
| [`rotary-encoder`](results/samples/rotary-encoder.txt) | GPIO17, 18, 27 edges | `Rotated to 1`, `2`, `3`, `Button Pressed`, on interrupts |

Display programs print nothing; the bench's state is their output.

## The GPIO driver

`gpio-virtio` is a QNX resource manager at `/dev/gpio/msg` that speaks the Raspberry Pi GPIO resource manager's
message interface (`_IO_MSG`, `RPI_GPIO_IOMGR`), so the samples' `rpi_gpio` library talks to it unchanged. Each
select, write and read becomes a request on the virtio GPIO request queue. `ADD_EVENT` sets the line's interrupt type
and gives the device one buffer for that line on the event queue; when the device returns it, the driver delivers the
client's own registered pulse with `MsgDeliverEvent()` and gives the buffer back, which unmasks the line. The three
programs that wait for edges (`led-button`, `electromagnet-relay` and `rotary-encoder`) ran on those interrupts in
the run above. PWM has no virtio GPIO form, so `PWM_SETUP` is refused with `ENOTSUP`.

The driver's pure part, [`driver/core/pb_gpio.c`](../driver/core/pb_gpio.c) (request layout, the mapping of function
selects and detect masks), has its own C unit tests; the back end's device has 19 tests through a real split ring:
request errors, edges latched while a line is masked, level interrupts that fire again on each new buffer, and the
buffer returned invalid when the type is set to none.

## Two defects in QNX's samples, found while modelling their chips

- **`imu-icm20948` reads every acceleration and rotation at twice its size.** The sample comments "Set accelerometer
  to ±4g" and writes `ACCEL_CONFIG = 0x01`, and writes `GYRO_CONFIG_1 = 0x01` for ±500 dps, then converts with
  8192 LSB/g and 65.5 LSB/dps. In the ICM-20948, bit 0 of both registers is FCHOICE and the full-scale select is bits
  2:1, and 0x01 is ACCEL_CONFIG's reset value: the chip stays at ±2 g and ±250 dps. On a level board the sample
  printed a gravity offset of `Z=+19.606 m/s^2`
  ([output](results/samples/imu-icm-20948.txt)). Writing 0x03 to both registers gives the ranges the comments name: on the
  same bench the fixed program printed `Z= +9.806 m/s^2` ([output](results/upstream/imu-icm-20948-fixed.txt)).
- **`rotary-encoder` counts turns in one direction only.** It asks for falling edges on CLK and DT and counts a step
  when CLK reads low after it last read high, updating that last reading only when an event arrives. In the direction
  where CLK leads, CLK has always fallen by the time an event arrives, so it never reads high again and those turns
  are not counted. In the run, three turns one way printed `Rotated to 1`, `2`, `3`, and three turns back printed
  nothing ([output](results/samples/rotary-encoder.txt)). Asking for both edges on CLK lets it see CLK return high:
  with the same knob schedule the fixed program printed `Rotated to 1`, `2`, `3`, `2`, `1`, `0`
  ([fixed](results/upstream/rotary-encoder-fixed.txt), [unmodified](results/upstream/rotary-encoder-unmodified.txt)).

Both fixes are one patch on the pinned commit, 8 lines changed:
[`results/upstream/0001-icm20948-full-scale-rotary-encoder-both-directions.patch`](results/upstream/0001-icm20948-full-scale-rotary-encoder-both-directions.patch).

## Fault matrix

`python3 scripts/fault_matrix.py` (run by `scripts/evidence.sh`) → [`results/fault_matrix.md`](results/fault_matrix.md).
**16 of 16 rows as expected** (run of 7 Nov 2026, 04:25, after the fault-target and clock-stretch changes). For each of the 15 fault rows, the driver process was still running afterwards and the next transfer after clearing the fault succeeded; the 16th row is the stopped guest described below.

| Fault | Outcome at the client |
|---|---|
| I2C NAK for one transfer | that `devctl()` returns EIO, the next one EOK |
| I2C chip unplugged (0x28) | EIO at 0x28; the SHT3x at 0x44 still answers |
| I2C corrupted byte | EOK with one bit flipped (`a2` instead of `a0`); the next read is clean |
| I2C stuck bus, or a 2000 ms delay | EIO after the 1000 ms deadline; the driver resets the device and goes on |
| I2C 300 ms delay | EOK |
| I2C / SPI controller error | EIO |
| SPI chip unplugged | EOK with `000000`: SPI has no acknowledge, so a missing chip reads as zeros |
| SPI corrupted byte | EOK with one bit flipped against a reading taken with simulated time frozen |
| SPI stuck | ETIMEDOUT after the deadline, device reset |
| SPI 16-bit words, or a clock above `max_freq_hz` | `DCMD_SPI_SET_CONFIG` returns EINVAL |

**The last row: the back end process stopped.** The outcome is a stopped guest. With the back end killed, QEMU 11.1.3
was still running right after the kill, and exited once the first I2C transfer used the device: the ssh session
closed and QEMU was gone within the check's 30 seconds (the row's observed column in
[results/fault_matrix.md](results/fault_matrix.md)). That
is how QEMU handles a vhost-user device whose back end goes away. "A device that disappears" is covered by the
per-chip unplug rows and by the stuck rows (a controller that stops answering).
### QEMU 11.1.3 aborts when a vhost-user back end reconnects (reproduction)

Making QEMU listen and the back end connect, so that a restarted back end could connect again, was tried and fails.
Recorded here, not reported upstream.

```bash
# QEMU 11.1.3 built by scripts/build_qemu.sh; Patchbay's back end from this repository
R=$(mktemp -d)
PYTHONPATH=. python3.12 -m patchbay serve --connect --i2c $R/i2c.sock --control $R/c1.sock &   # back end 1
~/Patchbay-work/qemu/bin/qemu-system-x86_64 -accel tcg -machine pc,memory-backend=mem -m 256M \
  -object memory-backend-memfd,id=mem,size=256M,share=on \
  -chardev socket,id=vi2c,path=$R/i2c.sock,server=on,wait=on -device vhost-user-i2c-pci,chardev=vi2c \
  -display none -vga none -nodefaults -S -monitor none &
sleep 6; kill %1; sleep 1                                                                    # back end 1 goes away
PYTHONPATH=. python3.12 -m patchbay serve --connect --i2c $R/i2c.sock --control $R/c2.sock &   # back end 2 connects
```

QEMU prints `Failed to set msg fds.` then
`../system/memory.c:2546: memory_region_del_eventfd: Assertion 'i != mr->ioeventfd_nb' failed.` and dumps core.
The same QEMU with `reconnect-ms=500` on a client-mode chardev fails earlier, at start-up:
`vhost_backend_init failed: Protocol error`, before the back end receives any message.

## A lost interrupt, found by the fault matrix: root cause and fix

The first run of the matrix showed SPI transfers that returned EOK but only after they had waited for their 1000 ms
deadline. An interim fix re-read the used ring every 10 ms; it hid the problem, so it was replaced by the cause:

- With `PB_TRACE=1`, both drivers printed what the PCI server and the device's configuration space say about the
  interrupt. `i2c-virtio` (slot 2): `PCI server irq 10; config space interrupt line 10, pin 1`. `spi-virtio` (slot 3):
  `PCI server irq 10; config space interrupt line 11, pin 1`.
- With the re-check off (`PB_RECHECK_MS=0`), `pbprobe spi-xchg 0 0 018000 3` on an idle bus waited for its deadline
  every time. Run while `pbprobe` loaded the I2C bus at the same time, the same transfers completed without reaching
  the deadline: the SPI driver was only woken by the I2C controller's interrupts on IRQ 10. Its own interrupt went to
  IRQ 11, where nothing was attached.
- So the PCI server reported IRQ 10 for a device the firmware had routed to IRQ 11. `pb_vpci.c` (`start_irq()`) now
  attaches to the Interrupt Line register's value when it differs from the PCI server's on x86, and says so on the
  console. The periodic re-check is off by default; a transfer still re-reads the used ring at its deadline, so a lost
  interrupt costs one deadline, never a hang.
- After the fix, with no re-check, `pbprobe spi-xchg` on an idle bus completes on the SPI controller's own interrupt
  without reaching its deadline, and so does the I2C read next to it. The raw output is
  [`results/irq_check.txt`](results/irq_check.txt), labelled as QEMU, TCG, guest clock, diagnostic only. In the matrix,
  the transfer after each cleared fault returns EOK ("Next transfer after clearing" column).
## The patch panel's recorded session

[`patchbay/recordings/session.jsonl.gz`](../patchbay/recordings/session.jsonl.gz) was recorded on 7 Nov 2026 at
03:48 by `scripts/record_session.py`, against a guest started by `scripts/run_guest.sh start` (QNX 8.0 x86_64 in QEMU
11.1.3, TCG). 50 seconds: QNX's three samples running unmodified, while the script pulled the BNO055's cord, made the
SHT3x refuse three transfers, corrupted SHT3x and MCP3008 readings, held the I2C bus stuck for 4 seconds and delayed
two SPI answers by 1500 ms. It holds 3,049 I2C and 938 SPI transactions, 4,205 lines of sample output, 9 faults or
clears and 9 captions. `python -m patchbay panel --recorded` replays it; `tests/unit/test_panel.py` checks its
contents.

The first recording, a few minutes earlier, showed the SHT3x and joystick output arriving in a few large blocks: run
over ssh without a terminal, the samples' `printf` output is block-buffered. The samples now run on a guest terminal
(`ssh -tt`, `scripts/run_guest.sh ssh-tty`), so each line arrives as it is printed.

Seen in the recording: when its reads fail, `imu-bno055` prints `error with devctl: Input/output error` and then
values from buffers its read never filled (for example `Y=-40902509353289263805560000...`). The sample does not check
`bno055_read_vector()`'s return value. Patchbay does not change the sample; the panel shows what it prints.

## From a clean clone

`git clone` of this repository into a new folder, then `scripts/demo.sh all 6` from it (7 Nov 2026, 03:20, QNX SDP
8.0 in `~/qnx800`, QEMU 11.1.3 already built in `~/Patchbay-work/qemu`): it built the drivers, the upstream samples
and the image, booted the guest, and printed the output of all three samples (`Temp: 22.61°C, Humidity: 45.51%`,
`Joystick X:  705, Y:  867`, BNO055 readings) and the back end's trace. It exited with 0. Nothing in it had to be
fixed. The aarch64le build (`make -C driver ARCH=aarch64le`) produces `i2c-virtio`, `spi-virtio` and `pbprobe` as
`ELF 64-bit LSB pie executable, ARM aarch64`.

## Host tests

`scripts/host_tests.sh` (no QNX SDP, no guest, no network):

| Kind | Count | What |
|---|---|---|
| C unit | 21 tests, 129 checks | `driver/tests/test_core.c`: ring, I2C and SPI framing, GPIO mapping, under AddressSanitizer and UBSan |
| Python unit | 367 | device ring, vhost-user codec, the 10 chip models (each replaying its sample's own transfers), the GPIO parts and wirings, the virtio GPIO device, buses, faults, devices, decoder, panel API and replay |
| Cross | 13 | the driver's C core (host build, ctypes) against the back end's Python device in shared memory |
| Integration | 19 | the back end's vhost-user state machine over real sockets, memfd and eventfds, including headers and payloads that arrive in pieces; a panel fault button reaching the back end's control socket |
| Browser (e2e) | 5 | the panel in headless Chromium: axe-core WCAG 2.2 AA at 1440 and 390 px (0 violations), one column with readable rack labels at 390 px, recorded mode disables faults, a fault button from the keyboard |

Coverage of the back end (`patchbay/`, lines and branches): 89 %. Mutation check (`scripts/mutation_check.sh`):
9 deliberate bugs in the C core, 9 caught, with a control run of the unmodified core first.

One bug found by these tests is pinned by a regression test: the Python device read a `bits_per_word_mask` of 0 as
"no width supported" instead of "no limitation" (found by the C/Python agreement property test).

## Found while bringing the drivers up in the guest

- libpci's x86 module reads configuration space with port I/O and `cli`: without
  `ThreadCtl(_NTO_TCTL_IO_LEVEL, ...)` the driver faulted in `hw_io_rd` (core dump read with `ntox86_64-gdb`).
- io-spi frees `bus->funcs` at shutdown, takes the DMA path whenever `dma_xfer` is set, and needs the driver to call
  `spi_create_devs()`; io-spi also reads `base=0` and `irq=0` in `spi.conf` as missing.
- The PCI server reported IRQ 10 for the SPI controller in slot 3, whose Interrupt Line register said 11 (see the lost interrupt above).
- QEMU's `vhost-user-i2c-pci` and `vhost-user-spi-pci` give a 4-entry queue, so each request uses exactly two
  descriptors and a write-then-read transaction fits.
