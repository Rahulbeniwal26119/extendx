<div align="center">

<img src="packaging/linux/extendx.svg" width="88" alt="ExtendX icon">

# ExtendX

**Your Android tablet, now a second monitor for Linux and Windows.**

Extend or mirror your **Linux (GNOME/Wayland)** or **Windows 10/11** desktop to an Android phone or tablet.<br>
Drag windows onto a separate screen, control it by touch, and keep your setup local.

[**Windows support is under development**](#windows-preview) · The v0.1.0 preview connects over Wi-Fi or USB tethering. [Compare features with Linux](#windows-development-status).

[![CI](https://github.com/Rahulbeniwal26119/extendx/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Rahulbeniwal26119/extendx/actions/workflows/ci.yml)
![Linux: GNOME on Wayland](https://img.shields.io/badge/Linux-GNOME%20%2F%20Wayland-3584e4)
![Windows 10/11 preview](https://img.shields.io/badge/Windows-10%20%2F%2011%20preview-0078d4)
![Android 7 or newer](https://img.shields.io/badge/Android-7.0%2B-3ddc84)
[![License: GPL v3 or later](https://img.shields.io/badge/License-GPL--3.0--or--later-blue)](LICENSE)

[**Download Windows v0.1.0**](https://github.com/Rahulbeniwal26119/extendx/releases#release-windows-v0.1.0) · [**Download Android APK**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/ExtendX-0.6.0.apk) · [**Download Linux .deb**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/extendx_0.6.0_amd64.deb) · [**All releases**](https://github.com/Rahulbeniwal26119/extendx/releases)

<img src="docs/screenshots/hero.png" width="100%" alt="ExtendX desktop app alongside an Android tablet used as a second Linux monitor">

[Get started](#get-started) · [Screenshots](#screenshots) · [FAQ](#frequently-asked-questions) · [Documentation](#documentation) · [Contribute](#contribute)

</div>

## Why ExtendX?

Keep documentation beside your editor, give a terminal or chat its own screen, or turn a
spare Android tablet into a reference display. ExtendX creates an independent virtual
monitor: arrange it in **Settings → Displays** and drag windows onto it. Prefer the same
picture on both screens? Switch to **mirror** mode at any time.

The features below describe the **Linux GNOME/Wayland host**. The Windows preview
supports a smaller set of features; see the [Windows comparison](#windows-development-status).

| Feature | What you get |
| --- | --- |
| A separate display | Extend your desktop with its own resolution, position, and scale. |
| Or mirror your screen | Show the same picture as your computer's main screen, and control it by touch. |
| Or show one window | Put just one window on your device, like presenter notes, a video call or a document, while it stays where it is on your computer. Touch and the pen work inside it. Tap **⚙ → Mode → One window** and pick it; when it closes, your device becomes a separate screen again. Needs [GNOME Helper](#4-turn-on-gnome-helper-recommended). |
| Or show your device here (Ubuntu) | The other way round: your phone or tablet's screen in a window on the computer, with its sound. Click, drag, scroll and type on it with the computer's mouse and keyboard. See [Show your device on the computer](#show-your-device-on-the-computer). |
| USB cable or Wi-Fi | Use Android accessory mode over a data cable, or discover your computer on the local network. |
| Pair once | Approve the device and enter a six-digit PIN; paired devices can reconnect automatically. |
| Encrypted | Picture, touch and pen are encrypted (AES-256-GCM, new keys every session), over Wi-Fi and USB. |
| Responsive cursor and touch | Cursor updates travel separately from video; touches act as touchscreen input. |
| Shortcut bar | Ctrl, Shift, Alt and Super keys plus Undo, Redo and Esc on the device's screen edge, for touch and pen work without a keyboard. |
| Pen with pressure | A stylus draws with pressure and tilt, hovers, and uses its buttons and eraser; resting your palm is ignored. Tested with Xournal++. The `.deb` sets this up; from source, click **Enable…** next to **Pen Pressure** once. |
| Adjustable picture | Change resolution and frame rate from the Android app, within your device's supported settings. |
| Sound on the device | Hear the computer's sound on your phone or tablet: **⚙ → Sound → This device**. While it's on, ExtendX is the computer's speaker; your usual speaker comes back when you switch back or disconnect. Works when extending and mirroring. |
| Your device's files on the computer | Open your phone or tablet's storage in Files on the computer while it's connected, over the same USB cable or Wi-Fi: browse, open, copy both ways, rename and delete. Turn it on with **⚙ → Files on the computer**. See [Open your device's files](#open-your-devices-files-on-the-computer). |
| GNOME Helper | An optional add-on for GNOME that comes with ExtendX. It keeps the pointer visible on your device, puts windows back on your device when it reconnects, and lets you show just one window on it. Turn it on once: see [step 4](#4-turn-on-gnome-helper-recommended). |
| Portrait or landscape | Hold the device upright for a tall display, good for documents, code and chat. It turns automatically; to keep one shape, choose **⚙ → Orientation**. |
| Local and open source | No account, cloud service, or internet connection required. GPL-3.0-or-later. |

## Get started

### Windows preview

**Windows support is under active development.** v0.1.0 is the first Windows preview;
features are still being added and you may encounter bugs. See the
[Windows v0.1.0 release and downloads](https://github.com/Rahulbeniwal26119/extendx/releases#release-windows-v0.1.0).

Download [**ExtendX-Setup-0.1.0.exe**](https://github.com/Rahulbeniwal26119/extendx/releases/download/windows-v0.1.0/ExtendX-Setup-0.1.0.exe)
and run it.
It installs for your account only, with no Administrator prompt and nothing else to
install, and adds ExtendX to the Start menu. Remove it from **Settings → Apps**.

**The Windows installer is currently unsigned.** ExtendX is free and open source under
the GPLv3 license; a paid license or activation key is not required. If SmartScreen shows
"Windows protected your PC", **More info → Run anyway** may be available after you verify
the download came from this repository. **Smart App Control and managed PC policies can
block the installer entirely**, even though it installs only for your account. They do
not offer the same override. Keep those protections enabled and use the
[source instructions](docs/WINDOWS.md#run-from-source) if your PC permits them, or wait for
a signed installer. See the [Windows setup guide](docs/WINDOWS.md) for details.

The Windows host sends a display and its cursor to the
[Android 0.6.0 app](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/ExtendX-0.6.0.apk).
It encodes video on the CPU by default and works without a dedicated graphics card.
**Mirroring** works out of the box. **Extending** onto a separate screen also works, once a
virtual display driver is installed: see [Extend on Windows](#extend-on-windows).

#### Windows development status

Wi-Fi, USB tethering, PIN pairing, encrypted streaming, cursor updates, and resolution
and frame-rate controls are available on Windows. These are the main differences from
the Linux host:

| Feature | Linux (GNOME/Wayland) | Windows v0.1.0 preview |
| --- | --- | --- |
| Extend the desktop | Built-in virtual monitor | Requires a separate virtual display driver; use **Set Up…** in ExtendX. |
| Wired USB connection | Direct Android USB accessory connection | USB tethering only; direct USB accessory mode is not available yet. |
| Touch input | Native touchscreen input | Single-finger mouse control for taps and drags; enable **Touch Input** first. Native multitouch is not available yet. |
| Share one window | Available with GNOME Helper | Not available yet; share a display instead. |
| Forward computer audio | Available | Not available yet. |
| Stylus pressure, tilt, buttons, eraser, and palm rejection | Available | Not available yet. |
| Android keyboard shortcut bar | Available | Not available yet. |
| Rotate the extended display with device orientation | Automatic | Automatic rotation is not available yet. |
| Restore windows to the tablet after reconnecting | Available with GNOME Helper | Not available yet. |
| Show your device's screen in a window on the computer | Available | Not available yet. |
| Open the device's files on the computer | Available | Not available yet. |

#### Connect from Android

1. On Windows 10/11 x64, install ExtendX using the installer above and open it from the
   Start menu. For a source checkout, install
   [Python 3.12](https://www.python.org/downloads/windows/) with the Python launcher and
   double-click [ExtendX.cmd](packaging/windows/ExtendX.cmd). The source launcher's first
   run downloads the Python dependencies and FFmpeg into `build\windows`, then the
   **ExtendX window** opens: start and stop sharing, allow a device, set up the separate
   screen, and change settings without touching a terminal. Passing any flag runs the
   console host instead, so every option below still works.
2. Click **Start Sharing**. Connect both devices to the same private Wi-Fi network or use
   USB tethering. If Windows Firewall prompts you, allow access on private networks. In the
   Android app, select **Mirror** and tap your PC. You can also enter an IP shown in the
   ExtendX window.
3. Click **Allow** in the PC window and enter its six-digit PIN on Android. Click
   **Don't Allow** to decline. With the console host, press **Y** or **N** instead.
   Paired devices can reconnect while the host is running.

The window has a **Touch Input** switch for mouse control, and a **Set Up…** button for the
separate screen (**Turn On…** if the driver is installed but its screen is off). Pick
**Extend** or **Mirror** in the app on your device; the PC follows. Only one window opens at
a time. Everything it does is also a flag on the console host.

The default is view only. Turn on **Touch Input** to control the mouse with taps and drags,
and click **Stop Sharing** to stop. With the console host, use
`.\packaging\windows\ExtendX.cmd --allow-input` and press **Ctrl+C** to stop.
See the [Windows host instructions](docs/BUILDING.md#windows-host)
for troubleshooting and tests.

The host lists every display it can see when it starts. To use one that is not the primary,
pass `--display DISPLAY2`, `--display 2`, or part of its adapter name. `--no-extend` keeps the
host on your real screen even when a virtual display is available.

#### Extend on Windows

Windows has no API that creates a monitor, so a separate screen needs a **virtual display
driver**. ExtendX does not ship one, but it can install one for you: click **Set Up…** in
the ExtendX window and approve the Windows Administrator prompt. For a source checkout,
you can also run this from an **Administrator** PowerShell in the project root:

```powershell
.\packaging\windows\ExtendX.cmd --setup-display --panel 2944x1840
```

Use your device's own screen resolution for `--panel`; leave it out if you don't know it and
ExtendX will tell you the exact command to run later. This downloads the pinned release of
[Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) (MIT),
checks its SHA-256 and its Authenticode signature against the publisher ExtendX expects,
shows you each step, and asks before it changes anything. Add `--dry-run` to see everything
it would do and change nothing. ExtendX is not affiliated with that project; please report
driver problems to it directly.

Then start ExtendX. It reports `Can extend onto DISPLAY2 …` and the Android app offers
**Extend display**. ExtendX sizes that display to your device's panel, so the picture
arrives at native resolution instead of being scaled, and puts the size back when the
device disconnects. Your real screens are never changed. Arrange where the screen sits in
**Settings → System → Display** and drag windows onto it.

Prefer to install a driver yourself? Any driver that adds a monitor Windows can see works,
including [virtual-display-rs](https://github.com/MolotovCherry/virtual-display-rs) (MIT).
Turn one of its monitors on and ExtendX will find it. If no virtual display is on, the host
says so and the app offers mirroring only.

On **Windows on ARM** this driver cannot be installed: Windows on ARM accepts only
Microsoft-signed driver packages. Mirroring works there as usual.

**For a wired connection**, plug in a data cable and enable **USB tethering** on Android.
Start the host with `.\packaging\windows\ExtendX.cmd --usb`. Select the PC labeled
**USB tethering** in the app or enter the IP shown in the terminal. This mode waits
for the cable, keeps the stream off Wi-Fi and uses higher video quality. USB debugging
is optional and can stay off.

### Linux requirements

- **Computer:** GNOME on **Wayland**. The `.deb` targets **Ubuntu 24.04+ / Debian 13+ on amd64**.
- **Device:** an Android phone or tablet running **Android 7.0+**.
- **Connection:** a data-capable USB cable or the same Wi-Fi network.
- **Libraries:** the `.deb` installs everything ExtendX needs. To show your device's screen
  on the computer (Ubuntu only, see [below](#show-your-device-on-the-computer)), also install
  **`gstreamer1.0-gtk4`** (draws the picture on the graphics card) and
  **`gstreamer1.0-libav`** (decodes the sharpest H.264 profile on any computer). `apt` adds both when it
  installs recommended packages, but check, since some systems turn that off.

Development testing has been on Ubuntu 26.04 with GNOME 50. Other desktops and X11 are not
supported yet; [compatibility reports](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=compatibility_report.yml) help us document what works.

### 1. Download and install

| Install on | Current download |
| --- | --- |
| Android phone or tablet | [**ExtendX-0.6.0.apk**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/ExtendX-0.6.0.apk) |
| Windows 10/11 x64 computer | [**ExtendX-Setup-0.1.0.exe**](https://github.com/Rahulbeniwal26119/extendx/releases/download/windows-v0.1.0/ExtendX-Setup-0.1.0.exe) (unsigned; [setup guide](docs/WINDOWS.md)) |
| Linux computer | [**extendx_0.6.0_amd64.deb**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/extendx_0.6.0_amd64.deb) |
| Windows file integrity | [**SHA256SUMS**](https://github.com/Rahulbeniwal26119/extendx/releases/download/windows-v0.1.0/SHA256SUMS) |
| Android/Linux file integrity | [**SHA256SUMS**](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/SHA256SUMS) |

Windows has its own version: [v0.1.0](https://github.com/Rahulbeniwal26119/extendx/releases/tag/windows-v0.1.0).
Android and Linux share one version, now v0.6.0; their files and checksums are in the
[v0.6.0 release](https://github.com/Rahulbeniwal26119/extendx/releases/tag/v0.6.0).

Install the Linux package:

```bash
sudo apt install ./extendx_0.6.0_amd64.deb
sudo apt install gstreamer1.0-gtk4 gstreamer1.0-libav   # for showing your device here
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

### Show your device on the computer

Use your phone from your desk: its screen opens in a window on the computer, and the
computer's mouse and keyboard control it.

> **Ubuntu only.** This feature is for Ubuntu 24.04 or newer with GNOME, and has been tested
> on Ubuntu 26.04. Other distributions and desktops aren't supported yet.

<p align="center">
  <img src="docs/screenshots/desktop-device-window.webp" width="760" alt="A window on the Ubuntu desktop titled My Tablet, 2944 × 1840, showing an Android tablet's home screen at full resolution, with Back, Home and Recent apps buttons, a sound toggle and a menu in its title bar">
</p>

1. On the device, open ExtendX, choose **Show this device on the computer** under
   **Display mode**, and tap your computer.
2. Android asks to start recording or casting. Choose the entire screen (or one app) and
   tap **Start**. The window opens on the computer. (To skip this question, see
   [Set up the device with adb](#set-up-the-device-with-adb).)
3. To use the mouse and keyboard, turn on **ExtendX: control from the computer** once in the
   device's **Settings → Accessibility** (ExtendX's sharing screen has a button for it).
   Android may say the setting is restricted, because ExtendX didn't come from an app store:
   open **App info**, tap **⋮**, choose **Allow restricted settings**, and try again.
   You can also turn it on [with adb](#set-up-the-device-with-adb).

In the window: click to tap, drag to swipe, hold for a long press, and scroll with the wheel.
Right-click is Back and middle-click is Home; the buttons at the top do Back, Home and recent
apps. Typing goes into the text field in focus, and Escape is Back. Close the window to stop,
or tap **Stop** in the device's notification.

Press **F11** (or choose **Full Screen** in the menu) for only the device's screen: the title
bar and its buttons go away, and the pointer hides when it rests. Press F11 again to leave.

The picture is the device's full resolution, up to 4K, at up to 40 Mbit/s over USB and
20 Mbit/s over Wi-Fi. Sound from apps plays in the window too (Android 10 or newer, after
allowing ExtendX to "record audio": it hears only what apps play, never the microphone).

While it's shown here, the device's screen doesn't time out. To save its battery, choose
**Darken the Device's Screen** in the menu: the device's screen goes down to its dimmest while
the window stays bright (this needs the control setting from step 3).

You need these libraries on the computer for a sharp, smooth picture:

```bash
sudo apt install gstreamer1.0-gtk4 gstreamer1.0-libav
```

Without `gstreamer1.0-libav`, and without a hardware H.264 decoder that GStreamer can use,
the device falls back to a simpler H.264 profile that looks softer at the same bitrate.
Without `gstreamer1.0-gtk4`, the window converts every frame on the processor.

#### Set up the device with adb

If USB debugging is on, you can set the device up from the computer instead of tapping
through its settings. Install adb (`sudo apt install adb`), connect the device with a cable,
and run what you need:

```bash
# Share the screen without Android asking each time, and keep showing it after the
# device locks (Android 14 and newer stop screen sharing on lock otherwise)
adb shell appops set com.extendx.display PROJECT_MEDIA allow

# Allow the notification and the sound without asking
adb shell pm grant com.extendx.display android.permission.POST_NOTIFICATIONS
adb shell pm grant com.extendx.display android.permission.RECORD_AUDIO

# Turn on control from the computer (mouse and keyboard)
adb shell settings get secure enabled_accessibility_services
adb shell settings put secure enabled_accessibility_services com.extendx.display/.ControlService
adb shell settings put secure accessibility_enabled 1
```

The first command lets ExtendX start sharing the screen without asking you. ExtendX only
shares when you choose **Show this device on the computer**, but use it only on a device you
trust it on. To undo it, run `adb shell appops set com.extendx.display PROJECT_MEDIA default`.

The control setting holds every accessibility service that is turned on. If the `get` line
prints anything other than `null`, put that list, a colon, then
`com.extendx.display/.ControlService` in the `put` line, or turn the setting on in
**Settings → Accessibility** instead. Otherwise your other accessibility services are turned
off. Uninstalling ExtendX forgets all of these settings.

### Open your device's files on the computer

While your device is connected as a display, its storage can open in **Files** on the
computer, over the same cable or Wi-Fi and the same encrypted connection. The display keeps
working while you copy.

<p align="center">
  <img src="docs/screenshots/desktop-device-files.png" width="760" alt="GNOME Files showing a tablet's storage (Alarms, Android, DCIM, Documents, Download and more) as a location in the sidebar, while copying an 11.5 GB video from it at 33.9 MB/s">
</p>

1. On the device, tap **⚙ → Files on the computer → On**.
2. The first time, Android asks you to allow ExtendX to **manage all files** (Android 11 or
   newer). Turn it on, come back, and connect again.
3. Your device's storage opens in **Files** on the computer, and **Open Device Files**
   appears in the ExtendX window. Browse, open, drag files in or out, rename and delete.

Turn it off from the same menu, or disconnect: the location goes away from Files. Files
copied to the device show up in its Gallery and other apps right away. Deleting from the
computer deletes for good; there is no trash on the device. Copies run at about 34 MB/s
over a USB 2.0 cable, a little below the cable's limit, since the picture shares it.

Only this computer can open the files: they are served on `127.0.0.1` at an address with a
random secret, made new for each connection. To never offer devices' files on this computer,
start the host with `--no-files`.

## Screenshots

<table>
  <tr><th>Desktop connection</th><th>Choose a mode and your computer on Android</th></tr>
  <tr>
    <td align="center"><img src="docs/screenshots/desktop-connected.png" width="280" alt="Desktop app showing a USB display connection"></td>
    <td align="center"><img src="docs/screenshots/android-start.png" width="440" alt="The Android app's start screen: Extend, Mirror and Show this device on the computer as display modes, with the computer on the USB cable ready to connect"></td>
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
  <tr><th colspan="2">The other way round: your tablet in a window on the computer (Ubuntu)</th></tr>
  <tr>
    <td align="center"><img src="docs/screenshots/desktop-sharing.png" width="280" alt="The ExtendX desktop app showing My Tablet: 2944 × 1840, H.264 High, via USB cable, 60 fps, with a Stop Showing button"></td>
    <td align="center"><img src="docs/screenshots/desktop-device-window.webp" width="560" alt="A window on the Ubuntu desktop showing an Android tablet's home screen at its full 2944 × 1840 resolution"></td>
  </tr>
  <tr><th colspan="2">Your tablet's files in GNOME Files, copying at 33.9 MB/s over the USB cable</th></tr>
  <tr>
    <td colspan="2" align="center"><img src="docs/screenshots/desktop-device-files.png" width="640" alt="GNOME Files showing a tablet's storage as a sidebar location while copying an 11.5 GB video from it at 33.9 MB/s"></td>
  </tr>
  <tr><th colspan="2">Show one window: pick it from previews of your open windows</th></tr>
  <tr>
    <td colspan="2" align="center"><img src="docs/screenshots/android-window-picker.jpg" width="640" alt="The Android app's window picker: previews of the computer's open windows, including Visual Studio Code, a browser on the ExtendX GitHub page, a terminal and the ExtendX desktop app"></td>
  </tr>
</table>

Desktop screenshots use demo data; performance counters are illustrative, not benchmarks.
Android screens were captured from the app; the pen screenshot is a live capture from a
Lenovo Tab (TB373FU) over USB, as is the portrait terminal. The device window shows that
tablet's real home screen, played through the ExtendX viewer. The Files screenshot is a real
copy from that tablet over USB; its speed is measured, not illustrative. See the [full gallery and image credits](docs/screenshots/README.md).

## Frequently asked questions

**Can it mirror my screen?** Yes. By default ExtendX adds an independent monitor; choose
**Mirror** on the app's start screen, or tap **⚙ → Mode → Mirror screen** while connected, to show
your computer's primary screen instead. The picture keeps the
computer's shape and is scaled down to fit the device, so you may see black bars. The app remembers
your choice. To mirror a different monitor, run the host with `--mirror-monitor <connector>`.

**Does it work on Windows, macOS, KDE, or X11?** Windows 10/11 has a
[preview](#windows-preview) installer: mirroring works on its own, and extending
works with a [virtual display driver](#extend-on-windows). GNOME on Wayland needs no extra
driver. The experimental macOS host can run from source or a [locally built DMG](docs/BUILDING.md#macos-host-experimental).
Touch Input is optional and off by default on Mac. KDE and X11 are unsupported. Showing your device on the computer is Ubuntu
only for now.

**Why is the mirrored picture softer than my tablet's screen?** Mirroring can only send the
pixels your computer's display has. If your tablet's panel is larger than that screen, it
stretches the picture, and asking for a bigger resolution in the app cannot add detail.
Extending avoids this: the display is created at your device's own resolution. On Windows
that needs a [virtual display driver](#extend-on-windows).

**Can my device's screen be off while it's shown on the computer?** Not completely. When
Android turns its screen off, it stops drawing it, so there is nothing to show. Instead,
ExtendX keeps the screen from timing out while it's shown, and **Darken the Device's Screen**
in the window's menu turns it down to its dimmest. Switching the panel fully off while it
keeps drawing takes system-level access that Android doesn't give apps.

**What happens when I press the power button?** The device locks, and Android 14 and newer
stop every screen capture when that happens. ExtendX keeps the connection and the window
open, and the window says the device is locked. Turn the device on and unlock it: ExtendX
asks to share again (Android asks every time), tap **Start**, and it carries on in the same
window. After 10 minutes locked, it ends. If you [allowed it with adb](#set-up-the-device-with-adb),
sharing doesn't stop when the device locks, and the window shows the device again as soon as
it turns on.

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

See [Building from source](docs/BUILDING.md) for setup instructions, including the experimental
macOS host. On pushes to `main` and pull requests, CI builds the Linux package, Windows
installer, macOS app and Android debug APK. It tests the Windows and macOS hosts with
generated video and checks installing, updating and uninstalling on Windows.
Signed Android release APKs are built locally.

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
