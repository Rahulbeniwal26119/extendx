#!/bin/sh
# Build the macOS helpers (needs: Xcode Command Line Tools). Each is rebuilt only when its source changed.
set -e
cd "$(dirname "$0")"
target="$(uname -m)-apple-macos13.0"   # else the compilers may require a macOS newer than this one
if [ ! extendx-mac -nt extendx-mac.swift ] || [ ! extendx-mac -nt CGVirtualDisplay.h ]; then
    swiftc -O -swift-version 5 -target "$target" -import-objc-header CGVirtualDisplay.h extendx-mac.swift -o extendx-mac
    echo "built $(pwd)/extendx-mac"
fi
if [ ! extendx-usb -nt extendx-usb.c ]; then
    clang -O2 -Wall -Wextra -target "$target" -o extendx-usb extendx-usb.c -framework IOKit -framework CoreFoundation
    echo "built $(pwd)/extendx-usb"
fi
