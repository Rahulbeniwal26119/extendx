#!/usr/bin/python3
"""ExtendX host — make an Android device a real extended monitor for GNOME (Wayland).

How it works
  1. The Android app connects (Wi-Fi, Ethernet or USB tethering) and sends its screen size.
  2. We ask Mutter (GNOME's compositor) for a *virtual monitor* of that size via its
     ScreenCast D-Bus API (RecordVirtual). GNOME treats it like a plugged-in display.
  3. The monitor's pixels arrive through PipeWire, get hardware-encoded (NVENC / VA-API,
     falling back to software) and are streamed to the phone over TCP.
  4. Touches from the phone come back and are injected with Mutter's RemoteDesktop API.
  5. When the phone disconnects, the virtual monitor is removed ("unplugged").

Mirror mode records an existing monitor (RecordMonitor) instead of adding one: the device
shows the same picture as that screen, scaled down to fit, and touches act on it.

Run with the *system* python (needs python3-gi + GStreamer), not a virtualenv:
    /usr/bin/python3 extendx_host.py
"""
import argparse
import base64
import collections
import fcntl
import hashlib
import hmac
import concurrent.futures
import json
import os
import secrets
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time

import gi
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

MAGIC = "EXTENDX1"
DEFAULT_PORT = 7860
DISCOVERY_PORT = 7861

SC_BUS, SC_PATH = "org.gnome.Mutter.ScreenCast", "/org/gnome/Mutter/ScreenCast"
SC_IFACE, SC_SESSION, SC_STREAM = SC_BUS, SC_BUS + ".Session", SC_BUS + ".Stream"
RD_BUS, RD_PATH = "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop"
RD_IFACE, RD_SESSION = RD_BUS, RD_BUS + ".Session"

# Input messages from the client: type(u8) action(u8) slot(u8) x(f32) y(f32), x/y normalised 0..1
INPUT_FMT = ">BBBff"
INPUT_LEN = struct.calcsize(INPUT_FMT)
TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP = 0, 1, 2

# Frame header sent to the client: length(u32) flags(u8) pts_us(u64)
FRAME_HDR = ">IBQ"
FLAG_KEYFRAME = 1
FLAG_CONFIG = 2   # payload is JSON {"codec","width","height"}: stream size changed
FLAG_CURSOR = 4   # payload: i32 x, i32 y, u8 visible (hotspot position in stream pixels)
FLAG_SPRITE = 8   # payload: i32 hot_x, i32 hot_y, u32 w, u32 h, RGBA pixels
FLAG_AUDIO = 16   # payload: the computer's sound, raw PCM s16le 48 kHz stereo (apps that asked)
FLAG_WINDOWS = 32  # payload: JSON about one-window mode: {"windows": [{"title","app"}]} (the
                   # list asked for), {"error": "helper"} (GNOME Helper is off), {"closed": true}
                   # (the shown window closed; back to extending). The list has "gen":
FLAG_THUMB = 64    # payload: u16 gen, u16 place in that list, a PNG picture of the window
# Cursor packets bypass flow control and are not acked: they're tiny and must never wait
# behind video.

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture", "extendx-capture")

# GNOME needs a moment after removing a virtual monitor before a new one streams reliably
# (a new one created mid-reconfiguration may deliver no frames). Sessions wait for this.
_monitor_gate = threading.Condition()
_monitor_state = {"pending": 0, "removed_at": 0.0}
MONITOR_SETTLE = 1.0


def wait_for_monitor_teardowns(limit=5.0):
    end = time.monotonic() + limit
    with _monitor_gate:
        while _monitor_state["pending"] > 0 and time.monotonic() < end:
            _monitor_gate.wait(0.1)
        settle = _monitor_state["removed_at"] + MONITOR_SETTLE - time.monotonic()
    if settle > 0:
        time.sleep(settle)


ACK_TIMEOUT = 8.0  # seconds without a frame ack before the device counts as gone
HEARTBEAT_TIMEOUT = 5.0  # seconds of silence from a heartbeat-sending device before it counts as gone
MSG_TOUCH, MSG_KEYFRAME, MSG_ACK, MSG_RESIZE, MSG_FPS, MSG_BYE, MSG_PING = 1, 2, 3, 4, 5, 6, 7  # resize: x=w y=h; fps: x
MSG_MODE = 8   # x: 0 = extend (own monitor), 1 = mirror an existing monitor, 2 = one window
               # (y = its place in the last window list sent)
# Pen: MSG_PEN_AXES (action = tilt x, slot = tilt y, both signed degrees; x = pressure 0..1)
# comes first, then MSG_PEN (action = PEN_*, slot = PEN_FLAG_* bits, x/y normalised 0..1).
MSG_PEN, MSG_PEN_AXES = 9, 10
PEN_HOVER, PEN_DOWN, PEN_MOVE, PEN_UP, PEN_LEAVE = 0, 1, 2, 3, 4
PEN_FLAG_ERASER, PEN_FLAG_BUTTON1, PEN_FLAG_BUTTON2 = 1, 2, 4
MSG_KEY = 11   # action: 1 press / 0 release, x: X keysym (the device's shortcut bar)
MSG_AUDIO = 12   # x: 1 = play the computer's sound on the device, 0 = on the computer
MSG_WINDOWS = 13   # send the list of windows the device could show (FLAG_WINDOWS)
# Frames sent but not yet acknowledged by the phone. Bounding this keeps latency low:
# a slow link drops frames instead of piling them up in socket buffers (bufferbloat).
MAX_INFLIGHT = 3
# Encoders whose output we can pin to constrained-baseline H.264. Baseline has no frame
# reordering, so phone decoders show each frame immediately instead of holding a few back.
BASELINE_OK = {"nvh264enc", "nvcudah264enc", "nvautogpuh264enc", "openh264enc"}


CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "extendx")
TRUSTED_FILE = os.path.join(CONFIG_DIR, "trusted.json")   # paired devices (shared with the app)
HOST_ID_FILE = os.path.join(CONFIG_DIR, "host_id")
USB_FILE = os.path.join(CONFIG_DIR, "usb.json")   # {"allow": [serials], "ignore": [serials]}
USB_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usb", "extendx-usb")
PIN_TRIES = 3
PIN_TIMEOUT = 120
_pairing_lock = threading.Lock()  # one pairing at a time
_pairing_session = None           # the session waiting for a PIN (the app may deny it)


def _write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"   # unique: sessions run in parallel
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def load_trusted():
    try:
        with open(TRUSTED_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_trusted(data):
    _write_private(TRUSTED_FILE, json.dumps(data, indent=2))


_NAME = {"value": ""}


def computer_name():
    """Name shown on devices: --name / EXTENDX_NAME, else the hostname."""
    return _NAME["value"] or os.environ.get("EXTENDX_NAME") or socket.gethostname()


_host_id_lock = threading.Lock()


def host_id():
    """A random id for this computer, so the app keeps one key per computer."""
    with _host_id_lock:   # two first connections at once must not create two ids
        return _host_id()


def _host_id():
    try:
        with open(HOST_ID_FILE) as f:
            hid = f.read().strip()
        if hid:
            return hid
    except OSError:
        pass
    hid = secrets.token_hex(8)
    _write_private(HOST_ID_FILE, hid)
    return hid


# --------------------------------------------------------------------------- encryption
# Everything after the handshake is encrypted (AES-256-GCM), keys from a fresh P-256 ECDH
# exchange each session. Paired devices mix in their pairing key, so only the computer
# that paired with them can talk to them. Pairing itself: the device commits to its key
# first (hash in its hello), and the PIN shown here is derived from the exchange, so a
# man in the middle can't get the same PIN on both sides. The pairing key never travels.
ENC_VERSION = 2


def _hkdf(ikm, salt, info, n=32):
    prk = hmac.new(salt or b"\0" * 32, ikm, "sha256").digest()
    out, t, i = b"", b"", 1
    while len(out) < n:
        t = hmac.new(prk, t + info + bytes([i]), "sha256").digest()
        out += t
        i += 1
    return out[:n]


def transcript(*parts):
    """Hash of the handshake: both sides compute it from what they sent and received."""
    h = hashlib.sha256(b"extendx-v2")
    for p in parts:
        p = p.encode() if isinstance(p, str) else p
        h.update(struct.pack(">I", len(p)) + p)
    return h.digest()


def pairing_pin(t):
    return f"{int.from_bytes(hashlib.sha256(b'extendx-v2 pin' + t).digest()[:8], 'big') % 10 ** 6:06d}"


def auth_proof(key, t):
    return hmac.new(key, b"extendx-v2 proof" + t, "sha256").hexdigest()


def pair_confirm(z, t):
    return hmac.new(_hkdf(z, b"", b"extendx-v2 confirm" + t), t, "sha256").hexdigest()


def new_pairing_key(z, t):
    return _hkdf(z, b"", b"extendx-v2 pairing" + t)


def session_keys(z, pair_key, t):
    """-> (computer-to-device key, device-to-computer key)"""
    k = _hkdf(z, pair_key or b"", b"extendx-v2 session" + t, 64)
    return k[:32], k[32:]


class SecureSocket:
    """Wraps the connection after the handshake: every sendall() becomes one encrypted
    record (u32 length + AES-GCM ciphertext), recv() returns decrypted bytes. Looks enough
    like a socket for the session code (sendall, recv, settimeout, shutdown, close)."""

    def __init__(self, sock, send_key, recv_key, pending=b""):
        self.sock = sock
        self.tx, self.rx = AESGCM(send_key), AESGCM(recv_key)
        self.tx_n = self.rx_n = 0
        self.raw = bytearray(pending)
        self.plain = bytearray()
        self.lock = threading.Lock()

    @staticmethod
    def _nonce(n):
        return b"\0\0\0\0" + struct.pack(">Q", n)

    def sendall(self, data):
        with self.lock:
            ct = self.tx.encrypt(self._nonce(self.tx_n), bytes(data), None)
            self.tx_n += 1
            self.sock.sendall(struct.pack(">I", len(ct)) + ct)

    def _fill(self, n):
        while len(self.raw) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                return False
            self.raw += chunk
        return True

    def recv(self, n):
        while not self.plain:
            if not self._fill(4):
                return b""
            length = struct.unpack_from(">I", self.raw)[0]
            if length < 16 or length > (64 << 20) + 16:
                raise ConnectionError("corrupt encrypted record")
            if not self._fill(4 + length):
                return b""
            ct = bytes(self.raw[4:4 + length])
            del self.raw[:4 + length]
            try:
                self.plain += self.rx.decrypt(self._nonce(self.rx_n), ct, None)
            except InvalidTag:
                raise ConnectionError("message failed its integrity check") from None
            self.rx_n += 1
        out = bytes(self.plain[:n])
        del self.plain[:n]
        return out

    def settimeout(self, t):
        self.sock.settimeout(t)

    def shutdown(self, how):
        self.sock.shutdown(how)

    def close(self):
        self.sock.close()


EVENTS = False          # --events: JSON status lines on stdout for the desktop app
_event_lock = threading.Lock()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True, file=sys.stderr if EVENTS else sys.stdout)


def event(kind, **data):
    """One JSON line per state change, for the desktop app (only with --events)."""
    if EVENTS:
        with _event_lock:
            print(json.dumps({"event": kind, **data}), flush=True)


# --------------------------------------------------------------------------- D-Bus helpers
class Mutter:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def call(self, dest, path, iface, method, args=None, rtype=None):
        return self.bus.call_sync(
            dest, path, iface, method, args,
            GLib.VariantType(rtype) if rtype else None,
            Gio.DBusCallFlags.NONE, 5000, None,
        )

    def get_prop(self, dest, path, iface, name):
        res = self.call(dest, path, "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", (iface, name)), "(v)")
        return res.unpack()[0]


class VirtualMonitor:
    """One Mutter virtual monitor (+ optional remote-desktop session for input).

    With a connector ("" = the primary monitor) it records that existing monitor instead:
    mirror mode. With a window id it records just that window. Nothing is added to the
    desktop then."""

    CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 0, 1, 2

    def __init__(self, mutter: Mutter, want_input=True, cursor_mode=1, connector=None, window_id=None):
        self.m = mutter
        self.want_input = want_input
        self.cursor_mode = cursor_mode
        self.connector = connector
        self.window_id = window_id
        self.rd_path = self.sc_path = self.stream_path = None
        self.node_id = None
        self._sub = None
        self._started = False

    def start(self, timeout=8.0) -> int:
        props = {}
        if self.want_input:
            try:
                self.rd_path = self.m.call(RD_BUS, RD_PATH, RD_IFACE, "CreateSession", None, "(o)")[0]
                sid = self.m.get_prop(RD_BUS, self.rd_path, RD_SESSION, "SessionId")
                props["remote-desktop-session-id"] = GLib.Variant("s", sid)
            except GLib.Error as e:
                log("! touch input unavailable (RemoteDesktop):", e.message)
                self.rd_path = None

        self.sc_path = self.m.call(SC_BUS, SC_PATH, SC_IFACE, "CreateSession",
                                   GLib.Variant("(a{sv})", (props,)), "(o)")[0]
        if self.window_id is not None:
            self.stream_path = self.m.call(
                SC_BUS, self.sc_path, SC_SESSION, "RecordWindow",
                GLib.Variant("(a{sv})", ({
                    "window-id": GLib.Variant("t", self.window_id),
                    "cursor-mode": GLib.Variant("u", self.cursor_mode),
                },)), "(o)")[0]
        elif self.connector is not None:
            self.stream_path = self.m.call(
                SC_BUS, self.sc_path, SC_SESSION, "RecordMonitor",
                GLib.Variant("(sa{sv})", (self.connector, {
                    "cursor-mode": GLib.Variant("u", self.cursor_mode),
                })), "(o)")[0]
        else:
            self.stream_path = self.m.call(
                SC_BUS, self.sc_path, SC_SESSION, "RecordVirtual",
                GLib.Variant("(a{sv})", ({
                    # 1 = cursor drawn into the picture; 2 = sent separately as metadata
                    "cursor-mode": GLib.Variant("u", self.cursor_mode),
                    "is-platform": GLib.Variant("b", True),  # behave like a real monitor
                },)), "(o)")[0]

        got = threading.Event()

        def on_added(_conn, _sender, _path, _iface, _sig, params, *_):
            self.node_id = params.unpack()[0]
            got.set()

        self._sub = self.m.bus.signal_subscribe(
            SC_BUS, SC_STREAM, "PipeWireStreamAdded", self.stream_path, None,
            Gio.DBusSignalFlags.NONE, on_added)

        if self.rd_path:
            self.m.call(RD_BUS, self.rd_path, RD_SESSION, "Start")
        else:
            self.m.call(SC_BUS, self.sc_path, SC_SESSION, "Start")
        self._started = True

        if not got.wait(timeout):
            raise RuntimeError("GNOME did not create the virtual monitor stream" if self.virtual
                               else "GNOME did not start the screen stream")
        return self.node_id

    def stop(self):
        if self._sub is not None:
            self.m.bus.signal_unsubscribe(self._sub)
            self._sub = None
        if not self._started:
            return
        self._started = False
        try:
            if self.rd_path:
                self.m.call(RD_BUS, self.rd_path, RD_SESSION, "Stop")
            else:
                self.m.call(SC_BUS, self.sc_path, SC_SESSION, "Stop")
        except GLib.Error:
            pass  # already gone

    @property
    def virtual(self):
        """A monitor we added (not mirroring a monitor or showing one window)."""
        return self.connector is None and self.window_id is None

    # --- input (stream-pixel coordinates)
    def _rd(self, method, sig, args):
        if not self.rd_path:
            return
        self.m.bus.call(RD_BUS, self.rd_path, RD_SESSION, method,
                        GLib.Variant(sig, args), None, Gio.DBusCallFlags.NONE, 1000, None, None)

    def key(self, keysym, pressed):
        self._rd("NotifyKeyboardKeysym", "(ub)", (keysym, pressed))

    @property
    def has_input(self):
        return self.rd_path is not None

    def touch(self, action, slot, x, y):
        if action == TOUCH_DOWN:
            self._rd("NotifyTouchDown", "(sudd)", (self.stream_path, slot, x, y))
        elif action == TOUCH_MOVE:
            self._rd("NotifyTouchMotion", "(sudd)", (self.stream_path, slot, x, y))
        elif action == TOUCH_UP:
            self._rd("NotifyTouchUp", "(u)", (slot,))


# --------------------------------------------------------------------------- pen (uinput)
# GNOME's RemoteDesktop API has touch but no pen, so a pen becomes a virtual drawing tablet
# made with uinput. Needs write access to /dev/uinput (the udev rule gives it to the person
# at the computer). Without it, the device's pen simply works like a finger.
UINPUT = "/dev/uinput"
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_ABSBIT, UI_SET_PROPBIT = 0x40045564, 0x40045565, 0x40045567, 0x4004556E
UI_DEV_SETUP, UI_ABS_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405C5503, 0x401C5504, 0x5501, 0x5502
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_X, ABS_Y, ABS_PRESSURE, ABS_TILT_X, ABS_TILT_Y = 0x00, 0x01, 0x18, 0x1A, 0x1B
BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2 = 0x140, 0x141, 0x14A, 0x14B, 0x14C
BUS_VIRTUAL, INPUT_PROP_POINTER = 0x06, 0
PEN_RANGE, PRESSURE_MAX = 65535, 4095


class PenDevice:
    """A virtual pen tablet. Like an unmapped drawing tablet, GNOME spreads its area over
    the whole desktop, so positions are converted using the monitor layout."""

    def __init__(self):
        self.fd = os.open(UINPUT, os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
            for key in (BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2):
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, key)
            fcntl.ioctl(self.fd, UI_SET_PROPBIT, INPUT_PROP_POINTER)
            # code, then input_absinfo: value, min, max, fuzz, flat, resolution (units per mm)
            for code, lo, hi, res in ((ABS_X, 0, PEN_RANGE, 100), (ABS_Y, 0, PEN_RANGE, 100),
                                      (ABS_PRESSURE, 0, PRESSURE_MAX, 0),
                                      (ABS_TILT_X, -64, 63, 57), (ABS_TILT_Y, -64, 63, 57)):
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
                fcntl.ioctl(self.fd, UI_ABS_SETUP, struct.pack("<H2xiiiiii", code, 0, lo, hi, 0, 0, res))
            fcntl.ioctl(self.fd, UI_DEV_SETUP,
                        struct.pack("<HHHH80sI", BUS_VIRTUAL, 0x1209, 0xE7E1, 1, b"ExtendX Pen", 0))
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        self.tool = None          # BTN_TOOL_PEN / BTN_TOOL_RUBBER while in range
        self.lock = threading.Lock()

    def _emit(self, events):
        data = b"".join(struct.pack("llHHi", 0, 0, t, c, v) for t, c, v in events)
        try:
            os.write(self.fd, data + struct.pack("llHHi", 0, 0, EV_SYN, 0, 0))
        except OSError:
            pass

    def update(self, action, flags, ax, ay, pressure, tilt_x, tilt_y):
        """ax, ay: position on the whole desktop, 0..1."""
        tool = BTN_TOOL_RUBBER if flags & PEN_FLAG_ERASER else BTN_TOOL_PEN
        with self.lock:
            if action == PEN_LEAVE:
                self._leave()
                return
            if self.tool is not None and self.tool != tool:
                self._leave()           # pen turned around: eraser end (or back)
            touching = action in (PEN_DOWN, PEN_MOVE)
            ev = [(EV_ABS, ABS_X, round(min(max(ax, 0.0), 1.0) * PEN_RANGE)),
                  (EV_ABS, ABS_Y, round(min(max(ay, 0.0), 1.0) * PEN_RANGE)),
                  (EV_ABS, ABS_PRESSURE, round(min(max(pressure, 0.0), 1.0) * PRESSURE_MAX) if touching else 0),
                  (EV_ABS, ABS_TILT_X, max(-64, min(63, tilt_x))),
                  (EV_ABS, ABS_TILT_Y, max(-64, min(63, tilt_y)))]
            if self.tool is None:
                ev.append((EV_KEY, tool, 1))    # in range
                self.tool = tool
            ev += [(EV_KEY, BTN_TOUCH, int(touching)),
                   (EV_KEY, BTN_STYLUS, int(bool(flags & PEN_FLAG_BUTTON1))),
                   (EV_KEY, BTN_STYLUS2, int(bool(flags & PEN_FLAG_BUTTON2)))]
            self._emit(ev)

    def _leave(self):
        if self.tool is None:
            return
        self._emit([(EV_ABS, ABS_PRESSURE, 0), (EV_KEY, BTN_TOUCH, 0), (EV_KEY, BTN_STYLUS, 0),
                    (EV_KEY, BTN_STYLUS2, 0), (EV_KEY, self.tool, 0)])
        self.tool = None

    def close(self):
        with self.lock:
            self._leave()
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)


def monitor_layout(mutter):
    """Monitors as GNOME arranges them: [{connector, vendor, product, primary, x, y, w, h}]
    in desktop (logical) pixels."""
    serial, monitors, logical, props = mutter.call(
        "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
        "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None,
        "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})").unpack()
    physical = props.get("layout-mode") == 2
    modes = {}
    for (connector, *_), mode_list, _ in monitors:
        for _id, w, h, _rate, _pref, _scales, mprops in mode_list:
            if mprops.get("is-current"):
                modes[connector] = (w, h)
    out = []
    for x, y, scale, transform, primary, mons, _ in logical:
        for connector, vendor, product, _serial in mons:
            w, h = modes.get(connector, (0, 0))
            if transform % 2:            # rotated a quarter turn
                w, h = h, w
            if not physical and scale > 0:
                w, h = round(w / scale), round(h / scale)
            out.append({"connector": connector, "vendor": vendor, "product": product,
                        "primary": bool(primary), "x": x, "y": y, "w": w, "h": h})
    return out


def virtual_monitor_serials(mutter):
    """{serial: connector} of GNOME's virtual monitors. Connector names get reused; serials
    don't, so a serial that wasn't there before is the monitor we just added."""
    try:
        _s, monitors, _l, _p = mutter.call(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None,
            "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})").unpack()
    except GLib.Error:
        return {}
    return {serial: connector for (connector, vendor, _product, serial), *_ in monitors
            if vendor == "MetaVendor"}


WINDOWS_BUS, WINDOWS_PATH, WINDOWS_IFACE = "org.gnome.Shell", "/io/github/extendx/Windows", "io.github.extendx.Windows"


_window_pictures = {}   # GNOME window id -> its last picture (PNG), for a quick window list


def put_windows_back(mutter, before, timeout=5.0):
    """Tell the "Put Windows Back" GNOME extension which monitor is the device's, so it can
    return the windows that were on it last time. Quietly does nothing without it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        new = [c for serial, c in virtual_monitor_serials(mutter).items() if serial not in before]
        if new:
            try:
                mutter.call(WINDOWS_BUS, WINDOWS_PATH, WINDOWS_IFACE, "Track", GLib.Variant("(s)", (new[0],)))
            except GLib.Error:
                pass                       # extension not installed or not on
            return
        time.sleep(0.2)


# --------------------------------------------------------------------------- sound
def _pw_nodes():
    """{node.name: id} of PipeWire's nodes."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, timeout=5).stdout
        return {o["info"]["props"].get("node.name"): o["id"] for o in json.loads(out or b"[]")
                if o.get("type") == "PipeWire:Interface:Node" and o.get("info")}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _default_sink():
    """node.name of the default speaker, or None."""
    try:
        out = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'node\.name = "([^"]+)"', out)
    return m.group(1) if m else None


def _set_default_sink(name):
    node_id = _pw_nodes().get(name)
    if node_id is not None:
        subprocess.run(["wpctl", "set-default", str(node_id)], capture_output=True, timeout=5)
    return node_id is not None


class AudioForward:
    """The computer's sound, played on the device. While on, an "ExtendX" speaker (a PipeWire
    sink that pipewiresrc creates) is the default output, so apps play into it, and what it
    receives goes to the device as raw PCM. The previous default comes back when it stops."""
    CAPS = "audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=2"

    def __init__(self, send, device_name):
        self.send = send
        self.pending = b""          # PipeWire hands over ~5 ms at a time; send 10 ms chunks
        self.node = f"extendx-sound-{secrets.token_hex(3)}"   # fresh: no sticky default later
        self.previous = None
        props = Gst.Structure.new_empty("props")
        props.set_value("media.class", "Audio/Sink")
        props.set_value("node.name", self.node)
        props.set_value("node.description", f"ExtendX: {device_name}")
        props.set_value("node.latency", "480/48000")          # 10 ms
        self.pipeline = Gst.Pipeline.new("extendx-sound")
        src = Gst.ElementFactory.make("pipewiresrc", None)
        src.set_property("stream-properties", props)
        conv = Gst.ElementFactory.make("audioconvert", None)
        res = Gst.ElementFactory.make("audioresample", None)
        caps = Gst.ElementFactory.make("capsfilter", None)
        caps.set_property("caps", Gst.Caps.from_string(self.CAPS))
        sink = Gst.ElementFactory.make("appsink", None)
        _set(sink, emit_signals=True, sync=False, max_buffers=50, drop=True)
        sink.connect("new-sample", self._on_sample)
        for el in (src, conv, res, caps, sink):
            self.pipeline.add(el)
        src.link(conv) and conv.link(res) and res.link(caps) and caps.link(sink)

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer() if sample else None
        if buf is not None:
            ok, info = buf.map(Gst.MapFlags.READ)
            if ok:
                self.pending += bytes(info.data)
                buf.unmap(info)
                if len(self.pending) >= 1920:          # 10 ms of 48 kHz stereo s16
                    data, self.pending = self.pending, b""
                    self.send(data)
        return Gst.FlowReturn.OK

    def start(self):
        # As a speaker, pipewiresrc only finishes starting once something plays into it, so
        # don't wait for that here.
        threading.Thread(target=self.pipeline.set_state, args=(Gst.State.PLAYING,), daemon=True).start()
        for _ in range(30):                     # the speaker appears in a moment
            if self.node in _pw_nodes():
                self.previous = _default_sink()
                if _set_default_sink(self.node):
                    return True
            time.sleep(0.1)
        log("! couldn't make the ExtendX speaker the default output")
        return False

    def stop(self):
        try:
            if self.previous and _default_sink() == self.node:
                _set_default_sink(self.previous)
        finally:
            self.pipeline.set_state(Gst.State.NULL)


# --------------------------------------------------------------------------- encoders
def _set(el, **props):
    for k, v in props.items():
        k = k.replace("_", "-")
        if el.find_property(k) is None:
            continue
        if isinstance(v, str):
            Gst.util_set_object_arg(el, k, v)
        else:
            el.set_property(k, v)


def make_encoder(name, fps, kbps):
    """Return (codec, encoder element, parser element or None) configured for low latency."""
    gop = fps * 2
    el = Gst.ElementFactory.make(name, None)
    if el is None:
        return None
    if name == "nvh264enc":
        # "hp" (high performance) uses noticeably less GPU time than "hq" for desktop content
        _set(el, preset="low-latency-hp", rc_mode="cbr", bitrate=kbps, gop_size=gop,
             zerolatency=True, bframes=0, rc_lookahead=0)
    elif name in ("nvcudah264enc", "nvautogpuh264enc"):
        _set(el, preset="p1", tune="ultra-low-latency", rc_mode="cbr", bitrate=kbps,
             gop_size=gop, b_frames=0, rc_lookahead=0)
    elif name in ("vah264enc", "vah264lpenc"):
        _set(el, rate_control="cbr", bitrate=kbps, key_int_max=gop, b_frames=0, target_usage=7)
    elif name == "x264enc":
        # "superfast", not "ultrafast": ultrafast switches off CABAC, deblocking and most
        # analysis, which smears desktop text badly. No B-frames (zerolatency), so High
        # profile adds no reordering delay.
        _set(el, tune="zerolatency", speed_preset="superfast", bitrate=kbps,
             key_int_max=gop, bframes=0, threads=0)
    elif name == "openh264enc":
        _set(el, bitrate=kbps * 1000, complexity="low", rate_control="bitrate", gop_size=gop)
    elif name == "vp8enc":
        _set(el, deadline=1, cpu_used=16, end_usage="cbr", target_bitrate=kbps * 1000,
             keyframe_max_dist=gop, lag_in_frames=0, threads=8, error_resilient="default")
        return "vp8", el, None

    parse = Gst.ElementFactory.make("h264parse", None)
    if parse is None:
        return None
    parse.set_property("config-interval", -1)  # SPS/PPS before every keyframe
    return "h264", el, parse


# Order matters for heat and power, not just speed:
#  - vah264*: built-in Radeon/Intel graphics (VA-API). Cheapest, but only exists when the
#    laptop's integrated GPU is enabled (hybrid GPU mode).
#  - x264enc: CPU. Costs ~1.3 cores while the screen changes and ~nothing when still.
#  - nvh264enc: NVENC. An open NVENC session pins the NVIDIA GPU at P0 (~11 W vs ~3.4 W
#    idle on an RTX 3050) for as long as a client is connected, even on a still desktop.
#    Use it (--encoder nvh264enc) only for video/animation-heavy use.
ENCODER_ORDER = ["vah264lpenc", "vah264enc", "x264enc", "nvh264enc", "nvcudah264enc",
                 "openh264enc", "vp8enc"]


def available_encoders(client_codecs):
    out = []
    for n in ENCODER_ORDER:
        codec = "vp8" if n == "vp8enc" else "h264"
        if codec in client_codecs and Gst.ElementFactory.find(n) is not None:
            out.append(n)
    return out


def encoder_launch(name, fps, kbps):
    """GStreamer fragment (raw video in, encoded out) for the native helper -> (str, codec)."""
    gop = fps * 2
    h264_out = "h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au"
    if name == "x264enc":
        return (f"videoconvert n-threads=4 ! video/x-raw,format=I420 ! x264enc tune=zerolatency "
                f"speed-preset=superfast bitrate={kbps} key-int-max={gop} bframes=0 threads=0 ! "
                f"{h264_out}", "h264")
    if name == "nvh264enc":
        return (f"videoconvert n-threads=4 ! video/x-raw,format=NV12 ! nvh264enc preset=low-latency-hp "
                f"rc-mode=cbr bitrate={kbps} gop-size={gop} zerolatency=true bframes=0 ! "
                f"video/x-h264,profile=constrained-baseline ! {h264_out}", "h264")
    if name in ("vah264enc", "vah264lpenc"):
        return (f"videoconvert n-threads=4 ! video/x-raw,format=NV12 ! {name} rate-control=cbr "
                f"bitrate={kbps} key-int-max={gop} b-frames=0 target-usage=7 ! {h264_out}", "h264")
    if name == "openh264enc":
        return (f"videoconvert ! video/x-raw,format=I420 ! openh264enc bitrate={kbps * 1000} "
                f"complexity=low gop-size={gop} ! video/x-h264,profile=constrained-baseline ! {h264_out}", "h264")
    if name == "vp8enc":
        return (f"videoconvert ! video/x-raw,format=I420 ! vp8enc deadline=1 cpu-used=16 end-usage=cbr "
                f"target-bitrate={kbps * 1000} keyframe-max-dist={gop} lag-in-frames=0 threads=8 "
                f"error-resilient=default", "vp8")
    return None


class NativePipeline:
    """Runs capture/extendx-capture for one stream size. Looks enough like a Gst.Pipeline
    (set_state / get_bus().remove_signal_watch()) for the session's rebuild/teardown code."""

    def __init__(self, session, node, w, h, fps, launch, mirror=False):
        self.s = session
        self.argv = [HELPER, "--node", str(node), "--width", str(w), "--height", str(h),
                     "--fps", str(fps), "--encode", launch] + (["--mirror"] if mirror else [])
        self.size = (w, h)
        self.proc = None
        self.stopped = False

    def set_state(self, state):
        if state == Gst.State.PLAYING and self.proc is None:
            self.proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE)  # buffered: read(n) returns n bytes
            threading.Thread(target=self._reader, daemon=True).start()
            threading.Thread(target=self._stderr, daemon=True).start()
        elif state == Gst.State.NULL and self.proc is not None and not self.stopped:
            self.stopped = True
            try:
                self.proc.stdin.close()      # helper exits on stdin EOF
                self.proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        return Gst.StateChangeReturn.SUCCESS

    def get_bus(self):
        return self

    def remove_signal_watch(self):
        pass

    def keyframe(self):
        try:
            self.proc.stdin.write(b"K")
            self.proc.stdin.flush()
        except (OSError, AttributeError, ValueError):
            pass

    def _stderr(self):
        for line in self.proc.stderr:
            line = line.decode(errors="replace").strip()
            if line and not line.startswith("extendx-capture: stream "):
                log("  [capture]", line)

    def _reader(self):
        out = self.proc.stdout
        try:
            while True:
                hdr = out.read(5)
                if len(hdr) < 5:
                    break
                typ, length = struct.unpack("<BI", hdr)
                data = out.read(length) if length else b""
                if len(data) < length:
                    break
                if typ == 1:
                    pts = struct.unpack_from("<Q", data, 1)[0]
                    self.s._deliver(bool(data[0] & 1), pts, data[9:], self.size)
                elif typ == 2:
                    if not self.s.gnome_pointer:   # the GNOME helper knows better
                        self.s._send_cursor(*struct.unpack("<iiB", data))
                elif typ == 3:
                    self.s._send_sprite(*struct.unpack_from("<iiII", data), data[16:])
                elif typ == 4:
                    self.size = struct.unpack("<II", data)
                elif typ == 6:      # mirroring: the monitor's own size (touches map to it)
                    self.s.src_size = struct.unpack("<II", data)
                elif typ == 5:
                    g, e, c = struct.unpack("<III", data)
                    self.s.helper_stats = (self.s.helper_stats[0] + g, self.s.helper_stats[1] + e,
                                           self.s.helper_stats[2] + c, max(self.s.helper_stats[3], g))
        except (OSError, ValueError):
            pass
        if not self.stopped:
            try:
                rc = self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                rc = "still running"
            log(f"  [capture] helper stopped (exit {rc})")
            self.s._native_died()


# --------------------------------------------------------------------------- one client session
class ClientSession:
    def __init__(self, sock, addr, mutter, args):
        self.sock, self.addr, self.m, self.args = sock, addr, mutter, args
        self.on_ready = None
        self.device_id = None
        self.monitor = None
        self.pipeline = None
        self.sink = None
        self.alive = True
        self.out_q = queue.Queue(maxsize=2)
        self.need_key = True
        self.acks = False
        self.inflight = 0
        self.cv = threading.Condition()
        self.stats = {"sent": 0, "dropped": 0, "bytes": 0, "lat": 0.0, "n": 0}
        self.size = (0, 0)          # current stream size (what touches map to, unless mirroring)
        self.mirror = False         # recording an existing monitor instead of adding one
        self.window_id = None       # ...or just this window (self.mirror is then True too)
        self.window_ids = []        # GNOME ids of the window list last sent to the device
        self.window_gen = 0         # ...and its number (pictures of older lists are dropped)
        self.rotate = False         # the app can be held upright: portrait sizes are meant
        self.audio_ok = False       # the app can play the computer's sound
        self.audio = None           # AudioForward while the sound plays on the device
        self.audio_lock = threading.Lock()
        self.src_size = None        # mirroring: the mirrored monitor's size, before scaling
        self.pen = None             # PenDevice, when the device has a pen and uinput is allowed
        self.pen_axes = (1.0, 0, 0) # pressure, tilt x, tilt y (sent just before each pen event)
        self.pen_area = None        # (monitor rect, desktop rect, when looked up)
        self.keys_down = set()      # keysyms the device holds (released if it goes away)
        self.codec = None
        self.src_caps = None        # capsfilter that decides the virtual monitor size
        self.node = None            # PipeWire node of the virtual monitor
        self.enc_name = None
        self.want_size = (0, 0)
        self.pipe_lock = threading.RLock()
        self.capture = "shm"
        self.cursor_ok = False      # client draws the cursor itself (native capture)
        self.fps = 60               # what the device asked for, capped by --fps
        self.helper_stats = (0, 0, 0, 0)  # GNOME frames, encoded, cursor updates, best 1-s GNOME fps
        self.send_lock = threading.Lock()
        self.header_sent = False
        self.last_sprite = None     # sent again right after the header
        self.last_cursor = None
        self.gnome_pointer = False  # the GNOME helper extension reports the pointer
        self.awaiting_first = False   # set after a (re)build until its first frame arrives
        self.last_sample = time.monotonic()
        self.last_rx = time.monotonic()
        self.heartbeat = False
        self.enc_in = collections.deque(maxlen=16)  # encoder input times, for latency stats
        self.sent_at = collections.deque(maxlen=64)  # send times of unacked frames (acks come in order)
        self.rtt = []                                # frame -> ack round trips this period (ms)
        self.failed = threading.Event()
        self.first_frame = threading.Event()

    # client -> host: one JSON line
    def _read_hello(self):
        buf = b""
        while b"\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("client closed during hello")
            buf += chunk
            if len(buf) > 65536:
                raise ValueError("hello too large")
        line, rest = buf.split(b"\n", 1)
        return json.loads(line), rest

    def _send_line(self, obj):
        self.sock.sendall((json.dumps(obj) + "\n").encode())

    def _read_line(self, buf, timeout):
        """Next JSON line from the device, reusing bytes already read. -> (obj, rest)"""
        deadline = time.time() + timeout
        while b"\n" not in buf:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError("device took too long to answer")
            self.sock.settimeout(left)
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("device closed the connection")
            buf += chunk
            if len(buf) > 65536:
                raise ValueError("message too large")
        line, rest = buf.split(b"\n", 1)
        return json.loads(line), rest

    def _authenticate(self, hello, buf):
        """Key exchange, then: paired devices prove they hold their key; new ones enter the
        PIN shown here. Afterwards the connection is encrypted (self.sock is replaced)."""
        global _pairing_session
        dev = str(hello.get("device_id") or "")[:64]
        name = str(hello.get("name", "device"))[:64]
        commit = str(hello.get("commit") or "")
        if hello.get("enc") != ENC_VERSION or not hello.get("auth") or not dev or len(commit) != 64:
            raise RuntimeError("This ExtendX app is too old. Update it to connect.")
        open_mode = bool(self.args.no_pairing)
        trusted = load_trusted()
        entry = trusted.get(dev) if not open_mode else None
        known = bool(entry and entry.get("v") == ENC_VERSION)   # older pairings sent the key in the clear
        nonce = secrets.token_hex(16)
        priv = ec.generate_private_key(ec.SECP256R1())
        my_pub = priv.public_key().public_bytes(serialization.Encoding.DER,
                                                serialization.PublicFormat.SubjectPublicKeyInfo)
        hid = host_id()
        # "commit" echoes the device's: over USB the cable can still hold an earlier session's
        # greeting, and this tells the device which greeting answers its own hello.
        self._send_line({"v": 1, "auth": "hello", "enc": ENC_VERSION, "host_id": hid, "host": computer_name(),
                         "commit": commit, "nonce": nonce, "known": known, "open": open_mode,
                         "pub": base64.b64encode(my_pub).decode()})
        msg, buf = self._read_line(buf, 15)
        if msg.get("cancel"):
            raise RuntimeError("cancelled on the device")
        try:
            dev_pub = base64.b64decode(str(msg.get("pub", "")), validate=True)
        except ValueError:
            dev_pub = b""
        if not dev_pub or not hmac.compare_digest(hashlib.sha256(dev_pub).hexdigest(), commit.lower()):
            raise RuntimeError("the device's key doesn't match what it promised")
        try:
            peer = serialization.load_der_public_key(dev_pub)
            z = priv.exchange(ec.ECDH(), peer)
        except (ValueError, TypeError):
            raise RuntimeError("the device sent an unusable key") from None
        t = transcript(dev, hid, nonce, commit, my_pub, dev_pub)

        pair_key = None
        if open_mode:
            self._send_line({"v": 1, "auth": "ok"})
        elif known and isinstance(msg.get("proof"), str) and hmac.compare_digest(
                auth_proof(bytes.fromhex(entry["key"]), t), msg["proof"]):
            pair_key = bytes.fromhex(entry["key"])
            trusted[dev]["last_seen"] = int(time.time())
            save_trusted(trusted)
            self.device_id = dev
            self._send_line({"v": 1, "auth": "ok"})
        else:
            if known and msg.get("proof"):
                log(f"! {name} ({self.addr[0]}) sent a wrong key, asking for a PIN")
            pair_key, buf = self._pair(dev, name, z, t, buf)
            self._send_line({"v": 1, "auth": "paired"})
        to_dev, from_dev = session_keys(z, pair_key, t)
        self.sock = SecureSocket(self.sock, to_dev, from_dev, pending=buf)
        return b""

    def _pair(self, dev, name, z, t, buf):
        """New device: show the PIN; the device checks it and confirms. -> (key, buf)"""
        global _pairing_session
        if not _pairing_lock.acquire(blocking=False):
            raise RuntimeError("Another device is pairing right now. Try again in a minute.")
        try:
            _pairing_session = self
            pin = pairing_pin(t)
            log(f"  PAIRING {name} ({self.addr[0]}): enter PIN {pin} on the device")
            event("pair_request", name=name, address=self.addr[0], pin=pin, device_id=dev)
            self._send_line({"v": 1, "auth": "pin", "tries": PIN_TRIES})
            msg, buf = self._read_line(buf, PIN_TIMEOUT)
            if msg.get("cancel"):
                raise RuntimeError("pairing cancelled on the device")
            if not hmac.compare_digest(str(msg.get("confirm", "")), pair_confirm(z, t)):
                raise RuntimeError("pairing failed: the PIN didn't match")
            key = new_pairing_key(z, t)
            trusted = load_trusted()
            trusted[dev] = {"name": name, "key": key.hex(), "v": ENC_VERSION, "added": int(time.time()),
                            "last_seen": int(time.time())}
            save_trusted(trusted)
            log(f"  paired with {name}")
            event("pair_done", ok=True, name=name, device_id=dev)
            self.device_id = dev
            return key, buf
        except Exception as e:
            event("pair_done", ok=False, name=name, device_id=dev, message=str(e))
            raise
        finally:
            _pairing_session = None
            _pairing_lock.release()

    def _choose_size(self, w, h):
        # Apps that can rotate ask for a portrait monitor when held upright; older apps'
        # sizes are always taken as landscape. The size cap applies to the long side.
        portrait = self.rotate and h > w
        w, h = max(w, h), min(w, h)
        cap = self.args.max_width
        if w > cap:
            h = round(h * cap / w)
            w = cap
        w, h = w - (w % 2), h - (h % 2)
        return (h, w) if portrait else (w, h)

    def _build_pipeline(self, node, enc_name, w, h, capture="shm"):
        fps, kbps = self.fps, self.kbps()
        if capture == "native":
            made = encoder_launch(enc_name, fps, kbps)
            if made is None:
                return None
            launch, codec = made
            self.sink = None
            return codec, NativePipeline(self, node, w, h, fps, launch, mirror=self.mirror)
        made = make_encoder(enc_name, fps, kbps)
        if made is None:
            return None
        codec, enc, parse = made
        p = Gst.Pipeline.new("extendx")
        src = Gst.ElementFactory.make("pipewiresrc", None)
        # Mutter gives a node *id*; "path" takes ids ("target-object" wants a serial/name).
        src.set_property("path", str(node))
        caps = Gst.ElementFactory.make("capsfilter", None)
        if capture == "dmabuf":
            # GPU path. GNOME blits the monitor into a GPU buffer and moves on; the
            # RGB->NV12 conversion and the copy to RAM happen here, in our process, on
            # the GPU. The "shm" path instead makes GNOME repaint the monitor a second
            # time and read it back synchronously in its own main loop, which stalls the
            # compositor and makes the cursor on the *main* screen stutter.
            # No keepalive here: it would pin one of GNOME's buffers (see "shm" note).
            _set(src, do_timestamp=True)
            caps.set_property("caps", Gst.Caps.from_string(
                f"video/x-raw(memory:DMABuf),width={w},height={h},max-framerate={fps}/1"))
            front = [src, caps]
            for name, props in (("glupload", {}), ("glcolorconvert", {})):
                front.append(Gst.ElementFactory.make(name, None))
            glcaps = Gst.ElementFactory.make("capsfilter", None)
            glcaps.set_property("caps", Gst.Caps.from_string("video/x-raw(memory:GLMemory),format=NV12"))
            down = Gst.ElementFactory.make("gldownload", None)
            syscaps = Gst.ElementFactory.make("capsfilter", None)
            syscaps.set_property("caps", Gst.Caps.from_string("video/x-raw,format=NV12"))
            front += [glcaps, down, syscaps]
        else:
            # Memory path (fallback). use-bufferpool=false copies each frame out and hands
            # GNOME's buffer straight back: GNOME only repaints a virtual monitor when the
            # consumer has a free buffer ("passive frame clock").
            # Re-send the last frame every 250 ms as a safety net for decoders that hold a
            # frame back; every re-send is a full encode, so it's kept infrequent.
            _set(src, do_timestamp=True, keepalive_time=250, use_bufferpool=False)
            caps.set_property("caps", Gst.Caps.from_string(
                f"video/x-raw,width={w},height={h},max-framerate={fps}/1"))
            front = [src, caps]
        self.src_caps = caps
        enc.get_static_pad("sink").add_probe(
            Gst.PadProbeType.BUFFER, lambda *_: (self.enc_in.append(time.monotonic()), Gst.PadProbeReturn.OK)[1])
        q = Gst.ElementFactory.make("queue", None)
        _set(q, max_size_buffers=1, leaky="downstream")
        conv = Gst.ElementFactory.make("videoconvert", None)
        _set(conv, n_threads=4)
        sink = Gst.ElementFactory.make("appsink", None)
        _set(sink, emit_signals=True, sync=False, max_buffers=2, drop=False)
        # Pin 4:2:0 input. Left alone, videoconvert hands x264 Y444 (to keep BGRx chroma)
        # and x264 emits High 4:4:4, which Android hardware decoders can't play.
        fmt = Gst.ElementFactory.make("capsfilter", None)
        pix = "I420" if enc_name in ("x264enc", "openh264enc", "vp8enc") else "NV12"
        fmt.set_property("caps", Gst.Caps.from_string(f"video/x-raw,format={pix}"))
        chain = front + [q, conv, fmt, enc]
        if codec == "h264" and enc_name in BASELINE_OK:
            prof = Gst.ElementFactory.make("capsfilter", None)
            prof.set_property("caps", Gst.Caps.from_string("video/x-h264,profile=constrained-baseline"))
            chain.append(prof)
        if parse:
            chain.append(parse)
        if codec == "h264":
            out_caps = Gst.ElementFactory.make("capsfilter", None)
            out_caps.set_property("caps", Gst.Caps.from_string(
                "video/x-h264,stream-format=byte-stream,alignment=au"))
            chain.append(out_caps)
        chain.append(sink)
        for e in chain:
            p.add(e)
        for a, b in zip(chain, chain[1:]):
            if not a.link(b):
                log(f"! could not link {a.get_name()} -> {b.get_name()}")
                return None
        sink.connect("new-sample", self._on_sample)
        bus = p.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_error)
        self.sink = sink
        return codec, p

    def _on_error(self, _bus, msg):
        err, dbg = msg.parse_error()
        log("! pipeline error:", err.message)
        self.failed.set()
        if self.first_frame.is_set() and self.alive:
            # let the watchdog-style rebuild recover instead of dropping the client
            threading.Thread(target=self._rebuild, args=self.want_size, daemon=True).start()

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.ERROR
        buf = sample.get_buffer()
        self.last_sample = time.monotonic()
        self.awaiting_first = False
        key = not buf.has_flags(Gst.BufferFlags.DELTA_UNIT)
        if self.need_key and not key:
            return Gst.FlowReturn.OK           # wait for a keyframe after a drop
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        data = bytes(info.data)
        buf.unmap(info)
        pts = buf.pts if buf.pts != Gst.CLOCK_TIME_NONE else time.monotonic_ns()
        if self.enc_in:  # encoders here are 1-in-1-out (zero latency), so FIFO matches
            self.stats["lat"] += (time.monotonic() - self.enc_in.popleft()) * 1000
            self.stats["n"] += 1
        st = sample.get_caps().get_structure(0)
        size = (st.get_value("width"), st.get_value("height"))
        try:
            self.out_q.put_nowait((key, pts // 1000, data, size))
            self.need_key = False
            self.first_frame.set()
        except queue.Full:
            # network can't keep up: drop, ask the encoder for a fresh keyframe
            self.stats["dropped"] += 1
            self.need_key = True
            self._request_keyframe()
        return Gst.FlowReturn.OK

    def _deliver(self, key, pts_us, data, size):
        """Encoded frame from the native helper (same path as _on_sample)."""
        self.last_sample = time.monotonic()
        self.awaiting_first = False
        if self.need_key and not key:
            return
        try:
            self.out_q.put_nowait((key, pts_us, data, size))
            self.need_key = False
            self.first_frame.set()
        except queue.Full:
            self.stats["dropped"] += 1
            self.need_key = True
            self._request_keyframe()

    def _native_died(self):
        log("! capture helper exited")
        self.failed.set()
        if self.window_id is not None and self.first_frame.is_set() and self.alive:
            # The shown window closed (GNOME ends its stream): go back to extending.
            log("  the shown window closed; extending the desktop again")
            self._send_unacked(json.dumps({"closed": True}).encode(), FLAG_WINDOWS)
            threading.Thread(target=self.set_mode, args=(False,), daemon=True).start()
            return
        if self.first_frame.is_set() and self.alive:
            threading.Thread(target=self._rebuild, args=self.want_size, daemon=True).start()

    def _send_unacked(self, payload, flags):
        if not self.header_sent or not self.alive:
            return
        try:
            with self.send_lock:
                self.sock.sendall(struct.pack(FRAME_HDR, len(payload), flags, 0) + payload)
        except OSError:
            pass

    def _send_cursor(self, x, y, visible):
        self.last_cursor = (x, y, visible)
        self._send_unacked(struct.pack(">iiB", x, y, visible), FLAG_CURSOR)

    def pointer_from_gnome(self, x, y, mon_w, mon_h, visible):
        """The GNOME helper extension's report of the pointer on our monitor, in desktop
        pixels. GNOME 50 often stops sending pointer moves in the stream, so once the helper
        reports, it alone says where the device draws the pointer (the stream still brings
        the pointer's picture)."""
        w, h = self.size
        if self.mirror or not isinstance(self.pipeline, NativePipeline) or min(w, h, mon_w, mon_h) <= 0:
            return
        self.gnome_pointer = True
        self._send_cursor(round(x * w / mon_w), round(y * h / mon_h), 1 if visible else 0)

    def _send_sprite(self, hx, hy, w, h, rgba):
        self.last_sprite = struct.pack(">iiII", hx, hy, w, h) + rgba
        self._send_unacked(self.last_sprite, FLAG_SPRITE)

    def _request_keyframe(self):
        if isinstance(self.pipeline, NativePipeline):
            self.pipeline.keyframe()
            return
        if self.sink is not None:
            # same event GstVideo's force_key_unit helper builds (avoids needing GstVideo typelib)
            st = Gst.Structure.new_from_string("GstForceKeyUnit, all-headers=(boolean)true, count=(uint)0")
            self.sink.send_event(Gst.Event.new_custom(Gst.EventType.CUSTOM_UPSTREAM, st))

    def _send_packet(self, data, flags, pts):
        if self.acks:
            with self.cv:
                waited = time.monotonic()
                while self.alive and self.inflight >= max(MAX_INFLIGHT, self.fps // 30):
                    self.cv.wait(0.5)
                    # No acks for this long: the app is gone. Over a USB cable nothing else
                    # tells us (no TCP reset), and the virtual monitor must not linger.
                    if time.monotonic() - waited > ACK_TIMEOUT:
                        raise OSError("device stopped responding")
                self.inflight += 1
        with self.send_lock:
            self.sock.sendall(struct.pack(FRAME_HDR, len(data), flags, pts) + data)
        if self.acks:
            self.sent_at.append(time.monotonic())

    def _sender(self):
        sent_size = self.size
        try:
            while self.alive:
                try:
                    key, pts, data, size = self.out_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if size != sent_size:
                    cfg = json.dumps({"codec": self.codec, "width": size[0], "height": size[1]}).encode()
                    self._send_packet(cfg, FLAG_CONFIG, 0)
                    sent_size = self.size = size
                    log(f"  display resized to {size[0]}x{size[1]}")
                    event("resized", width=size[0], height=size[1])
                self._send_packet(data, FLAG_KEYFRAME if key else 0, pts)
                self.stats["sent"] += 1
                self.stats["bytes"] += len(data)
        except OSError:
            pass
        self.close()

    def _stats_loop(self):
        period = 2 if EVENTS else 5
        while self.alive:
            time.sleep(period)
            st = self.stats
            rtt, self.rtt = self.rtt, []
            rtt_avg = round(sum(rtt) / len(rtt), 1) if rtt else None
            event("stats", fps=round(st["sent"] / period), mbit=round(st["bytes"] * 8 / period / 1e6, 1),
                  dropped=st["dropped"], rtt=rtt_avg, rtt_max=round(max(rtt), 1) if rtt else None)
            if not self.args.stats:
                self.stats = {"sent": 0, "dropped": 0, "bytes": 0, "lat": 0.0, "n": 0}
                self.helper_stats = (0, 0, 0, 0)
                continue
            lat = st["lat"] / st["n"] if st["n"] else 0
            hs, self.helper_stats = self.helper_stats, (0, 0, 0, 0)
            native = (f"  | GNOME {hs[0] / period:.0f} fps (peak {hs[3]}), encoded {hs[1] / period:.0f} fps, "
                      f"cursor {hs[2] / period:.0f}/s") if self.capture == "native" else ""
            link = f"  link {rtt_avg} ms (max {max(rtt):.0f})" if rtt else ""
            log(f"  {st['sent'] / period:.0f} fps  {st['bytes'] * 8 / period / 1e6:.1f} Mbit/s  "
                f"dropped {st['dropped']}  encode {lat:.1f} ms  in-flight {self.inflight}{link}{native}")
            self.stats = {"sent": 0, "dropped": 0, "bytes": 0, "lat": 0.0, "n": 0}

    def resize(self, w, h):
        w, h = self._choose_size(int(w), int(h))
        if w < 320 or h < 200 or self.node is None:
            return
        log(f"  resize requested: {w}x{h}")
        self.want_size = (w, h)
        self._rebuild(w, h)

    def _rebuild(self, w, h):
        """Restart capture+encoder at w x h on the same GNOME stream.

        Reconnecting with a new size makes GNOME resize the *same* virtual monitor
        (windows stay on it) in ~0.3 s. Renegotiating caps on a running pipeline
        took 2-30 s and could leave the stream stalled, so we don't do that.
        """
        with self.pipe_lock:
            if not self.alive or self.node is None:
                return
            old, self.pipeline = self.pipeline, None
            if old is not None:
                old.set_state(Gst.State.NULL)
                old.get_bus().remove_signal_watch()
            self.enc_in.clear()
            self.need_key = True
            if self.window_id is not None:
                # GNOME sends a window's picture to a reader only when it starts or when the
                # window changes, so a reader joining its stream later could wait forever.
                # A window gets a fresh stream instead.
                self._fresh_window_stream(w, h)
                return
            built = self._build_pipeline(self.node, self.enc_name, w, h, self.capture)
            if built is None:
                log("! could not rebuild pipeline")
                self.close()
                return
            _, self.pipeline = built
            self.last_sample = time.monotonic()
            self.awaiting_first = True
            self.pipeline.set_state(Gst.State.PLAYING)

    def _watchdog(self):
        """Restart capture if a (re)build never produced a frame, or if the shm path (which
        re-sends every 250 ms) goes silent. In dmabuf mode a still screen legitimately
        sends nothing, so silence alone isn't a stall there."""
        while self.alive:
            time.sleep(1)
            # The app pings every second. Silence means it's gone without saying bye
            # (killed, crashed); over a USB cable nothing else would tell us.
            if self.heartbeat and time.monotonic() - self.last_rx > HEARTBEAT_TIMEOUT:
                log(f"! {self.addr[0]} stopped responding, removing its display")
                self.close()
                return
            silent = time.monotonic() - self.last_sample > 3
            if self.alive and silent and (self.awaiting_first or self.capture == "shm"):  # native/dmabuf: still screen = no frames
                log("! no frames for 3 s, restarting capture")
                self._rebuild(*self.want_size)

    def kbps(self):
        """More frames need more bits: scale the base bitrate up to 2x at >=120 fps."""
        return int(self.args.bitrate * min(max(self.fps / 60, 1.0), 2.0))

    def set_fps(self, fps):
        fps = max(10, min(int(fps), self.args.fps))
        if fps == self.fps:
            return
        log(f"  frame rate requested: {fps} fps")
        event("fps", fps=fps)
        self.fps = fps
        # Same mechanism as a resize: reconnect at the new max frame rate (GNOME updates
        # the virtual monitor's refresh rate) and restart the encoder.
        self._rebuild(*self.want_size)

    def _input_loop(self, rest):
        buf = rest
        try:
            while self.alive:
                while len(buf) >= INPUT_LEN:
                    typ, action, slot, x, y = struct.unpack_from(INPUT_FMT, buf)
                    buf = buf[INPUT_LEN:]
                    if typ == MSG_TOUCH:
                        # Mirroring: the picture is scaled; GNOME wants the monitor's pixels.
                        w, h = self.src_size if self.mirror and self.src_size else self.size
                        x = min(max(x, 0.0), 1.0) * (w - 1)
                        y = min(max(y, 0.0), 1.0) * (h - 1)
                        mon = self.monitor
                        if mon is not None and w > 0:
                            mon.touch(action, slot, x, y)
                    elif typ == MSG_PEN_AXES:
                        sx = action - 256 if action > 127 else action
                        sy = slot - 256 if slot > 127 else slot
                        self.pen_axes = (x, sx, sy)
                    elif typ == MSG_PEN:
                        self._pen(action, slot, x, y)
                    elif typ == MSG_KEY:
                        self._key(int(x), action == 1)
                    elif typ == MSG_MODE:
                        window = None
                        if x >= 1.5:
                            i = int(y)
                            window = self.window_ids[i] if 0 <= i < len(self.window_ids) else None
                            if window is None:
                                continue
                        threading.Thread(target=self.set_mode, args=(x >= 0.5, window), daemon=True).start()
                    elif typ == MSG_WINDOWS:
                        threading.Thread(target=self.send_window_list, daemon=True).start()
                    elif typ == MSG_AUDIO:
                        threading.Thread(target=self.set_audio, args=(x >= 0.5,), daemon=True).start()
                    elif typ == MSG_KEYFRAME:
                        self._request_keyframe()
                    elif typ == MSG_FPS:
                        self.set_fps(x)
                    elif typ == MSG_RESIZE:
                        self.resize(x, y)
                    elif typ == MSG_BYE:      # device is leaving (needed over USB: no TCP FIN)
                        raise EOFError
                    elif typ == MSG_ACK:
                        if self.sent_at:   # time for a frame to reach the device and its ack to return
                            self.rtt.append((time.monotonic() - self.sent_at.popleft()) * 1000)
                        with self.cv:
                            self.inflight = max(0, self.inflight - 1)
                            self.cv.notify()
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                self.last_rx = time.monotonic()
                buf += chunk
        except (OSError, GLib.Error, EOFError):
            pass
        self.close()

    def _key(self, keysym, pressed):
        mon = self.monitor
        if mon is None or not 0 < keysym < 0x1000000:
            return
        if pressed:
            self.keys_down.add(keysym)
        elif keysym in self.keys_down:
            self.keys_down.discard(keysym)
        else:
            return
        mon.key(keysym, pressed)

    def _release_keys(self):
        """No modifier may stay held after the device leaves or the stream restarts."""
        mon, keys, self.keys_down = self.monitor, self.keys_down, set()
        if mon is not None:
            for k in keys:
                try:
                    mon.key(k, False)
                except GLib.Error:
                    pass

    def _pen_target(self):
        """Where the device's screen is on the desktop -> (monitor rect, desktop rect).
        Looked up again every 2 s: the person may rearrange monitors."""
        now = time.monotonic()
        if self.window_id is not None:
            # One window: its picture's place on the desktop. Windows move, so look often.
            if self.pen_area and now - self.pen_area[2] < 0.5:
                return self.pen_area[0], self.pen_area[1]
            rect = self.m.call(WINDOWS_BUS, WINDOWS_PATH, WINDOWS_IFACE, "WindowRect",
                               GLib.Variant("(t)", (self.window_id,)), "((iiii))")[0]
            mons = monitor_layout(self.m)
            if rect[2] <= 0 or rect[3] <= 0 or not mons:
                return None
            x0, y0 = min(a["x"] for a in mons), min(a["y"] for a in mons)
            x1, y1 = max(a["x"] + a["w"] for a in mons), max(a["y"] + a["h"] for a in mons)
            desk = (x0, y0, max(1, x1 - x0), max(1, y1 - y0))
            self.pen_area = (tuple(rect), desk, now)
            return self.pen_area[0], desk
        if self.pen_area and now - self.pen_area[2] < 2:
            return self.pen_area[0], self.pen_area[1]
        mons = monitor_layout(self.m)
        if self.mirror:
            want = self.args.mirror_monitor
            mine = [m for m in mons if (m["connector"] == want if want else m["primary"])]
        else:
            # Our virtual monitor: GNOME names them Meta-N / MetaVendor. Prefer one of our size.
            virt = [m for m in mons if m["vendor"] == "MetaVendor" or m["connector"].startswith("Meta-")]
            w, h = self.size
            mine = [m for m in virt if (m["w"], m["h"]) == (w, h)] or virt
        if not mine or not mons:
            return None
        m = mine[-1]
        x0, y0 = min(a["x"] for a in mons), min(a["y"] for a in mons)
        x1, y1 = max(a["x"] + a["w"] for a in mons), max(a["y"] + a["h"] for a in mons)
        desk = (x0, y0, max(1, x1 - x0), max(1, y1 - y0))
        self.pen_area = ((m["x"], m["y"], m["w"], m["h"]), desk, now)
        return self.pen_area[0], desk

    def _pen(self, action, flags, nx, ny):
        if self.pen is None:
            return
        try:
            area = self._pen_target()
        except GLib.Error:
            area = None
        if area is None:
            return
        (mx, my, mw, mh), (dx, dy, dw, dh) = area
        ax = (mx + min(max(nx, 0.0), 1.0) * mw - dx) / dw
        ay = (my + min(max(ny, 0.0), 1.0) * mh - dy) / dh
        pressure, tx, ty = self.pen_axes
        self.pen.update(action, flags, ax, ay, pressure, tx, ty)

    def mode_name(self):
        return "window" if self.window_id is not None else "mirror" if self.mirror else "extend"

    def modes(self):
        """What this session can switch between. Mirroring and one window need the native
        helper; one window also needs GNOME Helper, which the device hears about when it asks
        for the window list."""
        return ["extend", "mirror", "window"] if self.capture == "native" else ["extend"]

    def send_window_list(self):
        """Send the device the windows it could show (GNOME Helper lists them)."""
        try:
            wins = self.m.call(WINDOWS_BUS, WINDOWS_PATH, WINDOWS_IFACE, "ListWindows",
                               None, "(a(tss))")[0]
        except GLib.Error:
            self._send_unacked(json.dumps({"error": "helper"}).encode(), FLAG_WINDOWS)
            return
        self.window_ids = ids = [w[0] for w in wins]
        self.window_gen = gen = (self.window_gen + 1) & 0xFFFF
        self._send_unacked(json.dumps({"windows": [{"title": t, "app": a} for _, t, a in wins],
                                       "gen": gen,
                                       "shown": ids.index(self.window_id)
                                       if self.window_id in ids else -1}).encode(),
                           FLAG_WINDOWS)
        # Then a small picture of each, so the right one is easy to spot: the ones we already
        # have at once, then fresh ones, asked for all together (GNOME makes them in parallel).
        for i, wid in enumerate(ids):
            if wid in _window_pictures:
                self._send_unacked(struct.pack(">HH", gen, i) + _window_pictures[wid], FLAG_THUMB)

        def picture(i, wid):
            if not self.alive or gen != self.window_gen:
                return
            try:
                png = bytes(self.m.call(WINDOWS_BUS, WINDOWS_PATH, WINDOWS_IFACE, "Thumbnail",
                                        GLib.Variant("(tu)", (wid, 400)), "(ay)")[0])
            except GLib.Error:
                return      # an older GNOME Helper: names only
            if png and png != _window_pictures.get(wid):
                _window_pictures[wid] = png
                if self.alive and gen == self.window_gen:
                    self._send_unacked(struct.pack(">HH", gen, i) + png, FLAG_THUMB)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for i, wid in enumerate(ids):
                pool.submit(picture, i, wid)
        for wid in list(_window_pictures):   # forget closed windows
            if wid not in ids:
                _window_pictures.pop(wid, None)

    def _stop_monitor(self):
        mon, self.monitor = self.monitor, None
        if mon is None:
            return
        mon.stop()
        if mon.virtual:   # a virtual monitor was unplugged: GNOME reconfigures
            with _monitor_gate:
                _monitor_state["removed_at"] = time.monotonic()

    def set_audio(self, on):
        """Play the computer's sound on the device (on) or on the computer again (off)."""
        with self.audio_lock:
            if on and self.audio is None and self.audio_ok and self.alive:
                try:
                    a = AudioForward(lambda d: self._send_unacked(d, FLAG_AUDIO), getattr(self, "name", None) or "device")
                except (GLib.Error, TypeError, AttributeError) as e:
                    log("! sound on the device unavailable:", e)
                    return
                a.start()
                self.audio = a
                log("  sound: playing on the device")
                event("audio", on=True)
            elif not on and self.audio is not None:
                a, self.audio = self.audio, None
                a.stop()
                log("  sound: back on this computer")
                event("audio", on=False)

    def set_mode(self, mirror, window_id=None):
        """Switch between adding a monitor, mirroring one and showing one window, keeping
        the connection."""
        with self.pipe_lock:
            if window_id is not None:
                mirror = True      # a window is shown like a mirrored monitor: fitted
            if not self.alive or self.node is None or (mirror, window_id) == (self.mirror, self.window_id):
                return
            if mirror and "mirror" not in self.modes():
                log("! mirroring needs the native capture helper")
                return
            log(f"  switching to {'one window' if window_id is not None else 'mirror' if mirror else 'extend'} mode")
            self.window_id = window_id
            self.pen_area = None
            self._release_keys()
            old, self.pipeline = self.pipeline, None
            if old is not None:
                old.set_state(Gst.State.NULL)
                old.get_bus().remove_signal_watch()
            self.need_key = True
            self.mirror = mirror
            cursor_mode = 2 if self.capture == "native" else 1
            w, h = self.want_size
            if mirror and window_id is None:   # a wide screen fitted into a portrait box shrinks
                w, h = max(w, h), min(w, h)
            if window_id is not None:
                self._fresh_window_stream(w, h)
                return
            try:
                codec = self._start_stream(w, h, [self.enc_name], [self.capture], cursor_mode)
            except (GLib.Error, RuntimeError) as e:
                log("! mode switch failed:", e)
                codec = None
            if codec is None:
                event("error", message="Could not switch display mode")
                self.close()

    def _fresh_window_stream(self, w, h):
        """(Re)start showing self.window_id fitted into w x h, on a new GNOME stream. If the
        window is gone, tell the device and extend the desktop instead. Call with pipe_lock."""
        try:
            codec = self._start_stream(w, h, [self.enc_name], [self.capture], 2)
        except (GLib.Error, RuntimeError) as e:
            log("! could not show the window:", e)
            codec = None
        if codec is not None:
            return
        log("  the window is gone; extending the desktop again")
        self._send_unacked(json.dumps({"closed": True}).encode(), FLAG_WINDOWS)
        self.window_id, self.mirror, self.pen_area = None, False, None
        try:
            codec = self._start_stream(w, h, [self.enc_name], [self.capture], 2)
        except (GLib.Error, RuntimeError) as e:
            log("! mode switch failed:", e)
            codec = None
        if codec is None:
            event("error", message="Could not switch display mode")
            self.close()

    def _start_stream(self, w, h, encoders, captures, cursor_mode):
        """Create the virtual monitor and the first working capture+encoder. -> codec/None"""
        if self.monitor is not None:
            self._stop_monitor()
        wait_for_monitor_teardowns()
        self.src_size = None
        self.gnome_pointer = False
        before = set(virtual_monitor_serials(self.m)) if not self.mirror else None
        self.monitor = VirtualMonitor(self.m, want_input=not self.args.no_input, cursor_mode=cursor_mode,
                                      connector=self.args.mirror_monitor if self.mirror else None,
                                      window_id=self.window_id)
        node = self.monitor.start()
        if self.window_id is not None:
            log(f"  showing one window (pipewire node {node})")
        elif self.mirror:
            log(f"  mirroring {self.args.mirror_monitor or 'the primary monitor'} (pipewire node {node})")
        else:
            log(f"  virtual monitor ready (pipewire node {node}) — see Settings › Displays")
            threading.Thread(target=put_windows_back, args=(self.m, before), daemon=True).start()
        for capture, enc in [(c, e) for c in captures for e in encoders]:
            built = self._build_pipeline(node, enc, w, h, capture)
            if built is None:
                continue
            codec, self.pipeline = built
            self.failed.clear()
            self.first_frame.clear()
            self.pipeline.set_state(Gst.State.PLAYING)
            t0 = time.time()
            while time.time() - t0 < 6 and not (self.first_frame.is_set() or self.failed.is_set()):
                time.sleep(0.05)
            if self.first_frame.is_set():
                log(f"  streaming {codec} via {enc}, {capture} capture @ {self.fps} fps, {self.kbps()} kbps"
                    + (", cursor drawn by the device" if capture == "native" else ""))
                self.node, self.enc_name, self.want_size, self.capture = node, enc, (w, h), capture
                sw, sh = getattr(self.pipeline, "size", (w, h))   # mirroring: scaled to fit
                event("streaming", codec=codec, encoder=enc, capture=capture, fps=self.fps,
                      kbps=self.kbps(), width=sw, height=sh, mode=self.mode_name())
                return codec
            log(f"! {enc} with {capture} capture failed, trying next")
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
            while not self.out_q.empty():
                self.out_q.get_nowait()
        return None

    def run(self):
        try:
            self.sock.settimeout(10)
            hello, rest = self._read_hello()
            self.rotate = bool(hello.get("rotate", False))
            self.audio_ok = hello.get("audio") in ("on", "off")
            rest = self._authenticate(hello, rest)
            self.sock.settimeout(None)
            if self.on_ready is not None:
                self.on_ready(self)          # only now may it replace the current device
            name = str(hello.get("name", "device"))[:64]
            w, h = self._choose_size(int(hello["width"]), int(hello["height"]))
            codecs = hello.get("codecs", ["h264"])
            self.acks = bool(hello.get("acks", False))
            self.heartbeat = bool(hello.get("heartbeat", False))
            self.fps = max(10, min(int(hello.get("fps", 60)), self.args.fps))
            log(f"+ {name} ({self.addr[0]}) wants {w}x{h} @ {self.fps} fps, decodes {codecs}")
            self.name = name
            self.link = "usb" if hello.get("link") == "usb" else "network"
            event("connecting", name=name, address=self.addr[0], width=w, height=h, fps=self.fps,
                  device_id=self.device_id, link=self.link)

            encoders = available_encoders(codecs)
            if self.args.encoder != "auto":
                encoders = [e for e in encoders if e == self.args.encoder]
            if not encoders:
                raise RuntimeError("no usable encoder (install gstreamer1.0-plugins-bad/-ugly)")

            self.cursor_ok = bool(hello.get("cursor", False))
            native = (self.cursor_ok and self.args.capture in ("auto", "native")
                      and os.access(HELPER, os.X_OK))
            if self.args.capture == "native" and not native:
                log("! native capture unavailable (helper not built, or app too old)")

            if hello.get("mode") == "mirror" or self.args.mirror:
                if native:
                    self.mirror = True
                else:
                    log("! mirroring needs the native capture helper; adding a display instead")

            codec = None
            if native:
                # GNOME sends the cursor as metadata; the helper forwards every move and the
                # app draws the cursor itself, so it stays smooth over still windows.
                codec = self._start_stream(w, h, encoders, ["native"], cursor_mode=2)
                if codec is None:
                    log("! native capture failed, falling back (cursor drawn into the video)")
            if codec is None:
                self.mirror = False      # the fallback can't scale a mirrored monitor
                captures = ["shm"] if self.args.capture in ("auto", "native") else [self.args.capture]
                codec = self._start_stream(w, h, encoders, captures, cursor_mode=1)
            if codec is None:
                raise RuntimeError("all encoders failed")

            w, h = getattr(self.pipeline, "size", (w, h))   # mirroring: the scaled picture
            self.size, self.codec = (w, h), codec
            if hello.get("pen") and not self.args.no_input:
                try:
                    self.pen = PenDevice()
                    log("  pen: pressure and tilt enabled")
                except OSError as e:
                    log(f"! pen works as a finger: no access to {UINPUT} ({e.strerror}). "
                        "Install the ExtendX udev rule to enable pressure.")
            header = json.dumps({"v": 1, "codec": codec, "width": w, "height": h,
                                 "mode": self.mode_name(), "modes": self.modes(),
                                 "pen": self.pen is not None, "rotate": True, "audio": True,
                                 "keys": bool(self.monitor and self.monitor.has_input)}) + "\n"
            # header must go out before any frame or cursor packet
            with self.send_lock:
                self.sock.sendall(header.encode())
                self.header_sent = True
            if self.last_sprite:
                self._send_unacked(self.last_sprite, FLAG_SPRITE)
            if self.last_cursor:
                self._send_cursor(*self.last_cursor)
            threading.Thread(target=self._sender, daemon=True).start()
            if hello.get("audio") == "on":
                threading.Thread(target=self.set_audio, args=(True,), daemon=True).start()
            self.last_rx = time.monotonic()   # pairing may have taken a while
            threading.Thread(target=self._watchdog, daemon=True).start()
            if self.args.stats or EVENTS:
                threading.Thread(target=self._stats_loop, daemon=True).start()
            self._input_loop(rest)
        except Exception as e:  # noqa: BLE001
            log("! session error:", e)
            event("error", message=str(e))
            try:
                self.sock.sendall((json.dumps({"v": 1, "error": str(e)}) + "\n").encode())
            except OSError:
                pass
        finally:
            self.close()

    def close(self):
        if not self.alive:
            return
        self.alive = False
        with self.cv:
            self.cv.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        with self.pipe_lock:
            p, self.pipeline = self.pipeline, None
        self._release_keys()          # before the monitor (and its input session) goes
        mon, self.monitor = self.monitor, None
        pen, self.pen = self.pen, None
        if pen is not None:
            pen.close()

        def teardown():
            try:
                self.set_audio(False)     # the computer's own speakers again
                if p is not None:
                    p.set_state(Gst.State.NULL)
                if mon is not None:
                    mon.stop()
                if mon is not None or p is not None:
                    log(f"- {self.addr[0]} disconnected" + ("" if self.mirror else ", monitor removed"))
                    event("disconnected", address=self.addr[0], device_id=self.device_id)
            finally:
                with _monitor_gate:
                    _monitor_state["pending"] -= 1
                    if mon is not None and mon.connector is None:
                        _monitor_state["removed_at"] = time.monotonic()
                    _monitor_gate.notify_all()
            return False

        with _monitor_gate:
            _monitor_state["pending"] += 1
        GLib.idle_add(teardown)


# --------------------------------------------------------------------------- USB cable (AOA)
AOA_VID = "18d1"
AOA_PIDS = {"2d00", "2d01", "2d04", "2d05"}      # accessory (+adb, +audio)
# Interfaces that mark an Android device: ADB, MTP/PTP, RNDIS/NCM tethering
ANDROID_IFACES = {("ff", "42", "01"), ("06", "01", "01"), ("e0", "01", "03"), ("ef", "04", "01"),
                  ("02", "0d", "00")}


def load_usb_lists():
    try:
        with open(USB_FILE) as f:
            d = json.load(f)
        return set(d.get("allow", [])), set(d.get("ignore", []))
    except (OSError, ValueError):
        return set(), set()


def save_usb_lists(allow, ignore):
    _write_private(USB_FILE, json.dumps({"allow": sorted(allow), "ignore": sorted(ignore)}, indent=2))


def _sysattr(d, name):
    try:
        with open(os.path.join(d, name)) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_devices():
    """USB devices from sysfs: [{path, node, vid, pid, serial, name, android, accessory}]"""
    base = "/sys/bus/usb/devices"
    out = []
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for n in names:
        if ":" in n or n.startswith("usb"):
            continue
        d = os.path.join(base, n)
        vid, pid = _sysattr(d, "idVendor"), _sysattr(d, "idProduct")
        bus, dev = _sysattr(d, "busnum"), _sysattr(d, "devnum")
        if not (vid and bus and dev):
            continue
        ifaces = set()
        mtp = False
        for i in os.listdir(d):
            if i.startswith(n + ":"):
                di = os.path.join(d, i)
                ifaces.add((_sysattr(di, "bInterfaceClass"), _sysattr(di, "bInterfaceSubClass"),
                            _sysattr(di, "bInterfaceProtocol")))
                mtp = mtp or "MTP" in _sysattr(di, "interface")
        name = " ".join(x for x in (_sysattr(d, "manufacturer"), _sysattr(d, "product")) if x) or f"{vid}:{pid}"
        out.append({
            "path": n, "node": f"/dev/bus/usb/{int(bus):03d}/{int(dev):03d}", "vid": vid, "pid": pid,
            "serial": _sysattr(d, "serial"), "name": name,
            "accessory": vid == AOA_VID and pid in AOA_PIDS,
            "android": bool(ifaces & ANDROID_IFACES) or mtp,
        })
    return out


class UsbWatcher:
    """Switches approved Android devices into accessory mode and bridges them to the host."""

    def __init__(self, port, stop, allow_any=False):
        self.port, self.stop, self.allow_any = port, stop, allow_any
        self.bridges = {}       # sysfs path -> Popen
        self.tried = {}         # serial -> last switch attempt
        self.offered = set()    # serials we asked the user about (this plug-in)
        self.lock = threading.Lock()

    def allow(self, serial):
        allow, ignore = load_usb_lists()
        allow.add(serial)
        ignore.discard(serial)
        save_usb_lists(allow, ignore)
        self.tried.pop(serial, None)

    def ignore(self, serial):
        allow, ignore = load_usb_lists()
        ignore.add(serial)
        allow.discard(serial)
        save_usb_lists(allow, ignore)

    def run(self):
        if not os.access(USB_HELPER, os.X_OK):
            log("  USB cable mode unavailable (extendx-usb not built)")
            return
        while not self.stop.is_set():
            try:
                self.scan()
            except Exception as e:  # noqa: BLE001
                log("! USB scan:", e)
            self.stop.wait(1.0)
        for p in list(self.bridges.values()):
            p.terminate()

    def scan(self):
        devs = usb_devices()
        present = {d["serial"] for d in devs if d["serial"]}
        self.offered &= present                    # unplugged: may ask again next time
        for path, p in list(self.bridges.items()):
            if p.poll() is not None:
                del self.bridges[path]
        allow, ignore = load_usb_lists()
        for d in devs:
            if d["accessory"]:
                if d["path"] not in self.bridges:
                    self.start_bridge(d)
                continue
            serial = d["serial"]
            if not d["android"] or not serial or serial in ignore:
                continue
            if serial in allow or self.allow_any:
                if time.time() - self.tried.get(serial, 0) > 15:   # don't hammer a device that refuses
                    self.tried[serial] = time.time()
                    self.switch(d)
            elif serial not in self.offered:
                self.offered.add(serial)
                log(f"  USB: {d['name']} plugged in. Approve it in the ExtendX app to use it over the cable")
                event("usb_device", serial=serial, name=d["name"])

    def switch(self, d):
        r = subprocess.run([USB_HELPER, "switch", d["node"]], capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            log(f"  USB: {d['name']} switched to accessory mode")
        else:
            log(f"! USB: could not switch {d['name']}: {(r.stderr or r.stdout).strip()}")

    def start_bridge(self, d):
        log(f"  USB: bridging {d['name']} ({d['node']})")
        err = subprocess.PIPE
        p = subprocess.Popen([USB_HELPER, "bridge", d["node"], str(self.port)],
                             stdout=subprocess.DEVNULL, stderr=err, text=True)
        self.bridges[d["path"]] = p

        def relay():
            for line in p.stderr:
                log("  [usb]", line.rstrip())
        threading.Thread(target=relay, daemon=True).start()


# --------------------------------------------------------------------------- discovery
def broadcast_addresses():
    """Broadcast address of every IPv4 interface (Wi-Fi, Ethernet, USB tethering)."""
    out = set()
    try:
        data = json.loads(subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True,
                                         text=True, timeout=2).stdout or "[]")
        for iface in data:
            if iface.get("ifname") == "lo" or "UP" not in iface.get("flags", []):
                continue
            for a in iface.get("addr_info", []):
                if a.get("broadcast"):
                    out.add(a["broadcast"])
    except Exception:  # noqa: BLE001
        pass
    out.add("255.255.255.255")
    return out


def discovery_loop(port, stop):
    """Answer probes and announce ourselves; the phone listens on DISCOVERY_PORT."""
    name = computer_name()
    beacon = f"{MAGIC} {port} {name}".encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("", DISCOVERY_PORT))
    s.settimeout(1.0)
    last = 0.0
    while not stop.is_set():
        now = time.time()
        if now - last > 1.5:
            last = now
            for b in broadcast_addresses():
                try:
                    s.sendto(beacon, (b, DISCOVERY_PORT))
                except OSError:
                    pass
        try:
            data, addr = s.recvfrom(512)
        except socket.timeout:
            continue
        except OSError:
            continue
        if data.startswith(f"{MAGIC}?".encode()):
            try:
                s.sendto(beacon, addr)
            except OSError:
                pass


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="ExtendX host: Android device as extended monitor")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--name", default="", help="computer name shown on devices (default: hostname)")
    ap.add_argument("--fps", type=int, default=144,
                    help="highest frame rate a device may ask for (default 144)")
    ap.add_argument("--bitrate", type=int, default=20000, help="kbit/s (default 20000)")
    ap.add_argument("--max-width", type=int, default=2560,
                    help="cap the monitor's long side (default 2560)")
    ap.add_argument("--encoder", default="auto", help="auto or one of: " + ", ".join(ENCODER_ORDER))
    ap.add_argument("--no-input", action="store_true", help="don't accept touch input")
    ap.add_argument("--mirror", action="store_true",
                    help="mirror a monitor for every device instead of adding a display "
                         "(devices can also choose this themselves)")
    ap.add_argument("--mirror-monitor", default="", metavar="CONNECTOR",
                    help="monitor to mirror, e.g. eDP-1 (default: the primary monitor)")
    ap.add_argument("--stats", action="store_true", help="print fps / bitrate / latency every 5 s")
    ap.add_argument("--capture", default="auto", choices=["auto", "native", "dmabuf", "shm"],
                    help="auto/native = capture helper with the cursor drawn by the device "
                         "(falls back to shm); shm = GStreamer memory copy; dmabuf = GPU "
                         "buffers (may tear on NVIDIA)")
    ap.add_argument("--list-encoders", action="store_true")
    ap.add_argument("--no-usb", action="store_true", help="don't use Android devices over the USB cable")
    ap.add_argument("--usb-any", action="store_true",
                    help="use every Android device plugged in by USB, without asking")
    ap.add_argument("--no-pairing", action="store_true",
                    help="let any device connect without pairing (trusted networks only)")
    ap.add_argument("--events", action="store_true",
                    help="machine-readable status on stdout and commands on stdin (desktop app)")
    args = ap.parse_args()
    _NAME["value"] = args.name.strip()[:64]
    global EVENTS
    EVENTS = args.events

    Gst.init(None)
    if args.list_encoders:
        for n in ENCODER_ORDER:
            print(("  ok   " if Gst.ElementFactory.find(n) else "  --   ") + n)
        return
    if Gst.ElementFactory.find("pipewiresrc") is None:
        sys.exit("pipewiresrc missing: sudo apt install gstreamer1.0-pipewire")

    mutter = Mutter()
    loop = GLib.MainLoop()
    stop = threading.Event()
    threading.Thread(target=discovery_loop, args=(args.port, stop), daemon=True).start()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("0.0.0.0", args.port))
    except OSError as e:
        event("error", message=f"Port {args.port} is already in use. Is ExtendX already running?",
              fatal=True)
        sys.exit(f"port {args.port}: {e.strerror}. Is ExtendX already running? (extendx stop)")
    srv.listen(2)

    current = {"s": None}
    take_lock = threading.Lock()

    def accept_loop():
        while not stop.is_set():
            try:
                sock, addr = srv.accept()
            except OSError:
                break
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
            sess = ClientSession(sock, addr, mutter, args)
            sess.on_ready = take_over
            threading.Thread(target=sess.run, daemon=True).start()

    def take_over(sess):
        """A device passed pairing: it becomes the current one, replacing any other."""
        with take_lock:
            old = current["s"]
            if old is not None and old is not sess and old.alive:
                log(f"  {sess.addr[0]} replaces the current device")
                old.close()
                time.sleep(0.5)
            current["s"] = sess

    threading.Thread(target=accept_loop, daemon=True).start()

    def on_pointer(_conn, _sender, _path, _iface, _signal, params):
        sess = current["s"]
        if sess is not None and sess.alive:
            sess.pointer_from_gnome(*params.unpack())

    mutter.bus.signal_subscribe("org.gnome.Shell", WINDOWS_IFACE, "Pointer", WINDOWS_PATH, None,
                                Gio.DBusSignalFlags.NONE, on_pointer)
    usb = UsbWatcher(args.port, stop, allow_any=args.usb_any) if not args.no_usb else None
    if usb is not None:
        threading.Thread(target=usb.run, daemon=True).start()
    encs = [n for n in ENCODER_ORDER if Gst.ElementFactory.find(n)]
    log(f"ExtendX host on {computer_name()}:{args.port}  encoders: {', '.join(encs) or 'NONE'}")
    log("Open the ExtendX app on your phone/tablet (same Wi-Fi, or USB tethering on).")
    event("ready", port=args.port, host=computer_name(), encoders=encs)

    def command_loop():
        """--events: one command per line on stdin. EOF (the app went away) stops the host."""
        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "disconnect" and current["s"] is not None:
                current["s"].close()
            elif cmd == "deny" and _pairing_session is not None:
                _pairing_session.close()
            elif cmd.startswith("usb_allow ") and usb is not None:
                usb.allow(cmd.split(" ", 1)[1])
            elif cmd.startswith("usb_ignore ") and usb is not None:
                usb.ignore(cmd.split(" ", 1)[1])
        GLib.idle_add(quit_)


    def quit_(*_):
        stop.set()
        if current["s"]:
            current["s"].close()
        GLib.timeout_add(300, loop.quit)
        return GLib.SOURCE_REMOVE

    import signal
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: GLib.idle_add(quit_))
    if EVENTS:
        threading.Thread(target=command_loop, daemon=True).start()
    loop.run()
    srv.close()


if __name__ == "__main__":
    main()
