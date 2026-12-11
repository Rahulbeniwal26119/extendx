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

| Path | Purpose |
| --- | --- |
| [`host/`](../host/) | Python host, GTK4/libadwaita app, and native capture/USB helpers |
| [`android/`](../android/) | Android app and Gradle wrapper |
| [`packaging/`](../packaging/) | Debian package, desktop entry, service, and udev rule |
| [`docs/`](./) | Signing, releases, and screenshots |
