#!/bin/bash
# Builds QNX's own sample programs, unmodified, from their upstream repository:
#   https://github.com/qnx/Raspberry-Pi-Hardware-Component-Samples (Apache-2.0), at the commit pinned below.
# Nothing from it is copied into this repository; the source is fetched into $PATCHBAY_WORK and built with its own
# Makefiles. The script checks that the working tree is clean, so what runs is exactly the upstream code.
#
#   scripts/build_samples.sh [ARCH]
set -euo pipefail
ARCH="${1:-x86_64}"
UPSTREAM=https://github.com/qnx/Raspberry-Pi-Hardware-Component-Samples.git
COMMIT=4d3db29046f3a732508f976bcb94970326838aba
WORK="${PATCHBAY_WORK:-$HOME/Patchbay-work}"
SRC="$WORK/rpi-samples"
OUT="$WORK/samples/$ARCH"
# shellcheck disable=SC1091
[ -n "${QNX_HOST:-}" ] || source "${QNX_SDP:-$HOME/qnx800}/qnxsdp-env.sh" >/dev/null
[ -d "$SRC/.git" ] || git clone -q "$UPSTREAM" "$SRC"
git -C "$SRC" fetch -q origin "$COMMIT" 2>/dev/null || true
git -C "$SRC" checkout -q "$COMMIT"
if [ -n "$(git -C "$SRC" status --porcelain --untracked-files=no)" ]; then
    echo "upstream samples have local changes; refusing to build them as 'unmodified'" >&2
    exit 1
fi
mkdir -p "$OUT"
# The helper libraries first, with no extra flags: the samples' sub-makes then find them up to date.
for lib in common/rpi_i2c common/rpi_spi common/rpi_gpio pca9685-servo-controller/c/lib adafruit-dc-stepper-hat/c/lib; do
    make -s -C "$SRC/$lib" PLATFORM="$ARCH" BUILD_PROFILE=release all >/dev/null
done
build() {  # dir artifact
    # "all" by name: in some of these Makefiles the first rule is a library, which would be the default goal.
    # LDFLAGS adds the helper libraries' directories for this ARCH: several Makefiles name aarch64le-debug ones.
    local libs="-L$SRC/common/rpi_i2c/build/$ARCH-release -L$SRC/common/rpi_spi/build/$ARCH-release"
    libs="$libs -L$SRC/common/rpi_gpio/build/$ARCH-release"
    # The relay sample's Makefile puts objects in build/<config>/src but makes only build/<config>: make both.
    mkdir -p "$SRC/$1/build/$ARCH-release/src"
    make -s -C "$SRC/$1" PLATFORM="$ARCH" BUILD_PROFILE=release LDFLAGS="$libs" all >/dev/null
    cp "$SRC/$1/build/$ARCH-release/$2" "$OUT/$2"
    echo "built $OUT/$2 from $1 at ${COMMIT:0:7}"
}
# Every program in the repository that talks I2C or SPI.
build adafruit-imu-bno055/c imu-bno055
build temp-humidity-sht3x/c temp-humidity-sht3x
build mcp-3008-joystick/c mcp-3008-joystick
build imu-icm20948/c imu-icm-20948
build lcd-1602/c lcd-1602
build light-sensor-bh-1750/c light-sensor-bh-1750
build sn3218a-rgb-led/c sn3218a-rgb-led
build pca9685-servo-controller/c/bin pca9685-servo-controller
build adafruit-dc-stepper-hat/c/motor adafruit-dc-motor-test
build adafruit-dc-stepper-hat/c/stepper adafruit-stepper-test
build pcf8591/pcf8591-10kpot/c pcf8591-10kpot
build pcf8591/pcf8591-10kpot-led-control/c pcf8591-10kpot-led-control
build pcf8591/pcf8591-ggboard/c pcf8591-ggboard
build led-max7219-matrix-8x8/c led-max7219-matrix-8x8
build joystick-matrix-game/c joystick-matrix-game
# The GPIO programs that use levels and edges (virtio GPIO carries no PWM).
build led-blink/c led-blink
build led-rgb-4-wire/c led-rgb
build 7-segment-display/c 7-segment-display
build 4-digit-7-segment-display/c 4-digit-7-segment-display
build keypad-numeric/c keypad-numeric
build pir-sensor/c pir-sensor
build led-button/c led-button
build eletromagnet-relay/c electromagnet-relay
build rotary-encoder/c rotary-encoder
