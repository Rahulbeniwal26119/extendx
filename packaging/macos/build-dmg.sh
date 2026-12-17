#!/bin/sh
# Create a self-contained app for this Mac's architecture and a drag-to-install DMG.
set -eu
cd "$(dirname "$0")/../.."
root=$PWD
stage="$root/build/macos/distribution"
app="$stage/ExtendX.app"
resources="$app/Contents/Resources"
runtime="$resources/runtime"
image="ExtendX-$(cat VERSION)-macOS-$(uname -m).dmg"

# Use a relocatable interpreter. Homebrew Python can link back to its Cellar.
python=$(uv python find --managed-python 3.11)
stdlib=$("$python" -I -B -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')
host/macos/build.sh
packaging/macos/build-app.sh --standalone

mkdir -p "$resources/host/ui" "$resources/host/macos" "$resources/packaging/linux" \
    "$runtime/bin" "$runtime/lib/python3.11" dist
cp LICENSE "$resources/"
cp host/extendx_ui.py host/extendx_mac.py host/extendx_protocol.py "$resources/host/"
cp host/ui/index.html "$resources/host/ui/"
cp host/macos/extendx-mac host/macos/extendx-usb "$resources/host/macos/"
cp packaging/linux/extendx.svg "$resources/packaging/linux/"
cp -L "$python" "$runtime/bin/python3"
rsync -a --exclude site-packages --exclude __pycache__ --exclude '*.pyc' \
    --exclude 'config-*' --exclude ensurepip --exclude idlelib --exclude tkinter \
    --exclude '_tkinter*' --exclude '_test*' "$stdlib/" "$runtime/lib/python3.11/"
uv pip install --python "$python" --target "$runtime/lib/python3.11/site-packages" \
    --only-binary :all: --link-mode copy 'cryptography>=43'

# Sign the copies inside the app. Leave the developer's Python installation untouched.
find "$runtime" -name '*.so' -exec codesign --force --sign - {} +
for exe in "$runtime/bin/python3" "$resources/host/macos/"*; do
    codesign --force --sign - "$exe"
done
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
"$runtime/bin/python3" -EsB "$resources/host/extendx_mac.py" --help >/dev/null

# Use an isolated staging folder so unrelated build files can't end up on the image.
volume=$(mktemp -d "$stage/volume.XXXXXXXX")
trap 'rm -rf "$volume"' EXIT
ditto "$app" "$volume/ExtendX.app"
ln -s /Applications "$volume/Applications"
hdiutil create -quiet -volname ExtendX -fs HFS+ -format UDZO -srcfolder "$volume" -ov "$stage/$image"
hdiutil verify -quiet "$stage/$image"
mv -f "$stage/$image" "dist/$image"
echo "Built $root/dist/$image"
