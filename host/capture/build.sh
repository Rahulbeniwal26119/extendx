#!/bin/sh
# Build the native capture helper (needs: gcc, libpipewire-0.3-dev, libgstreamer1.0-dev,
# libgstreamer-plugins-base1.0-dev).
set -e
cd "$(dirname "$0")"
gcc -O2 -Wall -Wextra -o extendx-capture extendx-capture.c \
    $(pkg-config --cflags --libs libpipewire-0.3 gstreamer-1.0 gstreamer-app-1.0 gstreamer-video-1.0) -lpthread
echo "built $(pwd)/extendx-capture"
# USB accessory bridge (no extra libraries: plain usbfs ioctls)
gcc -O2 -Wall -Wextra -o ../usb/extendx-usb ../usb/extendx-usb.c -lpthread
echo "built $(cd ../usb && pwd)/extendx-usb"
