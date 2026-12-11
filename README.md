<div align="center">

<img src="packaging/linux/extendx.svg" width="88" alt="ExtendX icon">

# ExtendX

**Your Android tablet, now a second monitor for Linux.**

Extend your GNOME Wayland desktop to an Android phone or tablet over **USB or Wi-Fi**.<br>
Drag windows onto a separate screen, control it by touch, and keep your setup local.

[![CI](https://github.com/Rahulbeniwal26119/extendx/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Rahulbeniwal26119/extendx/actions/workflows/ci.yml)
![Linux: GNOME on Wayland](https://img.shields.io/badge/Linux-GNOME%20%2F%20Wayland-3584e4)
![Android 7 or newer](https://img.shields.io/badge/Android-7.0%2B-3ddc84)
[![License: GPL v3 or later](https://img.shields.io/badge/License-GPL--3.0--or--later-blue)](LICENSE)

[**Download Android APK**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.3.0/ExtendX-0.3.0.apk) · [**Download Linux .deb**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.3.0/extendx_0.3.0_amd64.deb) · [**Latest release**](https://github.com/Rahulbeniwal26119/extendx/releases/latest)

<img src="docs/screenshots/hero.png" width="100%" alt="ExtendX desktop app alongside an Android tablet used as a second Linux monitor">

[Get started](#get-started) · [Screenshots](#screenshots) · [FAQ](#frequently-asked-questions) · [Documentation](#documentation) · [Contribute](#contribute)

</div>

## Why ExtendX?

Keep documentation beside your editor, give a terminal or chat its own screen, or turn a
spare Android tablet into a reference display. ExtendX creates an independent virtual
monitor: arrange it in **Settings → Displays** and drag windows onto it. Prefer the same
picture on both screens? Switch to **mirror** mode at any time.

| Feature | What you get |
| --- | --- |
| A separate display | Extend your desktop with its own resolution, position, and scale. |
| Or mirror your screen | Show the same picture as your computer's main screen, and control it by touch. |
| Or show one window | Put just one window on your device, like presenter notes, a video call or a document, while it stays where it is on your computer. Touch and the pen work inside it. Tap **⚙ → Mode → One window** and pick it; when it closes, your device becomes a separate screen again. Needs [GNOME Helper](#4-turn-on-gnome-helper-recommended). |
| USB cable or Wi-Fi | Use Android accessory mode over a data cable, or discover your computer on the local network. |
| Pair once | Approve the device and enter a six-digit PIN; paired devices can reconnect automatically. |
| Encrypted | Picture, touch and pen are encrypted (AES-256-GCM, new keys every session), over Wi-Fi and USB. |
| Responsive cursor and touch | Cursor updates travel separately from video; touches act as touchscreen input. |
| Shortcut bar | Ctrl, Shift, Alt and Super keys plus Undo, Redo and Esc on the device's screen edge, for touch and pen work without a keyboard. |
| Pen with pressure | A stylus draws with pressure and tilt, hovers, and uses its buttons and eraser; resting your palm is ignored. Tested with Xournal++. The `.deb` sets this up; from source, click **Enable…** next to **Pen Pressure** once. |
| Adjustable picture | Change resolution and frame rate from the Android app, within your device's supported settings. |
| Sound on the device | Hear the computer's sound on your phone or tablet: **⚙ → Sound → This device**. While it's on, ExtendX is the computer's speaker; your usual speaker comes back when you switch back or disconnect. Works when extending and mirroring. |
| GNOME Helper | An optional add-on for GNOME that comes with ExtendX. It keeps the pointer visible on your device, puts windows back on your device when it reconnects, and lets you show just one window on it. Turn it on once: see [step 4](#4-turn-on-gnome-helper-recommended). |
| Portrait or landscape | Hold the device upright for a tall display, good for documents, code and chat. It turns automatically; to keep one shape, choose **⚙ → Orientation**. |
| Local and open source | No account, cloud service, or internet connection required. GPL-3.0-or-later. |

## Get started

### Requirements

- **Computer:** GNOME on **Wayland**. The `.deb` targets **Ubuntu 24.04+ / Debian 13+ on amd64**.
- **Device:** an Android phone or tablet running **Android 7.0+**.
- **Connection:** a data-capable USB cable or the same Wi-Fi network.

Development testing has been on Ubuntu 26.04 with GNOME 50. Other desktops and X11 are not
supported yet; [compatibility reports](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=compatibility_report.yml) help us document what works.

### 1. Download and install

| Install on | Download v0.3.0 |
| --- | --- |
| Android phone or tablet | [**ExtendX-0.3.0.apk**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.3.0/ExtendX-0.3.0.apk) |
| Linux computer | [**extendx_0.3.0_amd64.deb**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.3.0/extendx_0.3.0_amd64.deb) |
| Check file integrity | [**SHA256SUMS**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.3.0/SHA256SUMS) |

Install the Linux package:

```bash
sudo apt install ./extendx_0.3.0_amd64.deb
```

Open the APK on Android and allow installation from that source when prompted. Use the
signed release APK for normal use; CI's debug APK is for development and testing.

To check downloaded files, place them beside `SHA256SUMS` and run:

```bash
sha256sum --ignore-missing -c SHA256SUMS
```

### 2. Connect and pair

1. Open **ExtendX** on the computer.
2. **USB:** plug in a data cable, choose **Use as Display** on the computer, and allow Android
   to open ExtendX for the accessory. Select **Always** if offered. **Wi-Fi:** open ExtendX on
   Android and tap your computer; use the address shown on the desktop if discovery fails.
3. Enter the **six-digit PIN** shown on the computer into the Android app.

USB accessory mode needs **no USB debugging or tethering setup**. USB tethering is also
available as an alternative connection method. Paired devices reconnect without another PIN.

### 3. Arrange your screen

Open **Settings → Displays** on Linux to position the monitor and set its scale. Tap the
Android app's draggable **⚙** button to switch between extend and mirror, to move or hide
the shortcut bar, or to change resolution, frame rate, or the FPS overlay. On the shortcut bar,
tap Ctrl, Shift or Alt once and it applies to your next tap or pen stroke; press and hold a key to
keep it on, and tap it to release. Super on its own opens Activities, like on a keyboard. You can also pick **Extend** or **Mirror** on the
app's start screen before connecting.
For workspaces on both screens, choose **Settings → Multitasking → Workspaces on all displays**.

Closing the desktop window keeps sharing active. Reopen ExtendX to stop it, or enable
**Start When I Log In** to have it ready automatically.

### 4. Turn on GNOME Helper (recommended)

GNOME Helper is a small GNOME extension that comes with ExtendX. You don't download anything
else. It does three things:

- **Keeps the pointer visible on your device.** GNOME 50 (Ubuntu 26.04) often stops telling
  ExtendX where the pointer is, so without the helper the pointer can freeze or disappear
  on your device.
- **Puts your windows back.** Windows that were on your device go back to it, at the same place
  and size, when it reconnects.
- **Lists your windows** so you can show just one of them on your device (**⚙ → Mode → One
  window**).

To turn it on:

1. Open **ExtendX** on the computer.
2. Find the **GNOME Helper** row and click **Turn On**.
3. **Log out and back in once.** GNOME only loads new extensions when you log in. Until then
   the row says "Almost done".

When the row says "On", it's working. It appears in GNOME's **Extensions** app as
**ExtendX GNOME Helper**, where you can also turn it off.

## Screenshots

<table>
  <tr><th>Desktop connection</th><th>Find your computer on Android</th></tr>
  <tr>
    <td align="center"><img src="docs/screenshots/desktop-connected.png" width="280" alt="Desktop app showing a USB display connection"></td>
    <td><img src="docs/screenshots/android-start.png" width="560" alt="Android app listing USB and Wi-Fi connections to My Laptop"></td>
  </tr>
  <tr><th>Pair once</th><th>Adjust the display</th></tr>
  <tr>
    <td align="center"><img src="docs/screenshots/android-pin.png" width="250" alt="Six-digit pairing keypad on Android"></td>
    <td><img src="docs/screenshots/android-menu.jpg" width="560" alt="The Android app's settings: mode, resolution, orientation, sound, frame rate and shortcut bar"></td>
  </tr>
  <tr><th colspan="2">Write and draw with a pen (Xournal++ on the extended display)</th></tr>
  <tr>
    <td colspan="2"><img src="docs/screenshots/android-pen-xournalpp.jpg" width="100%" alt="Handwriting with varying line width in Xournal++, drawn with a stylus on an Android tablet used as an extended display"></td>
  </tr>
  <tr><th colspan="2">Hold it upright: a tall screen for a terminal, docs or chat</th></tr>
  <tr>
    <td colspan="2" align="center"><img src="docs/screenshots/android-portrait-terminal.jpg" width="320" alt="Android tablet held upright showing a full-height terminal split into two panes on a portrait extended display"></td>
  </tr>
  <tr><th colspan="2">Show one window: pick it from previews of your open windows</th></tr>
  <tr>
    <td colspan="2" align="center"><img src="docs/screenshots/android-window-picker.jpg" width="640" alt="The Android app's window picker: previews of the computer's open windows, including Visual Studio Code, a browser on the ExtendX GitHub page, a terminal and the ExtendX desktop app"></td>
  </tr>
</table>

Desktop screenshots use demo data; performance counters are illustrative, not benchmarks.
Android screens were captured from the app; the pen screenshot is a live capture from a
Lenovo Tab (TB373FU) over USB, as is the portrait terminal. See the [full gallery and image credits](docs/screenshots/README.md).

## Frequently asked questions

**Can it mirror my screen?** Yes. By default ExtendX adds an independent monitor; choose
**Mirror** on the app's start screen, or tap **⚙ → Mode → Mirror screen** while connected, to show
your computer's primary screen instead. The picture keeps the
computer's shape and is scaled down to fit the device, so you may see black bars. The app remembers
your choice. To mirror a different monitor, run the host with `--mirror-monitor <connector>`.

**Does it work on Windows, macOS, KDE, or X11?** The current host supports GNOME on Wayland.
Broader desktop support is a future direction, not a feature of this release.

**Can it run without internet?** Yes. USB works directly; Wi-Fi uses your local network.
Neither connection requires an account or cloud service.

**Is the connection encrypted?** Yes. Everything after the handshake (picture, cursor, touch
and pen) is encrypted with AES-256-GCM, using fresh keys for every session from an elliptic-curve
key exchange, over Wi-Fi and USB alike. Only devices you paired with a PIN can connect, and the PIN
also checks that nobody is intercepting the pairing. After updating from 0.1.0, each device asks
for the PIN once more, because older pairings weren't set up this way.

**Does the pen work in drawing apps?** Yes: ExtendX presents the stylus to Linux as a drawing
tablet, so apps that support pressure use it. We tested handwriting and drawing in
[Xournal++](https://xournalpp.github.io/) (`sudo apt install xournalpp`), with line width following
pen pressure. Other pressure-aware apps such as Krita, GIMP, Inkscape and Rnote should work the
same way, but haven't been tested yet.

**What frame rate will I get?** It depends on the device, its Android refresh-rate setting,
encoder, and connection. Choose supported settings in the app; screenshots are not performance claims.
The FPS overlay shows the device's decode time, and the desktop window shows the link's round trip.

**The pointer disappears or gets stuck on my device.** Turn on GNOME Helper, see
[step 4](#4-turn-on-gnome-helper-recommended). This is needed on GNOME 50 (Ubuntu 26.04).

**The device does not connect.** Check the approval prompts and USB data cable, or try the
computer's address manually over Wi-Fi. See [Troubleshooting](docs/TROUBLESHOOTING.md).

## Documentation

| Guide | What it covers |
| --- | --- |
| [Troubleshooting and CLI](docs/TROUBLESHOOTING.md) | USB approvals, Wi-Fi discovery, refresh rates, encoders, and service commands |
| [How it works](docs/ARCHITECTURE.md) | GNOME virtual monitors, PipeWire/GStreamer, USB, and the Android decoder |
| [Building from source](docs/BUILDING.md) | Linux dependencies, Android debug builds, and source installations |
| [Signing Android releases](docs/SIGNING.md) | Using an existing local JKS and verifying the APK |
| [Publishing a release](docs/RELEASING.md) | Version tags, GitHub's Linux build, and the local Android signing step |

## Build from source

See [Building from source](docs/BUILDING.md). CI builds the Linux package and an Android debug
APK on pushes to `main` and pull requests. Signed Android release APKs are built locally.

## Contribute

Try ExtendX with your setup and [report compatibility](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=compatibility_report.yml),
[report a bug](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=bug_report.yml),
or [suggest a feature](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=feature_request.yml).
For development and pull requests, start with [CONTRIBUTING.md](CONTRIBUTING.md).

Useful areas for contributions include more device/desktop testing, connection reliability,
accessibility, broader Wayland support through desktop portals, and security review of the
encrypted transport.
Discuss larger changes before implementing them; these are directions for future work.

If ExtendX helps your setup, star the repository, follow releases, or share your experience
with a screenshot and device details. Remove personal information before posting. For help,
[ask a question](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=question.yml);
report sensitive security issues using [SECURITY.md](SECURITY.md).

## Maintainer

**Rahul Beniwal** · [rahulbeniwal18112002@gmail.com](mailto:rahulbeniwal18112002@gmail.com)

## License

ExtendX is free software under **GPL-3.0-or-later**. See [LICENSE](LICENSE).
Screenshot wallpaper credits and separate image terms are in the [gallery](docs/screenshots/README.md).

Copyright © 2026 ExtendX contributors
