# Troubleshooting and command-line use

- **USB does not connect:** use a data cable, open the desktop app, and check the approval prompts on both devices. With a source install, install the USB permission rule using the commands in [Build from source](BUILDING.md).
- **Wi-Fi discovery does not find the computer:** try its address manually. If you use UFW, allow `7860/tcp` for the stream and `7861/udp` for discovery on your trusted network. Guest Wi-Fi may isolate devices.
- **Choose your refresh rate:** enable the desired refresh rate in Android's system display settings, then choose it in ExtendX. Actual frame rate depends on the computer, encoder, device, and connection.
- **Choose an encoder:** x264 on the CPU is the default. `--encoder nvh264enc` selects NVIDIA NVENC when available; an active NVENC session can keep the GPU awake.
- **Pen pressure does not work (the pen acts like a finger):** ExtendX needs access to
  `/dev/uinput` to create its virtual pen. The `.deb` installs a udev rule for this. From source,
  click **Enable…** next to **Pen Pressure** in the ExtendX window (it asks for your password
  once), or install the rule as in [Build from source](BUILDING.md); then reconnect the device. The host log says
  `pen: pressure and tilt enabled` when it works. While the pen is near the screen, finger touches
  are ignored so your palm can rest on it. If you mapped "ExtendX Pen" to one monitor in GNOME's
  Wacom Tablet settings, set it back to all displays.
- **The pointer disappears, freezes or shows only in part on the device:** update the Android app
  to 0.4.0 or newer, and turn on **GNOME Helper**: in the computer's ExtendX window, click
  **Turn On** next to **GNOME Helper**, then log out and back in once. GNOME 50 (Ubuntu 26.04)
  often stops sending the pointer's position for ExtendX's display; the helper sends it instead.
- **Windows don't go back to the device when it reconnects:** that is also GNOME Helper's job.
  Check its row in the ExtendX window says "On". It moves only windows that stayed open, and
  it forgets them when you log out. GNOME Helper is listed in GNOME's **Extensions** app as
  **ExtendX GNOME Helper**; if that app shows an error for it, your GNOME version may be newer
  than this ExtendX supports, so update ExtendX.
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

Mirroring shows the primary monitor by default. `--mirror-monitor eDP-1` picks another one by
connector name: `ls /sys/class/drm` lists them, for example `card1-eDP-1` is `eDP-1`.
`--mirror` mirrors for every device, whatever the app asks. Mirroring needs the native
capture helper; without it, ExtendX falls back to adding a display.

## Windows

The Windows host prints the displays it can see when it starts. See
[Extend on Windows](../README.md#extend-on-windows) for the virtual display driver that
extending needs, and the [Windows host instructions](BUILDING.md#windows-host) for the
flags below.

- **The Android app doesn't offer "Extend display":** the host found no virtual display
  that is turned on, so it advertises mirroring only. Run
  `.\packaging\windows\ExtendX.cmd --setup-display` from an Administrator terminal to
  install one, then reconnect. The host's startup message says which case you are in.
- **"Installing a driver needs Administrator":** right-click PowerShell, choose **Run as
  administrator**, and run the `--setup-display` command again. Add `--dry-run` first to
  see what it would do.
- **Setup stops with "does not match the hash" or "not the publisher ExtendX pinned":**
  the download was not the package ExtendX expects, and nothing was installed. Retry; if it
  keeps happening, the pinned release has changed and the pin needs updating.
- **The picture is still scaled while extending:** the driver has no mode matching your
  device's screen. The host prints the exact command, which looks like
  `--setup-display --panel 2944x1840`. Restart the driver or reboot afterwards.
- **Windows on ARM can't install the driver:** Windows on ARM accepts only Microsoft-signed
  driver packages, and this one is not. Mirroring still works.
- **"<driver> is installed but all of its monitors are off":** turn a monitor on in that
  driver's own control app. A driver alone adds nothing for ExtendX to draw on.
- **Extending falls back to mirroring with "offers no usable resolution":** the driver
  lists no mode ExtendX can use. Add one near your device's panel size in the driver's
  settings, then reconnect.
- **The mirrored picture is soft, and a larger resolution in the app changes nothing:**
  mirroring can only send the pixels the captured display has. A device with a larger
  panel stretches them. Extend instead, which creates the display at your device's own
  resolution.
- **The extended screen is in the wrong place:** that is Windows' display arrangement, not
  ExtendX. Drag it where you want in **Settings → System → Display**.
- **"The display changed or capture stalled":** something resized or removed the captured
  display. Reconnect from the device. ExtendX only resizes the virtual display it extends
  onto, and puts it back when you disconnect.
- **Sharing the wrong screen:** choose it under **Screen to Share** in the window, or pass
  `--display` with a device name (`DISPLAY2`), a number (`2`), or part of the adapter's name.
- **A setting in the window seems to do nothing:** touch, encoder, frame rate and screen are
  read when sharing starts. The window says so; stop and start sharing to apply them.
- **The window doesn't open, or opens in a browser tab:** it needs Microsoft Edge or Chrome
  for its own window and falls back to your default browser. It is an ordinary local page
  either way, so a tab works the same.
- **Changes to the host don't take effect:** a host started earlier keeps running the code it
  was started with. Stop sharing in the window, or close the old terminal, and start again.

## Still stuck?

[Open a support question](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=question.yml) with your ExtendX version, Linux distribution, GNOME version, Android model/version, and connection type. For reproducible failures, use the bug-report template. Remove hostnames, serial numbers, private addresses, pairing keys, and unrelated content before sharing logs or screenshots.
