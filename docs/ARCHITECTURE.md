# How ExtendX works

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

The connection is encrypted end to end between the Python host and the Android app, so the USB
bridge only relays encrypted bytes. See [SECURITY.md](../SECURITY.md) for the handshake.

In mirror mode the host records an existing monitor (`RecordMonitor`) instead of creating
one. The capture helper scales the picture down to fit the device's chosen resolution,
keeping the monitor's aspect ratio, and scales cursor updates to match. Touches are mapped back
to the monitor's own pixels. The Android app can switch modes on a live connection; the host
restarts the stream and sends a new size.

On Windows, [the console host](../host/extendx_windows.py) reads each monitor's physical
pixel bounds from Win32 through [extendx_display.py](../host/extendx_display.py), which also
sets resolutions and maps monitors to DXGI outputs. FFmpeg uses Desktop Duplication
(`ddagrab`) when the chosen monitor is an output of DXGI adapter 0, because `ddagrab` counts
outputs within that adapter and ignores a request for another one. Otherwise, or if
Duplication fails, `gdigrab` captures the monitor's rectangle, using negative offsets for a
monitor left of or above the primary one. When the client supports the cursor overlay and Windows
provides pointer metadata, [extendx_cursor.py](../host/extendx_cursor.py) sends
position and shape changes separately. Otherwise FFmpeg includes the pointer.
The default CPU path uses bicubic scaling and x264 High Profile without B-frames.
It keeps three repeats after motion to refine text, then skips most duplicates.
Keyframe intervals count encoded pictures so a still screen keeps its quality.
NVENC is optional. FFmpeg reports each packet's size and
keyframe flag before writing the bytes, so the host can forward a complete frame
immediately. Resizing or changing frame rate restarts the FFmpeg process and keeps
the encrypted session open. Taps and drags can optionally drive the mouse.

Windows USB tethering uses the same encrypted TCP connection as Wi-Fi. The host
matches the local IPv4 interface to its USB RNDIS or NCM driver. On a tethered
connection it lowers the x264 CRF from 19 to 15 and raises the peak bitrate
limit to 40 Mbit/s at 60 FPS or 64 Mbit/s at 120 FPS. In `--usb` mode it binds
both TCP and UDP to the tether address, sends discovery beacons to the subnet
broadcast and the tablet's DHCP address, and waits for a new address on unplug.

Windows has no API that creates a monitor, so extending relies on an indirect display
driver (IddCx) that the user installs. Such a driver appears as a display adapter with no
graphics hardware behind it. These enumerate in several ways and share no common prefix: as
a root device (`ROOT\`), or as a child of the driver's own virtual bus, which reports a bare
`VID_` hardware ID. ExtendX recognises the hardware instead, treating any adapter that is
not `PCI\` or `ACPI\` as virtual, and claims the first attached, non-primary monitor on one,
preferring a driver whose only purpose is adding a display over an adapter that might belong
to a dock or to another screen-sharing app. It picks the listed mode closest in shape to the
device's panel, applies it with `ChangeDisplaySettingsEx`, and streams those pixels
unscaled, so the device shows native resolution rather than a fitted picture. The previous
mode is restored when the device disconnects, and the user's real displays are never
touched. A virtual display is its own DXGI adapter, which keeps extending on `gdigrab`.
Mode switches reselect the display and restart FFmpeg on the live connection.

On macOS, [the host](../host/extendx_mac.py) drives a Swift helper,
[extendx-mac](../host/macos/extendx-mac.swift). Its `display` command adds a virtual display
with the private `CGVirtualDisplay` API, HiDPI so it looks like half its pixels, and resizes
it in place when the device turns, so windows stay on it. Its `capture` command records a
display with ScreenCaptureKit and encodes H.264 with VideoToolbox's low-latency rate control,
writing the Linux helper's message format. It stays up for the whole session and switches
size, frame rate or display on a `stream` line, because the first encoder of a process takes
up to two seconds to start and later ones a millisecond. A new ScreenCaptureKit stream always
opens with a picture, so every switch reaches the device at once, and the last picture is
encoded again a few times after the screen stops changing so text sharpens. The helper polls
the pointer at 120 Hz while it moves and 20 Hz after one second at rest. It sends the
pointer shape as an image for the device to draw. The `audio` command
reads the Mac's sound through a Core Audio process tap, muting the Mac meanwhile. macOS has no
touch injection, so the host turns touches into mouse, click-count and pixel-scroll events
with CoreGraphics. [extendx-usb](../host/macos/extendx-usb.c) is the usbfs bridge redone with
IOKit; it addresses devices by their USB location.

All hosts use [extendx_protocol.py](../host/extendx_protocol.py) for LAN discovery,
pairing, encrypted records, frame acknowledgements and bounded video queues. Windows
requires local approval before showing a new device's PIN, and advertises
`["extend", "mirror"]` in the stream header only when a virtual display is available,
`["mirror"]` otherwise. The optional `touch` field defaults to enabled
for compatibility with previous hosts.

## The other way round: the device's screen on the computer

```text
Android                                      Linux
┌───────────────────────┐                ┌──────────────────────────┐
│ MediaProjection       │  USB / Wi-Fi   │ extendx_host.py          │
│ → hardware H.264      ├───────────────►│ → extendx_viewer.py      │
│ Sound (Android 10+)   ├───────────────►│   GTK 4 window, GStreamer│
│ ControlService        │◄───────────────┤ Mouse and keyboard       │
└───────────────────────┘                └──────────────────────────┘
```

With `"share": true` in its hello, the device's session runs the other way round after the
same handshake and pairing. `ShareService`, a foreground service, holds Android's screen
capture; `ShareSession` encodes the screen with MediaCodec and sends the frames, plus the sound
apps play, in the host's frame format. The host acks each frame (the device keeps at most four
in flight) and passes the stream to `extendx_viewer.py`, a separate GTK 4 process, because the
host itself has no GTK. The viewer decodes with GStreamer and sends the mouse and keyboard back
as the host's 11-byte input messages. On the device, `ControlService`, an accessibility service
the person turns on, turns them into gestures, global actions (Back, Home, …) and typing. No
monitor is added on the computer, and a shown device doesn't replace the device used as a
display.

## The device's files on the computer

```text
GNOME Files ──dav://──► extendx_files.py ══ the display's session ══► FileServer.kt ──► storage
   (gvfs)    127.0.0.1   WebDAV server      (USB cable or Wi-Fi,       (Android)
                                             encrypted)
```

A device whose hello says `"files": true` can serve its storage over the display's session.
When the person turns it on (`MSG_FILES`), [extendx_files.py](../host/extendx_files.py) starts
a small WebDAV server on `127.0.0.1` with a random token in every path, and asks gvfs to mount
it, so it appears in GNOME Files. Each WebDAV request becomes requests to the device: frames
with `FLAG_FILE` carry a JSON request (and the bytes of a write); the device answers with
`MSG_FILE`, the one device-to-computer message with a body. Files are copied in 256 KiB
pieces, short enough that a piece never holds up the picture for long, with eight in flight
each way. Uploads go to a hidden `.extendx-part` file that is renamed into place at the end,
so an interrupted copy never leaves half a file under the real name.

On Android 11 and newer, shared storage goes through the media provider, which makes every
open and lookup cost milliseconds. `FileServer` therefore keeps files open between pieces
(and reads and writes them by position, from four threads at once), answers "what is this"
with a single `stat()`, and checks paths by their parts rather than on disk. That took a copy
from about 12 MB/s to about 34 MB/s over USB 2.0, close to what the cable carries next to the
video.

| Path | Purpose |
| --- | --- |
| [`host/`](../host/) | Shared protocol, Windows display control, Windows and GNOME hosts, Linux desktop app and native helpers |
| [`android/`](../android/) | Android app and Gradle wrapper |
| [`packaging/`](../packaging/) | Debian package, desktop entry, service, and udev rule |
| [`docs/`](./) | Signing, releases, and screenshots |
