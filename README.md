<div align="center">

<img src="packaging/linux/extendx.svg" width="88" alt="ExtendX icon">

# ExtendX

**An extra monitor. Already in your bag.**

Turn an Android phone or tablet into an extended display for Linux.<br>
Connect a USB cable or use Wi-Fi, then move your windows onto it.

![Linux: GNOME on Wayland](https://img.shields.io/badge/Linux-GNOME%20%2F%20Wayland-3584e4)
![Android 7 or newer](https://img.shields.io/badge/Android-7.0%2B-3ddc84)
![USB and Wi-Fi](https://img.shields.io/badge/Connection-USB%20%7C%20Wi--Fi-6366f1)
[![License: GPL v3 or later](https://img.shields.io/badge/License-GPL--3.0--or--later-blue)](LICENSE)

[**Download**](../../releases) · [**Get started**](#get-started) · [**Screenshots**](#screenshots) · [**Build**](#build-from-source)

<img src="docs/screenshots/hero.png" width="100%" alt="ExtendX desktop app alongside an Android tablet showing an extended Linux desktop">

</div>

ExtendX creates a separate monitor in GNOME. Drag a window onto your tablet, keep reference
material beside your editor, or give a chat or terminal its own screen. Arrange and scale it
in **Settings → Displays**, just like a physical monitor.

| Feature | What you get |
| --- | --- |
| Plug in and go | USB accessory mode, with no USB debugging or tethering setup. Approve the device once. |
| Wireless option | Discover your computer on the same Wi-Fi, or enter its address manually. |
| High refresh rates | Choose resolution and frame rate on the device, up to its supported refresh rate. |
| Smooth cursor | Cursor updates travel separately and are drawn on the device. |
| Touch input | Use the phone or tablet as a touchscreen for the extended desktop. |
| Local operation | No account, cloud service, or internet connection required. Pair with a six-digit PIN. |

## Get started

You need **GNOME on Wayland** on your computer and **Android 7.0 or newer** on your device.
The Linux package targets **Ubuntu 24.04+ / Debian 13+ on amd64**. Development testing has
been on Ubuntu 26.04 with GNOME 50; support for other desktops is still planned.

### 1. Install both apps

From [Releases](../../releases), download:

| Computer | Phone or tablet |
| --- | --- |
| `extendx_<version>_amd64.deb` | `ExtendX-<version>.apk` |

Install the Linux package:

```bash
sudo apt install ./extendx_*_amd64.deb
```

Open the APK on Android and allow installation from that source when asked. Release files
include `SHA256SUMS`; place the downloaded files together and run `sha256sum --ignore-missing -c SHA256SUMS`
to check their integrity.

If there is no published release yet, use the [source build](#build-from-source).

### 2. Connect

Open **ExtendX** on your computer, then choose a connection:

| Connection | First-time setup |
| --- | --- |
| **USB cable** | Plug in a data-capable cable. Click **Use as Display** on the computer. On Android, allow ExtendX to open for the accessory and select **Always** if offered. |
| **Wi-Fi** | Join the same network, open ExtendX on Android, and tap your computer. If discovery fails, enter an address shown in the desktop app. |
| **USB tethering** | Enable USB tethering in Android settings, then connect through the app's computer list. This is an alternative to accessory mode. |

Enter the **six-digit PIN** shown on the computer the first time. The paired device can
reconnect without entering another PIN. Manage or forget paired devices in the desktop app.

### 3. Make it yours

- Arrange the new monitor and choose its scale in **Settings → Displays**. Try 200% on a dense tablet screen.
- Tap the draggable **⚙** button on Android to change resolution or frame rate, show the FPS counter, or disconnect.
- Closing the desktop window keeps sharing running. Reopen ExtendX to stop it, or enable **Start When I Log In** to have it ready automatically.
- For workspaces on both screens, choose **Settings → Multitasking → Workspaces on all displays**.

## Screenshots

<table>
  <tr>
    <th>Ready to connect</th>
    <th>Connected over USB</th>
    <th>Approve a device</th>
  </tr>
  <tr>
    <td><img src="docs/screenshots/desktop-waiting.png" width="280" alt="Desktop app waiting for an Android device"></td>
    <td><img src="docs/screenshots/desktop-connected.png" width="280" alt="Desktop app showing an active USB display connection"></td>
    <td><img src="docs/screenshots/desktop-usb-prompt.png" width="280" alt="Desktop prompt to approve a USB device as a display"></td>
  </tr>
</table>

<table>
  <tr><th>Find your computer</th><th>Pair once</th></tr>
  <tr>
    <td><img src="docs/screenshots/android-start.png" width="560" alt="Android app listing USB and Wi-Fi connections to My Laptop"></td>
    <td align="center"><img src="docs/screenshots/android-pin.png" width="280" alt="Android PIN keypad for pairing with My Laptop"></td>
  </tr>
  <tr><th>Extended desktop</th><th>Display controls</th></tr>
  <tr>
    <td><img src="docs/screenshots/android-display.jpg" width="560" alt="An extended Linux desktop on Android"></td>
    <td><img src="docs/screenshots/android-menu.jpg" width="560" alt="Android controls for resolution, frame rate, and disconnection"></td>
  </tr>
</table>

Desktop screenshots use demo states and sample addresses; displayed performance counters
are illustrative. Android screenshots were captured from the app. See the
[full gallery and image credits](docs/screenshots/README.md) for setup and pairing screens.

## Tips and troubleshooting

- **USB does not connect:** use a data cable, open the desktop app, and check the approval prompts on both devices. With a source install, install the USB permission rule using the commands in [Build from source](#build-from-source).
- **Wi-Fi discovery does not find the computer:** try its address manually. If you use UFW, allow `7860/tcp` for the stream and `7861/udp` for discovery on your trusted network. Guest Wi-Fi may isolate devices.
- **Choose your refresh rate:** enable the desired refresh rate in Android's system display settings, then choose it in ExtendX. Actual frame rate depends on the computer, encoder, device, and connection.
- **Choose an encoder:** x264 on the CPU is the default. `--encoder nvh264enc` selects NVIDIA NVENC when available; an active NVENC session can keep the GPU awake.
- **Switch back to file transfer:** accessory mode takes over the USB connection. Quit ExtendX or choose **Don't Use**, then unplug and reconnect the device.
- **USB tethering changes your internet route:** to keep an existing tethering connection from becoming the default route, run `nmcli connection modify "<tethering connection>" ipv4.never-default yes`.

### Command line

```text
extendx app        Open the desktop window
extendx            Run the host in this terminal
extendx start      Start the background service
extendx stop       Stop the background service
extendx enable     Start the service at login
extendx disable    Disable service startup at login
extendx status     Show service status
extendx logs       Show service logs
```

Run `extendx run --help` for host options. For example:

```bash
extendx run --name "My Laptop" --fps 60 --bitrate 20000 --stats
```

`--name` (or `EXTENDX_NAME`) changes the computer name shown on Android; by default it uses
the computer's hostname. Bitrate is in kbit/s.

## How it works

```text
Linux / GNOME                                Android
┌──────────────────────────┐                ┌───────────────────────┐
│ Virtual monitor          │  USB / Wi-Fi   │ ExtendX app           │
│ PipeWire → GStreamer     ├───────────────►│ Hardware video decoder│
│ Cursor position + image  ├───────────────►│ Local cursor drawing  │
│ Touch injection          │◄───────────────┤ Touch events          │
└──────────────────────────┘                └───────────────────────┘
```

GNOME's ScreenCast API creates a virtual monitor. A native C helper captures it through
PipeWire and encodes video with GStreamer. The Python host handles discovery, pairing,
resizing, and touch input. A usbfs bridge carries the stream over Android Open Accessory
mode when using a cable. The Kotlin app decodes video with MediaCodec. The virtual monitor
is removed when the device disconnects.

| Path | Purpose |
| --- | --- |
| [`host/`](host/) | Python host, GTK4/libadwaita app, and native capture/USB helpers |
| [`android/`](android/) | Android app and Gradle wrapper |
| [`packaging/`](packaging/) | Debian package, desktop entry, service, and udev rule |
| [`docs/`](docs/) | Signing, releases, and screenshots |

## Build from source

For the Linux host:

```bash
sudo apt install gcc pkg-config libpipewire-0.3-dev libgstreamer1.0-dev \
    libgstreamer-plugins-base1.0-dev python3-gi gir1.2-gstreamer-1.0 \
    gir1.2-gtk-4.0 gir1.2-adw-1 gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly gstreamer1.0-pipewire
host/capture/build.sh
/usr/bin/python3 host/extendx_app.py
```

Use the system Python so it can import `gi`. To run without the desktop app, use
`/usr/bin/python3 host/extendx_host.py`. For a local installation, see
[`packaging/install-user.sh`](packaging/install-user.sh).

For USB accessory mode from source, install the permission rule once (the `.deb` does this
automatically), then reconnect the device:

```bash
sudo install -Dm644 packaging/linux/70-extendx.rules /usr/lib/udev/rules.d/70-extendx.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --action=change
```

For Android, open `android/` in Android Studio, or use a compatible JDK and Android SDK:

```bash
cd android
./gradlew assembleDebug
```

The project uses AGP 9.5, Gradle 9.9, compileSdk 36, and minSdk 24. To build a **release
signed with an existing JKS**, follow [Signing the Android app](docs/SIGNING.md), then run
`./release.sh apk`. To build both the `.deb` and signed APK with checksums, run `./release.sh`.
See [Releasing](docs/RELEASING.md) for the GitHub workflow.

## Current limits and security

- GNOME on Wayland only. KDE, other desktops, and X11 are not supported yet.
- One device at a time; a new connection replaces the previous session.
- PIN pairing restricts access to approved devices. Subsequent connections use an HMAC challenge–response.
- **Video transport is not encrypted.** Use a USB cable for private work; use Wi-Fi on networks you trust.
- `--no-pairing` disables authentication and is intended only for trusted testing setups.

## Contributing

Bug reports, compatibility results, and focused fixes are welcome. Include your GNOME and
Android versions, connection type, and steps to reproduce. Remove personal details from
logs and screenshots. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Maintainer

Rahul Beniwal · [rahulbeniwal18112002@gmail.com](mailto:rahulbeniwal18112002@gmail.com)

## License

ExtendX is free software under **GPL-3.0-or-later**. See [LICENSE](LICENSE).
Screenshot wallpaper credits and separate image terms are in the [gallery](docs/screenshots/README.md).

Copyright © 2026 ExtendX contributors
