# Troubleshooting and command-line use

- **USB does not connect:** use a data cable, open the desktop app, and check the approval prompts on both devices. With a source install, install the USB permission rule using the commands in [Build from source](BUILDING.md).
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

Mirroring shows the primary monitor by default. `--mirror-monitor eDP-1` picks another one by
connector name: `ls /sys/class/drm` lists them, for example `card1-eDP-1` is `eDP-1`.
`--mirror` mirrors for every device, whatever the app asks. Mirroring needs the native
capture helper; without it, ExtendX falls back to adding a display.

## Still stuck?

[Open a support question](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=question.yml) with your ExtendX version, Linux distribution, GNOME version, Android model/version, and connection type. For reproducible failures, use the bug-report template. Remove hostnames, serial numbers, private addresses, pairing keys, and unrelated content before sharing logs or screenshots.
