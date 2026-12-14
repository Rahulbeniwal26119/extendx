#!/bin/sh
# Build build/macos/ExtendX.app: ExtendX's window as a Mac app, for this source tree (it
# runs the tree in place, so build it again after moving the tree). The app may be moved
# anywhere, /Applications included. Rebuilding it makes macOS ask for its permissions again.
set -e
root=$(cd "$(dirname "$0")/../.." && pwd)
app="$root/build/macos/ExtendX.app"
work="$root/build/macos/app"
rm -rf "$app" "$work"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$work/icon.iconset"
swiftc -O -target "$(uname -m)-apple-macos13.0" "$root/packaging/macos/app.swift" -o "$app/Contents/MacOS/ExtendX"

svg="$root/packaging/linux/extendx.svg"
sips -s format png -z 1024 1024 "$svg" --out "$work/big.png" >/dev/null 2>&1   # CoreSVG warns about the round corners
for size in 16 32 128 256 512; do
    sips -z $size $size "$work/big.png" --out "$work/icon.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z $((size * 2)) $((size * 2)) "$work/big.png" --out "$work/icon.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$work/icon.iconset" -o "$app/Contents/Resources/ExtendX.icns"

version=$(cat "$root/VERSION")
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>com.extendx.ExtendX</string>
    <key>CFBundleName</key><string>ExtendX</string>
    <key>CFBundleDisplayName</key><string>ExtendX</string>
    <key>CFBundleExecutable</key><string>ExtendX</string>
    <key>CFBundleIconFile</key><string>ExtendX</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>$version</string>
    <key>CFBundleVersion</key><string>$version</string>
    <key>LSMinimumSystemVersion</key><string>13.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSAudioCaptureUsageDescription</key><string>ExtendX plays this Mac's sound on your device.</string>
    <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
    <key>ExtendXRoot</key><string>$root</string>
</dict>
</plist>
PLIST
codesign --force --sign - "$app"
rm -rf "$work"
echo "built $app"
