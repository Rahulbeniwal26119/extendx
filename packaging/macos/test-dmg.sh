#!/bin/sh
# Test the read-only disk image with its own runtime, helpers and UI assets.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
image=${1:?usage: packaging/macos/test-dmg.sh path/to/ExtendX.dmg}
mount=$(mktemp -d "${TMPDIR:-/tmp}/extendx.XXXXXXXX")
trap 'rmdir "$mount"' EXIT
hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mount" "$image"
trap 'cd / && hdiutil detach -quiet "$mount" && rmdir "$mount"' EXIT
app="$mount/ExtendX.app"
res="$app/Contents/Resources"
test "$(readlink "$mount/Applications")" = /Applications
codesign --verify --deep --strict "$app"
test -x "$res/host/macos/extendx-mac"
test -x "$res/host/macos/extendx-usb"
test -f "$res/packaging/linux/extendx.svg"
cd "$mount"
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
"$res/runtime/bin/python3" -IB - "$res" "$root/host/test_macos.py" <<'PY'
from pathlib import Path
import plistlib
import runpy
import sys

resources = Path(sys.argv.pop(1)).resolve()
test = sys.argv.pop(1)
with (resources.parent / "Info.plist").open("rb") as f:
    assert "ExtendXRoot" not in plistlib.load(f)
sys.path.insert(0, str(resources / "host"))
import cryptography
import extendx_mac
import extendx_ui
import extendx_protocol

for module in (cryptography, extendx_mac, extendx_ui, extendx_protocol):
    assert Path(module.__file__).resolve().is_relative_to(resources), module
runpy.run_path(test, run_name="__main__")
PY
