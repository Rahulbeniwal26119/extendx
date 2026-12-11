# Changelog

## 0.4.0 — 2026-12-11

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
