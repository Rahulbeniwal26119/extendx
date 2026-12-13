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

- Each session starts with an ephemeral P-256 ECDH key exchange. Everything after the
  handshake (video, cursor, touch, pen, control messages) is encrypted and authenticated with
  AES-256-GCM, with separate keys per direction and counter nonces.
- Paired devices prove their pairing key with an HMAC over the handshake transcript, and the
  pairing key is mixed into the session keys, so an impostor computer can't read or send anything.
- Pairing: the device commits to its key (a hash in its first message) before seeing the
  computer's. The six-digit PIN shown on the computer is derived from the handshake transcript and
  checked on the device, so a man in the middle can't make both sides show the same PIN (one
  chance in a million per attempt). The pairing key is derived on both sides and never sent.
- Showing a device's screen on the computer uses the same handshake, pairing and encryption.
  The computer can control the device only while that device is showing its screen to it, and
  only after the person turns on ExtendX's accessibility service on the device. The service acts
  solely on messages from that session and reads nothing on the screen except the focused text
  field it types into.
- `--no-pairing` skips authentication (the connection is still encrypted, but anyone can
  connect) and is intended for trusted testing setups.
- Pairings made by ExtendX 0.1.0 sent the key over the connection; they are no longer accepted,
  and devices pair again with a PIN.
- Paired-device data in `trusted.json` and Android signing credentials are private.

These are documented limits of the current implementation. Reports about new weaknesses
within those boundaries are welcome. See the [README](README.md) for supported platforms.
