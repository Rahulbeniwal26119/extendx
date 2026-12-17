# Contributing to ExtendX

Focused bug fixes, compatibility reports, documentation, and accessibility improvements
are welcome. For larger changes, open an issue with the intended behavior first.

## Report a problem

Include the Linux distribution, GNOME version, Wayland session, Android version, device
model, and connection type. Describe the steps, expected result, and actual result.
For USB problems, mention whether each approval prompt appeared and whether another data
cable works. For Wi-Fi problems, mention whether manually entering the computer's address
works.

Use the [bug report](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=bug_report.yml)
or [compatibility report](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=compatibility_report.yml)
template. For usage help, see [SUPPORT.md](SUPPORT.md). Send sensitive security reports using
[SECURITY.md](SECURITY.md).

Attach the relevant part of `extendx logs`, or run the source host with `--stats`. Remove
hostnames, usernames, device serial numbers, IP addresses you do not want to share, and
unrelated application content. Never share keystores, passwords, `trusted.json`, or pairing
keys. Use generic data when adding screenshots; include credits for third-party imagery.

## Develop and check

Follow the [source build instructions](docs/BUILDING.md), then run the checks
relevant to your change:

```bash
host/capture/build.sh
python3 -m py_compile host/extendx_protocol.py host/extendx_files.py host/extendx_host.py host/extendx_app.py host/extendx_viewer.py
packaging/build-deb.sh
```

For Android:

```bash
cd android
./gradlew assembleDebug
```

Debug builds do not need a release key. For signed builds, see [Signing](docs/SIGNING.md).
CI builds Linux and Android on Ubuntu and checks the Windows and macOS hosts on their
respective platforms. See the [macOS checks](docs/BUILDING.md#macos-host-experimental)
to run the generated video tests locally. Check the affected behavior on the target desktop
and a real Android device too.

Keep pull requests small. Explain the trigger, resulting behavior, and validation. For
streaming changes, check connection, reconnection, resize, and disconnect using the affected
transport. For UI changes, include screenshots with generic data.

Contributions are distributed under [GPL-3.0-or-later](LICENSE).
