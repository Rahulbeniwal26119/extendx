# Build ExtendX from source

Run these commands from the repository root after cloning it. CI uses JDK 21 for Android.

## Windows host

On Windows 10/11 x64 with Python 3.12 and the Python launcher, run the following in
PowerShell. The launcher prepares an isolated environment and installs
[`requirements-windows.txt`](../host/requirements-windows.txt) on first use.

```powershell
.\packaging\windows\ExtendX.cmd
```

Run it with no arguments and the ExtendX window opens
([`extendx_ui.py`](../host/extendx_ui.py)). It runs the console host as a child process in
`--events` mode, exactly as the GNOME desktop app does, reading JSON status from its stdout
and sending commands to its stdin. The window itself is a local page
([`host/ui/index.html`](../host/ui/index.html)) in a chromeless browser window, because the
embeddable Python that ExtendX can ship has no GUI toolkit. The server binds to 127.0.0.1 on
a port Windows picks, and every request must carry a token minted for that run; requests from
anywhere else, or naming another host, get a 404.

Any argument runs the console host directly instead. Use `--allow-input` to enable single-finger mouse control, `--fps 30` to reduce CPU use,
or `--name "My PC"` to change the discovery name. The host accepts one device at a time.
Keep the terminal open and follow the [pairing steps](../README.md#windows-preview).
To forget all devices, stop the host and remove `%LOCALAPPDATA%\ExtendX\trusted.json`.

Windows uses CPU x264 encoding by default. It tries Desktop Duplication, which can run
on integrated graphics, for any display that DXGI adapter 0 owns, and falls back to GDI
otherwise or if Duplication fails. You can force GDI with `--capture gdi`.
For optional NVIDIA encoding, `--encoder auto` tries NVENC first and falls back to
x264. Use `--encoder nvenc` to require NVENC.

The host prints every display it finds at startup. `--display` chooses one by device
(`DISPLAY2`), by number (`2`), or by part of its adapter name. The default, `auto`, mirrors
the primary display and extends onto the first virtual one, preferring a driver built for
the job over an adapter that might belong to a dock or another screen-sharing app. ExtendX
resizes that display to match the device's panel and restores its size on disconnect, so it
never changes your real screen's resolution. `--no-extend` turns extending off and offers
the device mirroring only.

### Installing a virtual display driver

`--setup-display` installs one, which is what extending needs. It must run from an
Administrator terminal.

```powershell
.\packaging\windows\ExtendX.cmd --setup-display --panel 2944x1840 --dry-run
```

| Flag | Effect |
| --- | --- |
| `--panel WIDTHxHEIGHT` | Adds that size, and its portrait form, to the driver's mode list, so extending needs no scaling. The host prints the right command if the size is missing. |
| `--refresh N` | Refresh rate for `--panel` (default 60). |
| `--dry-run` | Prints every step and command, changes nothing. |
| `--driver-zip PATH` | Installs an already-downloaded package instead of fetching one. |
| `--reinstall` | Installs again when a driver is already present. |
| `--yes` | Skips the questions, for unattended setup. |

The steps are: download the pinned release, check its size and SHA-256, check the
Authenticode signature against the pinned thumbprint, optionally add that publisher to
`TrustedPublisher`, create a `Root\MttVDD` device node through SetupAPI (`pnputil` cannot
create one), run `pnputil /add-driver … /install`, and add `--panel` to
`C:\VirtualDisplayDriver\vdd_settings.xml`. Any failed check stops before anything is
installed. To raise the pinned version, change `DRIVER` in
[`extendx_setup.py`](../host/extendx_setup.py) after checking the new package's hash and
signature and extending onto it once.

For a first performance check, start the host from the project root and choose
**Frame rate → 60 fps** in the Android app after connecting.

```powershell
.\packaging\windows\ExtendX.cmd --allow-input --fps 60 --stats
```

Scroll or drag a window for a few seconds. The terminal reports encoded and sent
frames per second and the average time until Android acknowledges receipt. Android's
FPS overlay shows how many frames it displays. A still screen produces fewer frames
because the host skips duplicates before CPU encoding. On supported devices Android
draws the pointer separately, so moving it over a still desktop can leave the video
FPS low. The frame rate is limited by the Android request, the display refresh rate
and `--fps` (10–144, default 120).

If discovery fails, connect by IP and check inbound TCP 7860 and UDP 7861 on the private
network. Run the host from the unlocked interactive desktop. Reconnect after changing the
captured display's resolution yourself. The 0.4.0 Android app may offer GNOME-only
settings while connected: leave sound on the PC. The 0.5.0 app hides settings the host
does not advertise, including **Extend display** when no virtual display is available.

A mirrored picture can only carry the pixels the captured display has, so on a device whose
panel is larger than that screen it is stretched and looks soft. Asking for a larger
resolution in the app cannot add detail. Extend instead: the virtual display is created at
the device's own resolution.

### USB tethering on Windows

1. Connect a USB data cable. On the Android device, search Settings for **USB
   tethering** and turn it on. USB debugging can stay off. Android may also share
   its internet connection with Windows.
2. Stop any running host with **Ctrl+C**. For a wired 60 FPS session with touch
   control and performance statistics, run the following from the project root.

   ```powershell
   .\packaging\windows\ExtendX.cmd --usb --fps 60 --allow-input --stats
   ```

3. Open ExtendX on Android and choose **Mirror**. If the app does not connect
   automatically, tap the **USB tethering** entry or use **Connect by IP address**
   with the address printed by the host. The mirroring log should say **USB tethering**.

The host waits for an active RNDIS or NCM adapter. If Windows only sees a charging
device or another display app has claimed the cable, check the cable, disable that
app's USB mode and toggle tethering again. After unplugging, enable tethering
again if needed. The host detects the new address and resumes listening.
Without `--usb`, the host accepts both LAN and tethering connections and selects
the higher-quality settings when the tablet connects over the USB adapter.

### Windows installer

The release installer, `dist\ExtendX-Setup-<version>.exe`, is built by
[`packaging/windows/build.py`](../packaging/windows/build.py) and
[`extendx.iss`](../packaging/windows/extendx.iss) with
[Inno Setup 6](https://jrsoftware.org/isinfo.php). Its version comes from
`packaging/windows/VERSION`, independently of the Linux/Android `VERSION`. The Windows
release workflow builds it for `windows-v*` tags; CI builds it on every pull request.

```powershell
python packaging\windows\build.py               # needs pip and Inno Setup 6
python packaging\windows\build.py --stage-only  # stage and check the files only
```

It stages a self-contained copy in `dist\windows\ExtendX`: Python's embeddable runtime (a
pinned python.org download, checked against its SHA-256), the Windows wheels of
`requirements-windows.txt` including FFmpeg, and the host. It then starts that copy on its
own to check it imports everything and finds FFmpeg, and compiles the installer. Without
pip, `--packages-from build\windows\Scripts` copies the packages from the launcher's runtime.
For a portable compiler or a custom installation folder, pass `--iscc C:\path\to\ISCC.exe`.

After building, run `.\packaging\windows\test-installer.ps1` to check installation,
the Start menu shortcut and icon, the bundled runtime and FFmpeg, updating and uninstalling.
It uses a test folder under `build`, refuses to replace an installed copy, and restores any
source-checkout shortcut and autostart entry. CI and the Release workflow run this check.

The installer is per user (`%LOCALAPPDATA%\Programs\ExtendX`), needs no Administrator, adds a
Start menu entry, and its uninstaller also removes the "Start When I Log In" entry. Settings,
paired devices and the virtual display driver are left in place.

The icon, [`extendx.ico`](../packaging/windows/extendx.ico), is drawn from the Linux SVG at
every size Windows asks for. After changing the SVG, run
`python packaging\windows\make_icon.py` (it uses Microsoft Edge to draw it).

### Windows tests

Run the Windows checks after the first launch. They encode a test pattern and exercise
the encrypted connection on loopback without capturing your screen.

```powershell
.\build\windows\Scripts\python.exe -m unittest discover -s host -p test_windows.py
```

## macOS host (experimental)

The experimental Mac app works on macOS 13 or newer. If you have a DMG for your
Mac's architecture, open it and drag **ExtendX** to **Applications**. The app includes
Python and the native helpers. You can eject the disk image before launching ExtendX.

Choose **Start Sharing** and allow **Screen Recording** to show the Mac on your device.
You can use both Extend and Mirror with **Touch Input** off. To control the Mac from
your device, enable **Permissions → Touch Input**. When sharing starts, macOS asks
for **Accessibility** access for touch, pen and shortcut keys. Changing the switch
during a session restarts sharing. After granting a permission, quit and reopen ExtendX.
Older builds enabled touch by default, so enable it once in this version if you want it.

The first time you play Mac sound on the device, allow **System Audio Recording**
(macOS 14.2 or newer). Allow incoming connections if the firewall asks so the device
can discover the Mac over Wi-Fi.

### Building a macOS disk image

On a Mac with the Xcode Command Line Tools and `uv` installed, run the following
commands from the repository root. The builder uses a relocatable Python runtime
and produces an ad hoc signed app for the build machine's architecture. The image
is for local testing and has no Apple notarization.

```bash
uv python install 3.11
packaging/macos/build-dmg.sh
packaging/macos/test-dmg.sh "dist/ExtendX-$(cat VERSION)-macOS-$(uname -m).dmg"
```

### Running from the source tree

On macOS 13 or newer (Apple silicon or Intel) with the Xcode Command Line Tools
(`xcode-select --install`) and Python 3.10 or newer (Homebrew's `python@3.12` works):

```bash
packaging/macos/build-app.sh    # build/macos/ExtendX.app: the ExtendX window as a Mac app
open build/macos/ExtendX.app
```

The first launch creates a Python environment in `build/macos/venv` and builds the native
helpers in `host/macos`. This development app runs the source tree in place. Rebuild it
if you move the checkout.

To run without the app, use `packaging/macos/extendx` (the window, in a browser) or
`packaging/macos/extendx --help` (the host in a terminal). The command-line host
also starts with touch disabled. Use `packaging/macos/extendx --allow-input` to opt in.
macOS then asks for permissions for the terminal app.

The device picks Extend or Mirror. Extend adds a HiDPI virtual display at the device's own
resolution (capped by `--max-width`, 2560 by default), arranged in System Settings ›
Displays, where macOS remembers its place. Touch works like a phone: tap to click, swipe to
scroll (a flick keeps coasting), and touch, hold briefly, then move to drag. Holding still
and lifting, or tapping with two fingers, right-clicks. The device's Ctrl key is
Command, so its Undo and Redo work as on a Mac. With a pen, hovering moves the pointer and
touching presses the button with pressure. A plain USB cable works after allowing the device
in the window, as on Linux; no debugging or tethering is needed.

Adding the display uses `CGVirtualDisplay`, a private macOS API that has been stable since
macOS 11 and that other display apps use too. It is fine for building ExtendX yourself;
an app using it is not accepted on the App Store.

To run the macOS checks without opening the app, use the same steps as CI. The first
command prepares the Python environment and builds both native helpers.

```bash
packaging/macos/extendx --help
build/macos/venv/bin/python3 -m unittest discover -s host -p test_macos.py -v
```

These checks cover gestures, the window's server, pairing, reconnecting, rotation, mode
changes and cleanup after a capture failure. The sessions stream an H.264 test picture
and simulate the virtual display. They don't record the screen or move the pointer.

For a device check, connect over Wi-Fi, choose Extend and move a window onto the new
display. Rotate the device, switch to Mirror and back, then disconnect. Check that the
virtual display disappears and the Mac plays sound again. Reconnect without a new PIN.
Repeat over USB and unplug the cable during streaming to check recovery.

## Linux host

```bash
sudo apt install gcc pkg-config libpipewire-0.3-dev libgstreamer1.0-dev \
    libgstreamer-plugins-base1.0-dev python3-gi python3-cryptography gir1.2-gstreamer-1.0 \
    gir1.2-gtk-4.0 gir1.2-adw-1 gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly gstreamer1.0-pipewire gstreamer1.0-gtk4 gstreamer1.0-libav
host/capture/build.sh
/usr/bin/python3 host/extendx_app.py
```

Use the system Python so it can import `gi`. To run without the desktop app, use
`/usr/bin/python3 host/extendx_host.py`. For a local installation, see
[`packaging/install-user.sh`](../packaging/install-user.sh).

For USB accessory mode and pen pressure from source, install the permission rule once (the
`.deb` does this automatically), then reconnect the device:

```bash
sudo install -Dm644 packaging/linux/70-extendx.rules /usr/lib/udev/rules.d/70-extendx.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --action=change
sudo udevadm trigger --subsystem-match=misc --sysname-match=uinput --action=change
```

## Android

Open `android/` in Android Studio, or use a compatible JDK and Android SDK:

```bash
cd android
./gradlew assembleDebug
```

The project uses AGP 9.5, Gradle 9.9, compileSdk 36, and minSdk 24. To build a **release
signed with an existing JKS**, follow [Signing the Android app](SIGNING.md), then run
`./release.sh apk`. To build both the `.deb` and signed APK with checksums, run `./release.sh`.
See [Releasing](RELEASING.md) for the GitHub workflow.

See [Contributing](../CONTRIBUTING.md) for verification and pull-request guidance.
