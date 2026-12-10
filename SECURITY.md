# Reporting a security issue

Send suspected security vulnerabilities privately to **Rahul Beniwal** at
[rahulbeniwal18112002@gmail.com](mailto:rahulbeniwal18112002@gmail.com).
Include the affected version or commit, relevant Linux/GNOME and Android versions,
connection type, reproduction steps, and the possible impact. Do not include passwords,
private signing keys, pairing keys, or unrelated personal information.

Keep sensitive exploit details out of public issues while the report is being reviewed.
For ordinary installation and connection questions, use the
[support template](https://github.com/Rahulbeniwal26119/extendx/issues/new?template=question.yml).

## Current security boundaries

- Pairing uses a PIN, followed by an HMAC challenge–response for paired devices.
- Video transport is currently **not encrypted**. Use a USB cable for private work and
  use Wi-Fi on networks you trust.
- `--no-pairing` disables authentication and is intended for trusted testing setups.
- Paired-device data in `trusted.json` and Android signing credentials are private.

These are documented limits of the current implementation. Reports about new weaknesses
within those boundaries are welcome. See the [README](README.md) for supported platforms.
