# Changelog

## Unreleased

### New

- **Your device's files on the computer.** While your phone or tablet is connected as a
  display, its storage can open in **Files** on the computer, over the same USB cable or
  Wi-Fi and the same encryption: browse, open, copy both ways, rename and delete. Turn it on
  with **⚙ → Files on the computer** (Android asks once to allow access to all files).
  The ExtendX window gets an **Open Device Files** button. About 34 MB/s over USB 2.0,
  while the display keeps working. Update both apps.

### Fixed

- **Disconnecting with sound on the device could leave the device's monitor behind.**
  Stopping the sound could hang when nothing was playing, and that held up removing the
  monitor until ExtendX was restarted.

## 0.5.0

### New

- **Show your phone or tablet on the computer (Ubuntu only).** The other way round: your device's screen
  opens in a window on the computer, with its sound. On the device, choose **Show this
  device on the computer** on the start screen and tap your computer, then allow Android to
  share the screen (the whole screen, or one app). The window turns when you turn the
  device. Close the window, or tap **Stop** in the device's notification, to end it.
  Same pairing, USB cable or Wi-Fi, and encryption as a display. Update both apps.
- **Use it with the computer's mouse and keyboard.** Click to tap, drag to swipe, hold for a
  long press, scroll with the wheel or touchpad, right-click for Back and middle-click for
  Home. The window's buttons do Back, Home and recent apps, and its menu opens
  notifications, quick settings, the power menu and the lock screen. Typing goes into the
  text field in focus; Ctrl+A, Ctrl+C, Ctrl+V and Ctrl+X work there. Turn this on once on
  the device in **Settings → Accessibility → ExtendX: control from the computer**. Without
  it, the window is view-only.
- **A sharp picture.** The device sends its screen at its full resolution (up to 4K), with
  H.264 High profile when the computer can play it, at up to 40 Mbit/s over USB and
  20 Mbit/s over Wi-Fi. For the smoothest window, also install `gstreamer1.0-gtk4` and
  `gstreamer1.0-libav`.
- **Immersive full screen.** F11 shows only the device's screen: no title bar or buttons,
  and the pointer hides when it rests.
- **The device's screen stays on while it's shown,** and **Darken the Device's Screen** in
  the window's menu turns it down to its dimmest to save battery. If the screen is turned
  off anyway, the window says so.
- **A tidier start screen on Android.** The display modes have icons and a clear check
  mark, computers show a USB or Wi-Fi icon, and the help sections fold away under
  **Help and tips** ("How to connect" stays open until the device has paired once).
- **The desktop app shows a device that's showing its screen here:** its size, link and
  frame rate, with **Stop Showing** to close just that window.
- **Carry on after locking.** Android stops screen captures when the device locks. ExtendX
  now keeps the connection and the window: unlock the device, tap **Start**, and it carries
  on in the same window, with no reconnecting or PIN.
- **The Android app works with the Windows host.** It offers only the modes the Windows
  host supports, stays view-only when the host doesn't take touch, hides options that
  need GNOME, and explains why a request to extend was turned down.

## Windows 0.1.0

First Windows release. Use the existing signed
[Android v0.4.0 app](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.4.0/ExtendX-0.4.0.apk)
as the companion. Android client improvements in this source tree will be included in a
future signed Android release.

**Windows installer signing:** `ExtendX-Setup-0.1.0.exe` is currently unsigned. SmartScreen
may offer **More info → Run anyway**; Smart App Control or managed PC policies can block it
entirely. Installing for only your account does not bypass those checks. See the
[Windows setup guide](https://github.com/Rahulbeniwal26119/extendx/blob/windows-v0.1.0/docs/WINDOWS.md)
for installation, pairing, verification and source launch instructions. ExtendX is free
and open source under GPLv3; no paid license or activation key is needed.

### New

- **Use your device as a separate screen from Windows.** Windows has no way to create a
  monitor on its own, so this needs a virtual display driver, which you install once; see
  **Extend on Windows** in the README for two open-source choices. Turn one of its monitors
  on, start ExtendX, and pick **Extend display** on your device. ExtendX sets that display
  to the size closest to your device's own panel, so the picture arrives at native
  resolution instead of being scaled, and puts the size back when you disconnect. Your real
  screens are never changed. Arrange where it sits in **Settings → System → Display** and
  drag windows onto it. You can switch between extending and mirroring while connected.
- **A Windows installer.** Each release now includes `ExtendX-Setup-<version>.exe`. It
  installs for your account only, with no Administrator prompt and no Python to install,
  adds ExtendX to the Start menu with its icon, and uninstalls from Settings → Apps.
- **A window on Windows, instead of a terminal.** Double-click `ExtendX.cmd` and the ExtendX
  window opens: start and stop sharing, allow a device and see its PIN, set up the separate
  screen, pick which screen to share, and change touch, encoder and frame rate. It looks and
  reads like the GNOME app. Nothing extra is installed to show it, and it listens only on
  this computer behind a token made fresh each run. Any command-line flag still runs the
  console host as before. Only one window opens: launching ExtendX again brings the open
  one to the front. Your device chooses Extend or Mirror each time it connects; the window
  only says whether a separate screen is ready, and learns your device's exact size the
  first time it connects. Changing touch, encoder, frame rate or screen while sharing
  restarts sharing so the change takes effect at once. It opens with no console window
  beside it, shows the ExtendX logo in its title bar and taskbar, and adds **ExtendX** to
  the Start menu the first time, so you can pin it. The icon is drawn at every size
  Windows uses, so it stays sharp in Start and on scaled displays.
- **One command sets up the separate screen.** `ExtendX.cmd --setup-display --panel
  2944x1840`, from an Administrator terminal, installs the virtual display driver extending
  needs and teaches it your device's exact resolution, so the picture is never scaled. It
  downloads one pinned release, checks its hash and its signature against the publisher
  ExtendX expects, shows every step, and asks before changing anything; `--dry-run` shows
  the lot and changes nothing. Not available on Windows on ARM, which accepts only
  Microsoft-signed drivers.
- **Choose which display to share on Windows** with `--display`: a device name
  (`DISPLAY2`), a number (`2`), or part of the adapter's name. The host lists what it finds
  when it starts. `--no-extend` offers mirroring only.

### Fixed

- **The Windows window did not show the pairing PIN after allowing a new device.** It
  now displays the six-digit PIN until pairing finishes, keeps it visible after reopening
  the window, and lets you cancel pairing from the dialog.
- **Mirroring looked soft on a high-resolution device, and picking a bigger resolution in
  the app did nothing.** Mirroring can only send the pixels your computer's display has, so
  a device with a larger panel stretches the picture. The app and the docs now say so, and
  **Extend display** gives you native resolution instead.
- **Installing the virtual display driver could leave it with no monitor.** The driver
  adds a monitor only when it finds its settings file, which setup did not always write.
  Setup now writes it, restarts the driver so it reads it, and fixes an install that is
  already in this state: click **Turn On** in the window. It no longer adds a second
  device for the driver when one exists. Windows also tends to make a new virtual
  monitor a copy of your main screen, or leave it off, so the device kept mirroring
  after picking Extend. ExtendX now turns the virtual display on as a screen of its own
  when your device picks Extend, and off again when it leaves; your other screens keep
  their layout. Setup keeps a checked copy of the driver, so running it again needs no
  internet, and a failed download says so plainly.
- **Extending was slow and torn, at around 12 fps.** The virtual display was always
  captured through GDI. It is usually an output of your graphics card, so it now uses
  Desktop Duplication like a real screen, and the window's encoder defaults to
  **Automatic**, which picks NVENC where there is one.
- **An extended screen had bars above and below on most tablets.** The driver offers
  only 16:9 sizes. Setup now adds your device's own size, learned when it first
  connects, plus common tablet sizes in both orientations, so the screen is filled.
  When the size is still missing, the window offers **Fit to Device** while extending.
- **The cursor on the device was in the wrong place, or missing, while extending** or
  sharing a screen other than the main one.
- **Turning on Touch Input while sharing did nothing** until sharing was restarted by hand.
- **Taps landed on the wrong monitor** when the shared display was not the primary one.
- **Desktop Duplication was switched off whenever a second monitor was connected**, which
  made mirroring slower than it needed to be. It is now used for any display that Windows
  reports on the main graphics adapter.

## 0.4.0

### New

- **Sound on your device.** Hear the computer's sound on your phone or tablet: choose
  **⚙ → Sound → This device**. While it's on, an "ExtendX" speaker is the computer's output;
  your usual speaker comes back when you switch back or disconnect. Works when extending and
  mirroring. Update both apps.
- **Show one window.** Put just one of the computer's windows on your device, like
  presenter notes, a video call or a document. It stays where it is on the computer; your
  device shows it fitted to its screen, and touch and the pen work inside it. Tap
  **⚙ → Mode → One window** and pick it from previews of your open windows. When that window closes, your device
  becomes a separate screen again. Needs GNOME Helper. Update both apps.

  <img src="https://raw.githubusercontent.com/Rahulbeniwal26119/extendx/main/docs/screenshots/android-window-picker.jpg" width="560" alt="The window picker on an Android tablet: previews of the computer's open windows">

- **GNOME Helper**, a small GNOME extension that comes with ExtendX. It keeps the pointer
  visible on your device (needed on GNOME 50 / Ubuntu 26.04), and moves windows that were on
  your device back to it when it reconnects, at the same place and size (maximized windows
  stay maximized), and lists your windows for **One window**. Only windows that are still
  open are moved. To turn it on: in the
  computer's ExtendX window, click **Turn On** next to **GNOME Helper**, then log out and back
  in once. GNOME's Extensions app lists it as **ExtendX GNOME Helper**.

### Fixed

- **The pointer could vanish on your device, or show only in part.** Two causes, both
  fixed:
  - The app drew the pointer where Android wasn't showing its window, so it disappeared
    away from where it last stopped. Update the Android app.
  - GNOME 50 (e.g. Ubuntu 26.04) often stops telling ExtendX where the pointer is on the
    device. With GNOME Helper on, ExtendX gets the position straight from GNOME instead.
    ExtendX also keeps the last real pointer picture when GNOME sends a blank one.

## 0.3.0

Portrait mode, and a fix for pairing over USB. Update **both** apps.

### New

- **Portrait mode.** Hold your device upright and the display on the computer turns tall,
  good for documents, code and chat. It follows how you hold the device (and respects the
  rotation lock). To keep one shape, choose **⚙ → Orientation → Landscape** or **Portrait**.
  When mirroring, the picture stays wide.

  <img src="https://raw.githubusercontent.com/Rahulbeniwal26119/extendx/main/docs/screenshots/android-portrait-terminal.jpg" width="320" alt="Tablet held upright showing a full-height terminal on a portrait extended display">

### Fixed

- **Pairing over USB could reject the right PIN.** After an earlier attempt was abandoned,
  its messages could stay on the cable, and the app checked the PIN against that old session.
  The app now ignores anything that doesn't answer its own connection.

## 0.2.0

A big update: mirror your screen, draw with a pen, use a shortcut bar, and everything is now
encrypted. Update **both** apps: the new Android app needs ExtendX 0.2.0 on the computer.

### New

- **Screen mirroring.** Choose **Extend** (a separate screen) or **Mirror** (the same picture
  as your main screen) on the app's start screen, or switch any time from **⚙ → Mode** while
  connected.
- **Pen with pressure.** A stylus draws with pressure and tilt, hovers, and uses its buttons
  and eraser. Your palm is ignored while you draw. Tested with Xournal++. The `.deb` sets
  this up; from source, click **Enable…** next to **Pen Pressure** in the ExtendX window.
- **Shortcut bar.** Ctrl, Shift, Alt, Super, Undo, Redo and Esc on the edge of the screen.
  Tap a key once for your next touch or pen stroke; press and hold to keep it on. Move it or
  hide it from **⚙ → Shortcut bar**.
- **Encryption.** Picture, cursor, touch and pen are encrypted (AES-256-GCM) with new keys
  every session, over Wi-Fi and USB. The pairing PIN also proves nobody is intercepting.

### Better

- **Faster typing response.** The tablet's video decoder now runs at full speed, so a single
  keystroke shows up immediately instead of waiting for the decoder to wake up.
- **Latency readouts.** The FPS overlay shows `decode N ms`; the computer's ExtendX window
  shows the link's round trip.
- **No pile-up of notifications** on the dock icon.

### After updating

- Each device asks for the PIN once more: pairings from 0.1.0 used an older, unencrypted
  method and are no longer accepted.
- If you run ExtendX from source, install `python3-cryptography`.

## 0.1.0

First release: use an Android phone or tablet as an extra monitor for GNOME on Wayland, over
USB or Wi-Fi, with touch input, PIN pairing and adjustable resolution and frame rate.
