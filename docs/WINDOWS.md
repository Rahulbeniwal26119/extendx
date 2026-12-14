# Run ExtendX on Windows

ExtendX is free and open source under GPLv3. No paid license or activation key is needed.
The Windows installer is **not yet digitally signed**. Code signing verifies a publisher's
identity and is separate from the project's software license.

Windows is versioned separately in `packaging/windows/VERSION`. Its first release is
v0.1.0; the Android and Linux packages are at v0.6.0.

## Install the Windows preview

1. On Windows 10/11 x64, download
   [ExtendX-Setup-0.1.0.exe](https://github.com/Rahulbeniwal26119/extendx/releases/download/windows-v0.1.0/ExtendX-Setup-0.1.0.exe).
   Python and FFmpeg are bundled; you do not need to install them separately.
2. Run the installer. It installs only for your Windows account, normally in
   `%LOCALAPPDATA%\Programs\ExtendX`, without an Administrator prompt. Open **ExtendX** from
   the Start menu afterward. You can remove it in **Settings → Apps**.
3. Install the signed
   [Android v0.6.0 companion app](https://github.com/Rahulbeniwal26119/extendx/releases/download/v0.6.0/ExtendX-0.6.0.apk)
   on your phone or tablet. It hides options the Windows host doesn't offer. The v0.4.0
   app also works, but may show settings that need GNOME.

### If Windows blocks the installer

- **Microsoft Defender SmartScreen:** if it says **Windows protected your PC**, it may
  offer **More info → Run anyway**. Proceed only after verifying that you downloaded the
  file from this project's GitHub release and trust it. Company policy can remove this
  option.
- **Smart App Control:** a message saying it blocked the app is a separate restriction.
  It has no per-app exception. Choosing a per-user installation or **Run as administrator**
  does not bypass it. Managed work or school devices can impose additional restrictions.
- Keep Smart App Control enabled. You can try the source launch below where your PC's
  policies permit Python applications, or wait for a signed release. Python, FFmpeg and
  other executable dependencies can still be checked by Windows; source launch is not a
  guarantee that every PC will allow the app.

Microsoft explains these checks in its
[SmartScreen guide](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation)
and [Smart App Control FAQ](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/smart-app-control-frequently-asked-questions).

### Check the download

Download `SHA256SUMS` from the same release. In PowerShell, run:

```powershell
Get-FileHash .\ExtendX-Setup-0.1.0.exe -Algorithm SHA256
```

Compare the hash with the `ExtendX-Setup-0.1.0.exe` line in `SHA256SUMS`. A matching checksum
checks file integrity; it does not provide a digital signature or override Windows policy.

## Connect and pair your device

1. Put the PC and Android device on the same private Wi-Fi network, or connect a USB data
   cable and enable **USB tethering** in Android Settings. USB debugging is not needed.
2. In the PC's ExtendX window, click **Start Sharing**. If Windows Firewall asks, allow
   access on private networks. The window lists the PC's connection addresses.
3. In the Android app, choose **Mirror** and select your PC. If discovery fails, enter an
   address shown in the PC window.
4. Click **Allow** in the PC window. A **Confirm Pairing** dialog then shows a six-digit
   PIN. Enter that PIN on Android. The PIN stays visible until pairing finishes, and the
   dialog closes automatically afterward. Choose **Cancel Pairing** to reject the attempt.
5. Turn on **Touch Input** if you want taps and drags to control the mouse. Click
   **Stop Sharing** when finished. Paired devices can reconnect while sharing is running.

Mirroring works without an additional display driver. To create a separate screen, click
**Set Up…** in the PC window and approve the Administrator prompt for the virtual display
driver. Then choose **Extend** on Android. The driver installation is separate from the
per-user app installation. See [Extend on Windows](../README.md#extend-on-windows).

Direct USB accessory mode, audio forwarding, one-window mode and pressure-sensitive pen
input are currently GNOME features. The Android app (v0.5.0 and newer) hides them on
Windows; with v0.4.0, leave sound on the PC and use Mirror or Extend with a configured
virtual display.

## Run from source

1. Install [64-bit Python 3.12](https://www.python.org/downloads/windows/) with its Windows
   launcher (`py`).
2. Download and extract the
   [Windows v0.1.0 source ZIP](https://github.com/Rahulbeniwal26119/extendx/archive/refs/tags/windows-v0.1.0.zip),
   or clone the repository and check out `windows-v0.1.0`.
3. Open the extracted folder, then double-click `packaging\windows\ExtendX.cmd`.
   The first launch downloads dependencies into `build\windows` and opens the ExtendX
   window. Leave that folder in place; the Start menu shortcut points to it.
4. Follow the connection and pairing steps above.

For the console host, open PowerShell in the repository folder and run:

```powershell
.\packaging\windows\ExtendX.cmd --allow-input --fps 60
```

The console asks you to press **Y** to allow a new device, then prints the six-digit PIN.
Press **Ctrl+C** to stop. See [Building](BUILDING.md#windows-host) and
[Troubleshooting](TROUBLESHOOTING.md) for more options.
