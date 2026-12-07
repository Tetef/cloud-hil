#!/bin/sh
# Cut VBUS on Pi 5 USB1 port 2 (Nucleo-N6 STLINK-V3 0483:3754 only).
# Needs root (sysfs disable). uhubctl cannot talk to this RP1 xHCI as the bench user,
# and the hub often has no USB port-power switching anyway.
set -eu
PORT=/sys/devices/platform/axi/1000120000.pcie/1f00200000.usb/xhci-hcd.0/usb1/1-0:1.0/usb1-port2/disable
if [ ! -e "$PORT" ]; then
  echo "n6-vbus: port sysfs missing: $PORT" >&2
  exit 2
fi
echo 1 > "$PORT"
sleep 2
echo 0 > "$PORT"
sleep 2
echo "n6-vbus: port2 cycled"
lsusb | grep 3754 || echo "n6-vbus: STLINK-V3 3754 not back yet"
