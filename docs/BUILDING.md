# Build ExtendX from source

Run these commands from the repository root after cloning it. CI uses JDK 21 for Android.

For the Linux host:

```bash
sudo apt install gcc pkg-config libpipewire-0.3-dev libgstreamer1.0-dev \
    libgstreamer-plugins-base1.0-dev python3-gi python3-cryptography gir1.2-gstreamer-1.0 \
    gir1.2-gtk-4.0 gir1.2-adw-1 gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly gstreamer1.0-pipewire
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

For Android, open `android/` in Android Studio, or use a compatible JDK and Android SDK:

```bash
cd android
./gradlew assembleDebug
```

The project uses AGP 9.5, Gradle 9.9, compileSdk 36, and minSdk 24. To build a **release
signed with an existing JKS**, follow [Signing the Android app](SIGNING.md), then run
`./release.sh apk`. To build both the `.deb` and signed APK with checksums, run `./release.sh`.
See [Releasing](RELEASING.md) for the GitHub workflow.

See [Contributing](../CONTRIBUTING.md) for verification and pull-request guidance.
