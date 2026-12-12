"""Install a virtual display driver so the Windows host can extend, not only mirror.

Windows has no API that creates a monitor, so extending needs an indirect display
driver. ExtendX does not ship one. This installs the open-source Virtual Display
Driver, pinned to one tested release and checked against its hash and its signature
before anything touches the system.

Each step says what it is about to do. Nothing is installed without consent, and
--dry-run prints the exact commands without running them.
"""
import argparse
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from ctypes import byref, c_void_p

import extendx_display as display
from extendx_protocol import log

# One tested release. Raising this means downloading the package, checking that its
# signature is still valid, and extending onto it once before changing these lines.
DRIVER = {
    "name": "Virtual Display Driver",
    "version": "26.12.3",
    "project": "https://github.com/VirtualDrivers/Virtual-Display-Driver",
    "licence": "MIT",
    "url": "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/"
           "26.12.3/VirtualDisplayDriver-x64.Driver.Only.zip",
    "sha256": "9238068c6288e05445381e7bfb111d71e1a554d44f5f9293d5156d181c83c066",
    "size": 189381,
    "inf": "MttVDD.inf",
    "catalog": "MttVDD.cat",
    "hardware_id": "Root\\MttVDD",
    "signer": "SignPath Foundation",
    # Pinned so a package signed by anyone else is refused, even if Windows trusts them.
    "thumbprint": "3CF8CF26D8BA266C3A483AB7D26D4A818E317D76",
    "settings": "C:\\VirtualDisplayDriver\\vdd_settings.xml",
}

DISPLAY_CLASS = "{4D36E968-E325-11CE-BFC1-08002BE10318}"


class Refused(Exception):
    """Something was not safe to continue with, or the user said no."""


def admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def confirm(question, assume_yes):
    """Ask on the terminal. Anything but Y is a no, so a stray key cannot install."""
    if assume_yes:
        log(f"{question} (--yes)")
        return True
    if not sys.stdin.isatty():
        raise Refused("Run this in a terminal, or pass --yes, to answer this question.")
    import msvcrt

    while msvcrt.kbhit():
        msvcrt.getwch()
    log(f"{question} Press Y or N.")
    while True:
        key = msvcrt.getwch().lower()
        if key == "y":
            return True
        if key in ("n", "\x1b", "\r", "\n"):
            return False


def powershell(script):
    """Run a snippet and return its stdout. Used for Authenticode, which has no CLI."""
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=120,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode != 0:
        raise Refused(f"Could not check the driver package: {done.stderr.strip()[:200]}")
    return done.stdout


def quoted(path):
    """A PowerShell single-quoted literal, so a path is never read as code."""
    return "'" + str(path).replace("'", "''") + "'"


def signature(path):
    """The Authenticode signer of one file, as Windows sees it right now."""
    out = powershell(
        f"$s = Get-AuthenticodeSignature {quoted(path)}; "
        "ConvertTo-Json -Compress @{status=[string]$s.Status; "
        "thumbprint=[string]$s.SignerCertificate.Thumbprint; "
        "subject=[string]$s.SignerCertificate.Subject}")
    try:
        return json.loads(out)
    except ValueError:
        raise Refused("Windows gave no answer about the driver's signature.")


def check_package(folder):
    """Refuse the package unless Windows trusts the signature we pinned."""
    for name in (DRIVER["inf"], DRIVER["catalog"], "MttVDD.dll"):
        if not os.path.isfile(os.path.join(folder, name)):
            raise Refused(f"{name} is missing from the driver package.")
    found = signature(os.path.join(folder, DRIVER["catalog"]))
    if found.get("status") != "Valid":
        raise Refused(f"The driver's signature is {found.get('status') or 'missing'}, not Valid. "
                      "Nothing was installed.")
    if (found.get("thumbprint") or "").upper() != DRIVER["thumbprint"]:
        raise Refused(f"The driver is signed by {found.get('subject')}, which is not the "
                      "publisher ExtendX pinned. Nothing was installed.")
    log(f"  signature: Valid, {found['subject']}")
    log(f"  thumbprint: {found['thumbprint']}")
    return found


# A checked copy of the package, so a later repair does not need the internet. It is
# checked against the pin again every time it is used.
CACHE = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "ExtendX",
                     "driver")


def fetch(into):
    """The pinned package: the copy kept from last time if it still checks out."""
    cached = os.path.join(CACHE, f"vdd-{DRIVER['version']}.zip")
    if os.path.isfile(cached):
        try:
            verify(cached)
            log(f"Using the copy of {DRIVER['name']} {DRIVER['version']} downloaded earlier")
            return cached
        except Refused:
            try:
                os.remove(cached)
            except OSError:
                pass
    archive = download(DRIVER["url"], into)
    try:
        os.makedirs(CACHE, exist_ok=True)
        shutil.copyfile(archive, cached)
    except OSError:
        pass        # only a convenience
    return archive


def download(url, into):
    """Fetch the pinned package and check its size and hash before unpacking it."""
    archive = os.path.join(into, "driver.zip")
    log(f"Downloading {DRIVER['name']} {DRIVER['version']} ({DRIVER['size']} bytes)")
    request = urllib.request.Request(url, headers={"User-Agent": "extendx-setup"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, \
                open(archive, "wb") as out:
            shutil.copyfileobj(response, out, 1 << 16)
    except (urllib.error.URLError, OSError) as failed:
        reason = getattr(failed, "reason", failed)
        raise Refused(f"Could not download the driver ({reason}). Check this computer's "
                      "internet connection and try again. With USB tethering on, Windows "
                      "may be sending its traffic through the device. Nothing was installed.")
    return verify(archive)


def verify(archive):
    """Refuse anything but the exact package ExtendX pinned."""
    size = os.path.getsize(archive)
    if size != DRIVER["size"]:
        raise Refused(f"The download is {size} bytes, not {DRIVER['size']}. Nothing was installed.")
    digest = hashlib.sha256()
    with open(archive, "rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != DRIVER["sha256"]:
        raise Refused("The download does not match the hash ExtendX pinned. Nothing was installed.")
    log(f"  sha256: {digest.hexdigest()}")
    return archive


def unpack(archive, into):
    """Extract into an empty folder of our own, refusing any path outside it."""
    folder = os.path.join(into, "package")
    os.makedirs(folder, exist_ok=True)
    with zipfile.ZipFile(archive) as package:
        for entry in package.namelist():
            if entry.startswith(("/", "\\")) or ".." in entry.replace("\\", "/").split("/"):
                raise Refused(f"The driver package holds an unsafe path: {entry}")
        package.extractall(folder)
    return folder


def trust_publisher(folder, assume_yes, dry_run):
    """Put the signer in TrustedPublisher so the install needs no further prompt.

    The signature already chains to a public root, so this grants nothing new about
    who signed it. It only tells Windows to install driver packages from this
    publisher without asking again, which is why it is a separate question.
    """
    log(f"ExtendX can tell Windows to trust driver packages signed by {DRIVER['signer']}")
    log(f"  certificate thumbprint {DRIVER['thumbprint']}")
    log("  Skipping this is fine: Windows then asks you to confirm the install itself.")
    if not confirm("Add this publisher to TrustedPublisher?", assume_yes):
        log("  left the certificate store alone")
        return False
    cer = os.path.join(folder, "publisher.cer")
    if dry_run:
        log(f"  would run: certutil -addstore -f TrustedPublisher {cer}")
        return True
    powershell(f"$s = Get-AuthenticodeSignature {quoted(os.path.join(folder, DRIVER['catalog']))}; "
               f"[IO.File]::WriteAllBytes({quoted(cer)}, $s.SignerCertificate.RawData)")
    done = subprocess.run(["certutil", "-addstore", "-f", "TrustedPublisher", cer],
                          capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise Refused(f"Could not add the certificate: {done.stdout.strip()[-200:]}")
    log("  added to TrustedPublisher")
    return True


# --- creating the device node ---------------------------------------------------
# A root-enumerated driver has nothing to bind to until a device node exists, and
# pnputil cannot make one. SetupAPI can, which is what devcon does for this.

class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", ctypes.c_ubyte * 16),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


def create_device_node(hardware_id, dry_run):
    """Register an empty Display device with this hardware ID, for the driver to claim."""
    if dry_run:
        log(f"  would create a Display device node with hardware ID {hardware_id}")
        return
    setupapi = ctypes.windll.setupapi
    guid = (ctypes.c_ubyte * 16)()
    if ctypes.windll.ole32.IIDFromString(ctypes.c_wchar_p(DISPLAY_CLASS), byref(guid)) != 0:
        raise Refused("Could not read the Display class GUID.")
    setupapi.SetupDiCreateDeviceInfoList.restype = c_void_p
    devices = c_void_p(setupapi.SetupDiCreateDeviceInfoList(byref(guid), None))
    if devices.value in (None, -1, 0xFFFFFFFFFFFFFFFF):
        raise Refused("Windows would not open the device list.")
    try:
        info = SP_DEVINFO_DATA()
        info.cbSize = ctypes.sizeof(info)
        DICD_GENERATE_ID, SPDRP_HARDWAREID, DIF_REGISTERDEVICE = 0x01, 0x01, 0x19
        if not setupapi.SetupDiCreateDeviceInfoW(devices, ctypes.c_wchar_p("Display"),
                                                 byref(guid), ctypes.c_wchar_p(DRIVER["name"]),
                                                 None, DICD_GENERATE_ID, byref(info)):
            raise Refused(f"Could not create the device ({ctypes.GetLastError()}).")
        # SPDRP_HARDWAREID is REG_MULTI_SZ: one id, then two terminators.
        ids = (hardware_id + "\0\0").encode("utf-16-le")
        if not setupapi.SetupDiSetDeviceRegistryPropertyW(devices, byref(info), SPDRP_HARDWAREID,
                                                          ids, len(ids)):
            raise Refused(f"Could not set the hardware ID ({ctypes.GetLastError()}).")
        if not setupapi.SetupDiCallClassInstaller(DIF_REGISTERDEVICE, devices, byref(info)):
            raise Refused(f"Could not register the device ({ctypes.GetLastError()}). "
                          "Run ExtendX setup as Administrator.")
        log(f"  created a Display device for {hardware_id}")
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(devices)


def device_nodes():
    """Instance IDs of the devices this driver binds to, present ones only."""
    out = powershell(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.HardwareID -contains {quoted(DRIVER['hardware_id'])} }} | "
        "ForEach-Object { $_.InstanceId }")
    return [line.strip() for line in out.splitlines() if line.strip()]


def restart_device(dry_run):
    """Make the driver read its settings again. It only reads them when it starts."""
    nodes = device_nodes() if not dry_run else ["<the driver's device>"]
    if not nodes:
        raise Refused("The driver's device is missing. Run Set Up again with --reinstall.")
    for node in nodes:
        command = ["pnputil", "/restart-device", node]
        if dry_run:
            log(f"  would run: {' '.join(command)}")
            continue
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if done.returncode not in (0, 3010):   # 3010: done, but a reboot finishes it
            raise Refused(f"Could not restart the driver ({done.returncode}): "
                          f"{done.stdout.strip()[-200:]}")
        log("  restarted the driver" + (" (a reboot completes it)" if done.returncode else ""))


def install_driver(folder, dry_run):
    inf = os.path.join(folder, DRIVER["inf"])
    command = ["pnputil", "/add-driver", inf, "/install"]
    if dry_run:
        log(f"  would run: {' '.join(command)}")
        return
    done = subprocess.run(command, capture_output=True, text=True, timeout=300)
    log("  " + (done.stdout.strip().splitlines() or ["pnputil said nothing"])[-1])
    if done.returncode not in (0, 259):  # 259: nothing more to do
        raise Refused(f"pnputil failed ({done.returncode}). {done.stdout.strip()[-300:]}")


# --- the driver's own resolution list -------------------------------------------

def parse_panel(text):
    """Read a 2944x1840 argument, the size extending should offer."""
    match = re.fullmatch(r"\s*(\d{3,5})\s*[xX*]\s*(\d{3,5})\s*", text or "")
    if not match:
        raise Refused(f"Use --panel WIDTHxHEIGHT, for example 2944x1840, not {text!r}.")
    width, height = int(match.group(1)), int(match.group(2))
    if not (200 <= width <= 16384 and 200 <= height <= 16384):
        raise Refused("A panel side must be between 200 and 16384 pixels.")
    return width, height


# The driver's own list is all 16:9, and few tablets are. Common panels, so most
# devices fill their screen from the first install; the device's own size is added
# on top of these when ExtendX knows it.
COMMON_PANELS = ((1280, 800), (1920, 1200), (2000, 1200), (2048, 1536), (2560, 1600),
                 (2800, 1752), (2880, 1800), (2944, 1840), (2960, 1848), (3000, 2000))


def add_resolution(panel, refresh, source, dry_run, extra=()):
    """Offer the device's exact size, so extending never has to settle for a near miss.

    The driver reads a fixed list, so without this the closest listed mode wins and
    the device shows bars or scales the picture. Both orientations are added, because
    a tablet held upright asks for a portrait display.
    """
    settings = DRIVER["settings"]
    width, height = panel
    wanted = []
    for w, h in (panel, *extra):
        for side in ((w, h), (h, w)):
            if side not in wanted:
                wanted.append(side)
    if not os.path.isfile(settings):
        if source is None:
            raise Refused(f"{settings} is missing. Reinstall the driver with --reinstall, "
                          "or start its control app once to create it.")
        if dry_run:
            log(f"  would create {settings} with {width}x{height} and {height}x{width} "
                f"at {refresh} Hz")
            return True
        os.makedirs(os.path.dirname(settings), exist_ok=True)
        shutil.copyfile(os.path.join(source, "vdd_settings.xml"), settings)
    with open(settings, encoding="utf-8-sig") as handle:
        text = handle.read()
    if "</resolutions>" not in text:
        raise Refused(f"{settings} has no <resolutions> list to add to.")
    # Compare whole entries: a file listing 2944x1600 and 1920x1840 offers neither
    # 2944x1840 nor 1920x1600, so matching the numbers separately would skip the add.
    listed = {(int(w), int(h)) for w, h in re.findall(
        r"<resolution>\s*<width>(\d+)</width>\s*<height>(\d+)</height>", text)}
    added = []
    for side in wanted:
        if side in listed:
            continue
        entry = (f"        <resolution>\n            <width>{side[0]}</width>\n"
                 f"            <height>{side[1]}</height>\n"
                 f"            <refresh_rate>{refresh}</refresh_rate>\n        </resolution>\n")
        text = text.replace("    </resolutions>", entry + "    </resolutions>", 1)
        added.append(f"{side[0]}x{side[1]}")
    if not added:
        log(f"  {settings} already offers {width}x{height}")
        return False
    if dry_run:
        log(f"  would add {', '.join(added)} to {settings}")
        return True
    with open(settings, "w", encoding="utf-8") as handle:
        handle.write(text)
    log(f"  added {', '.join(added)} to {settings}")
    return True


def ensure_settings(source, panel, refresh, dry_run):
    """Give the driver a settings file with one monitor on, plus the device's size.

    The driver reads vdd_settings.xml from its folder on C: when it starts. With no
    file there it adds no monitor, so an install that skips this looks successful
    and still has nothing to extend onto.
    """
    settings = DRIVER["settings"]
    created = fixed_count = False
    if not os.path.isfile(settings):
        created = True
        if dry_run:
            log(f"  would create {settings} with one monitor")
        else:
            os.makedirs(os.path.dirname(settings), exist_ok=True)
            shutil.copyfile(os.path.join(source, "vdd_settings.xml"), settings)
            log(f"  created {settings} with one monitor")
    if os.path.isfile(settings):
        with open(settings, encoding="utf-8-sig") as handle:
            text = handle.read()
        fixed = re.sub(r"(<monitors>\s*<count>)\s*0\s*(</count>)", r"\g<1>1\g<2>", text)
        if fixed != text:
            fixed_count = True
            if dry_run:
                log("  would turn the driver's monitor count from 0 to 1")
            else:
                with open(settings, "w", encoding="utf-8") as handle:
                    handle.write(fixed)
                log("  turned the driver's monitor count from 0 to 1")
    added = add_resolution(panel or COMMON_PANELS[0], refresh, source, dry_run,
                           extra=COMMON_PANELS)
    return bool(added or created or fixed_count)


def installed():
    """A display from a driver made for this job, whether it is turned on or not."""
    return [d for d in display.displays(attached_only=False) if d.dedicated]


def tee(path):
    """Send everything this process prints to a file instead of its own output.

    The window cannot read an elevated process's pipes, so it follows this file
    instead. An elevated run has no console to lose, and line buffering matters:
    the window shows progress as it happens rather than all at the end.
    """
    stream = open(path, "w", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = stream
    return stream


def run(args):
    """Install the driver, or finish setting it up, then report what ExtendX can use."""
    if sys.platform != "win32":
        raise Refused("Run this on Windows 10 or 11.")
    if getattr(args, "log", None):
        tee(args.log)
    panel = parse_panel(args.panel) if args.panel else None
    already = installed()
    log(f"{DRIVER['name']} {DRIVER['version']} - {DRIVER['licence']}, {DRIVER['project']}")
    log("ExtendX does not ship this driver. It is downloaded from the project's own "
        "release page and checked before use.")
    fresh = not already or args.reinstall
    ready = bool(display.extendable() or display.standby())
    if not fresh and ready and not panel:
        log("Already installed, and ready: the virtual display turns on when your device "
            "picks Extend.")
        return report()
    if not admin() and not args.dry_run:
        raise Refused("Setting up the display driver needs Administrator. Right-click "
                      'PowerShell, choose "Run as administrator", and run this again.')
    work = tempfile.mkdtemp(prefix="extendx-vdd-")
    try:
        folder = None
        # The package is needed to install, and for its default settings file. A
        # repair with that file in place needs neither, nor the internet.
        if fresh or not os.path.isfile(DRIVER["settings"]):
            folder = unpack(args.driver_zip or fetch(work), work)
            check_package(folder)
        if fresh:
            log("")
            log(f"About to install {DRIVER['name']} {DRIVER['version']} as a Windows display "
                "driver.")
            log("  It adds a monitor that exists only in software, for ExtendX to draw on.")
            log("  Remove it later from Device Manager, or with its own control app.")
            if not confirm("Install it now?", args.yes):
                raise Refused("Nothing was installed.")
            trust_publisher(folder, args.yes, args.dry_run)
            if args.dry_run or not device_nodes():
                create_device_node(DRIVER["hardware_id"], args.dry_run)
            else:
                log("  the driver's device already exists, so it is reused")
            install_driver(folder, args.dry_run)
        elif ready:
            log(f"Already installed: {already[0].driver}. Adding your device's size.")
        else:
            log(f"Already installed: {already[0].driver}, but its screen is off. Turning it on.")
        changed = ensure_settings(folder, panel, args.refresh, args.dry_run)
        # The driver reads its sizes only when it starts, so a change needs a restart.
        if fresh or changed or not ready:
            restart_device(args.dry_run)
        else:
            log("  nothing to change")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.dry_run:
        log("Dry run: nothing was changed.")
        return
    return report()


def report(wait=20):
    """Wait for Windows to finish bringing the display up, then say what ExtendX sees."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        spare = display.extendable()
        if spare:
            log(f"Ready: ExtendX can extend onto {spare[0].label()}")
            log("Start the host and choose Extend display on your device.")
            return
        if display.standby():
            log("Ready: the virtual display turns on when your device picks Extend, and off "
                "again when it leaves.")
            return
        time.sleep(1)
    found = installed()
    if found:
        log(f"{found[0].driver} is installed but its monitor has not come up yet. Restart "
            "Windows once, then start sharing again.")
    else:
        log("No virtual display appeared. Check Device Manager under Display adapters.")


def add_arguments(parser):
    parser.add_argument("--panel", metavar="WIDTHxHEIGHT",
                        help="also offer this exact size, so extending needs no scaling")
    parser.add_argument("--refresh", type=int, default=60,
                        help="refresh rate for --panel (default 60)")
    parser.add_argument("--driver-zip", metavar="PATH",
                        help="install this already-downloaded package instead of fetching it")
    parser.add_argument("--reinstall", action="store_true", help="install even if it is present")
    parser.add_argument("--dry-run", action="store_true", help="show every step, change nothing")
    parser.add_argument("--yes", action="store_true", help="skip the questions")
    parser.add_argument("--log", metavar="PATH",
                        help="also write progress here, so the ExtendX window can follow it")
    return parser


def main():
    parser = add_arguments(argparse.ArgumentParser(description=__doc__.splitlines()[0]))
    try:
        run(parser.parse_args())
    except Refused as exc:
        sys.exit(f"ExtendX setup: {exc}")
    except (OSError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        sys.exit(f"ExtendX setup: {exc}")


if __name__ == "__main__":
    main()
