#!/bin/sh
# Add ExtendX to your app menu straight from this source checkout (no root needed).
# Undo with: packaging/install-user.sh --remove
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
DESKTOP="$APPS/com.extendx.ExtendX.desktop"

if [ "${1:-}" = "--remove" ]; then
    rm -f "$DESKTOP" "$ICONS/extendx.svg"
    echo "removed ExtendX from the app menu"
    exit 0
fi
"$ROOT/host/capture/build.sh" >/dev/null 2>&1 || echo "note: capture helper not built (see README)"
mkdir -p "$APPS" "$ICONS"
cp "$ROOT/packaging/linux/extendx.svg" "$ICONS/extendx.svg"
sed "s|^Exec=extendx app|Exec=/usr/bin/python3 $ROOT/host/extendx_app.py|" \
    "$ROOT/packaging/linux/com.extendx.ExtendX.desktop" > "$DESKTOP"
gtk-update-icon-cache -q -t "${ICONS%/scalable/apps}" 2>/dev/null || true
update-desktop-database -q "$APPS" 2>/dev/null || true
echo "ExtendX added to the app menu ($DESKTOP)"
