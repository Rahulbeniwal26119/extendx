#!/bin/sh
# Build dist/extendx_<version>_<arch>.deb (no root needed).
# Needs: gcc, pkg-config, libpipewire-0.3-dev, libgstreamer1.0-dev, libgstreamer-plugins-base1.0-dev
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
VERSION=$(cat "$ROOT/VERSION")
ARCH=$(dpkg --print-architecture)
MAINTAINER="${EXTENDX_MAINTAINER:-Rahul Beniwal <rahulbeniwal18112002@gmail.com>}"
STAGE="$ROOT/build/deb/extendx"
OUT="$ROOT/dist/extendx_${VERSION}_${ARCH}.deb"

rm -rf "$STAGE"; mkdir -p "$ROOT/dist"
"$ROOT/host/capture/build.sh" >/dev/null

install -Dm755 "$ROOT/packaging/linux/extendx"          "$STAGE/usr/bin/extendx"
install -Dm644 "$ROOT/host/extendx_host.py"             "$STAGE/usr/lib/extendx/extendx_host.py"
install -Dm644 "$ROOT/host/extendx_protocol.py"         "$STAGE/usr/lib/extendx/extendx_protocol.py"
install -Dm644 "$ROOT/host/extendx_files.py"            "$STAGE/usr/lib/extendx/extendx_files.py"
install -Dm644 "$ROOT/host/extendx_app.py"              "$STAGE/usr/lib/extendx/extendx_app.py"
install -Dm644 "$ROOT/host/extendx_viewer.py"           "$STAGE/usr/lib/extendx/extendx_viewer.py"
install -Dm644 "$ROOT/VERSION"                          "$STAGE/usr/lib/extendx/VERSION"
install -Dm755 "$ROOT/host/capture/extendx-capture"     "$STAGE/usr/lib/extendx/capture/extendx-capture"
install -Dm755 "$ROOT/host/usb/extendx-usb"             "$STAGE/usr/lib/extendx/usb/extendx-usb"
install -Dm644 "$ROOT/packaging/linux/extendx.service"  "$STAGE/usr/lib/systemd/user/extendx.service"
install -Dm644 "$ROOT/packaging/linux/com.extendx.ExtendX.desktop" "$STAGE/usr/share/applications/com.extendx.ExtendX.desktop"
install -Dm644 "$ROOT/packaging/linux/extendx.svg"      "$STAGE/usr/share/icons/hicolor/scalable/apps/extendx.svg"
install -Dm644 "$ROOT/packaging/linux/70-extendx.rules" "$STAGE/usr/lib/udev/rules.d/70-extendx.rules"
EXT=extendx-windows@rahulbeniwal26119.github.io     # "Put Windows Back" GNOME Shell extension
for f in metadata.json extension.js; do
    install -Dm644 "$ROOT/packaging/gnome-shell/$EXT/$f" "$STAGE/usr/share/gnome-shell/extensions/$EXT/$f"
done
install -Dm644 "$ROOT/README.md"                        "$STAGE/usr/share/doc/extendx/README.md"
cat > "$STAGE/usr/share/doc/extendx/copyright" <<'COPYRIGHT'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: ExtendX

Files: *
Copyright: 2026 ExtendX contributors
License: GPL-3+
 On Debian systems, the full text of the GNU General Public License version 3
 can be found in /usr/share/common-licenses/GPL-3.
COPYRIGHT
strip --strip-unneeded "$STAGE/usr/lib/extendx/capture/extendx-capture" "$STAGE/usr/lib/extendx/usb/extendx-usb"

SIZE=$(du -sk "$STAGE/usr" | cut -f1)
mkdir -p "$STAGE/DEBIAN"
cat > "$STAGE/DEBIAN/control" <<CONTROL
Package: extendx
Version: $VERSION
Architecture: $ARCH
Maintainer: $MAINTAINER
Installed-Size: $SIZE
Section: utils
Priority: optional
Depends: libc6 (>= 2.38), python3 (>= 3.10), python3-gi, python3-cryptography, gir1.2-glib-2.0, gir1.2-gstreamer-1.0,
 gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.5), iproute2,
 libglib2.0-0t64, libpipewire-0.3-0t64, libgstreamer1.0-0, libgstreamer-plugins-base1.0-0,
 gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, gstreamer1.0-plugins-ugly, gstreamer1.0-pipewire,
 pipewire-bin, wireplumber
Recommends: gstreamer1.0-plugins-bad, gstreamer1.0-libav, gstreamer1.0-gtk4
Suggests: gstreamer1.0-plugins-extra
Description: use an Android phone or tablet as an extended monitor
 ExtendX adds a real virtual monitor to a GNOME (Wayland) desktop and streams
 it to the ExtendX Android app over a USB cable or Wi-Fi.
 Windows can be dragged onto it, it can be arranged in Settings > Displays,
 and touches on the device act as touch input. A phone or tablet can also show
 its own screen in a window here, controlled with this computer's mouse and
 keyboard. Works fully offline.
CONTROL

# Apply the udev rule now, so a device that's already plugged in works without a replug.
for script in postinst postrm; do
cat > "$STAGE/DEBIAN/$script" <<'SCRIPT'
#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules 2>/dev/null || true
    udevadm trigger --subsystem-match=usb --action=change 2>/dev/null || true
    udevadm trigger --subsystem-match=misc --sysname-match=uinput --action=change 2>/dev/null || true
fi
SCRIPT
chmod 755 "$STAGE/DEBIAN/$script"
done

find "$STAGE" -type d -exec chmod 755 {} +
dpkg-deb --root-owner-group --build "$STAGE" "$OUT" >/dev/null
echo "$OUT"
