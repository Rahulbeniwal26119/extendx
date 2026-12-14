"""Network discovery, encrypted pairing and frame transport shared by ExtendX hosts."""
import base64
import collections
import hashlib
import hmac
import json
import os
import queue
import secrets
import socket
import struct
import sys
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = "EXTENDX1"
DEFAULT_PORT = 7860
DISCOVERY_PORT = 7861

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
# The device's files (see extendx_files.py). MSG_FILE is the one message with a body: its
# header is FILE_HDR (type, 0, 0, u32 request id, u32 body length), the same size as the
# others, and the body follows. Requests go the other way as frames with FLAG_FILE.
MSG_FILE = 20
MSG_FILES = 21     # x: 1 = the device shares its files now, 0 = it stopped
FILE_HDR = ">BBBII"
FLAG_FILE = 128    # payload: a file request (only to devices that said "files" in their hello)
# Frames sent but not yet acknowledged by the phone. Bounding this keeps latency low:
# a slow link drops frames instead of piling them up in socket buffers (bufferbloat).
MAX_INFLIGHT = 3


if sys.platform == "win32":
    CONFIG_DIR = os.path.join(os.environ["LOCALAPPDATA"], "ExtendX")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "extendx")
TRUSTED_FILE = os.path.join(CONFIG_DIR, "trusted.json")   # paired devices (shared with the app)
HOST_ID_FILE = os.path.join(CONFIG_DIR, "host_id")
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


HOST_NAME = ""


def computer_name():
    """Name shown on devices: --name / EXTENDX_NAME, else the hostname."""
    return HOST_NAME or os.environ.get("EXTENDX_NAME") or socket.gethostname()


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


class StreamSession:
    """The platform host supplies capture, input handling and teardown."""

    def __init__(self, sock, addr, args):
        self.sock, self.addr, self.args = sock, addr, args
        self.device_id = None
        self.alive = True
        self.out_q = queue.Queue(maxsize=2)
        self.enqueue_timeout = 0.0  # GNOME capture callbacks must never wait for the network.
        self.need_key = True
        self.acks = False
        self.inflight = 0
        self.cv = threading.Condition()
        self.stats = {"sent": 0, "dropped": 0, "bytes": 0, "lat": 0.0, "n": 0}
        self.size = (0, 0)          # current stream size (what touches map to, unless mirroring)
        self.codec = None
        self.fps = 60               # what the device asked for, capped by --fps
        self.send_lock = threading.Lock()
        self.header_sent = False
        self.awaiting_first = False   # set after a (re)build until its first frame arrives
        self.last_sample = time.monotonic()
        self.last_rx = time.monotonic()
        self.heartbeat = False
        self.sent_at = collections.deque(maxlen=64)  # send times of unacked frames (acks come in order)
        self.rtt = collections.deque(maxlen=1024)  # frame -> ack round trips (ms)
        self.first_frame = threading.Event()

    # client -> host: one JSON line
    def _read_hello(self):
        return self._read_line(b"", 10)

    def _send_line(self, obj):
        self.sock.sendall((json.dumps(obj) + "\n").encode())

    def _read_line(self, buf, timeout):
        """Next JSON line from the device, reusing bytes already read. -> (obj, rest)"""
        deadline = time.monotonic() + timeout
        while b"\n" not in buf:
            left = deadline - time.monotonic()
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
        message = json.loads(line)
        if not isinstance(message, dict):
            raise ValueError("expected a JSON object")
        return message, rest

    def _authenticate(self, hello, buf):
        """Key exchange, then: paired devices prove they hold their key; new ones enter the
        PIN shown here. Afterwards the connection is encrypted (self.sock is replaced)."""
        dev = str(hello.get("device_id") or "")[:64]
        name = "".join(c for c in str(hello.get("name", "device"))[:64] if c.isprintable())
        commit = str(hello.get("commit") or "")
        if hello.get("enc") != ENC_VERSION or not hello.get("auth") or not dev or len(commit) != 64:
            raise RuntimeError("This ExtendX app is too old. Update it to connect.")
        open_mode = bool(getattr(self.args, "no_pairing", False))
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
            if not isinstance(peer, ec.EllipticCurvePublicKey) or not isinstance(peer.curve, ec.SECP256R1):
                raise ValueError("expected P-256")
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
            self._approve_pairing(name)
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

    def _approve_pairing(self, name):
        """Hosts may require local approval before showing the pairing PIN."""

    def _deliver(self, key, pts_us, data, size):
        """Drop dependent frames until the next keyframe if the connection falls behind."""
        self.last_sample = time.monotonic()
        self.awaiting_first = False
        if self.need_key and not key:
            return
        try:
            self.out_q.put((key, pts_us, data, size), timeout=self.enqueue_timeout)
            self.need_key = False
            self.first_frame.set()
        except queue.Full:
            self.stats["dropped"] += 1
            self.need_key = True
            self._request_keyframe()

    def _send_unacked(self, payload, flags):
        if not self.header_sent or not self.alive:
            return
        try:
            with self.send_lock:
                self.sock.sendall(struct.pack(FRAME_HDR, len(payload), flags, 0) + payload)
        except OSError:
            pass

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
            if self.acks:
                self.sent_at.append(time.perf_counter())
            self.sock.sendall(struct.pack(FRAME_HDR, len(data), flags, pts) + data)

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

    def _file_reply(self, rid, body):
        """A file answer from the device (hosts that serve its files override this)."""

    def _messages(self, rest):
        """Reassemble input across encrypted records and consume transport messages."""
        buf = bytearray(rest)
        pos = 0
        while self.alive:
            while self.alive and len(buf) - pos >= INPUT_LEN:
                if buf[pos] == MSG_FILE:
                    _, _, _, rid, length = struct.unpack_from(FILE_HDR, buf, pos)
                    if length > 64 << 20:
                        raise ConnectionError("corrupt message from the device")
                    if len(buf) - pos < INPUT_LEN + length:
                        break
                    body = bytes(buf[pos + INPUT_LEN:pos + INPUT_LEN + length])
                    pos += INPUT_LEN + length
                    self._file_reply(rid, body)
                    continue
                message = struct.unpack_from(INPUT_FMT, buf, pos)
                pos += INPUT_LEN
                if message[0] == MSG_BYE:
                    return
                if message[0] == MSG_ACK:
                    if self.sent_at:
                        self.rtt.append((time.perf_counter() - self.sent_at.popleft()) * 1000)
                    with self.cv:
                        self.inflight = max(0, self.inflight - 1)
                        self.cv.notify()
                else:
                    yield message
            del buf[:pos]
            pos = 0
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                break
            self.last_rx = time.monotonic()
            buf += chunk

    def _close_transport(self):
        with self.cv:
            if not self.alive:
                return False
            self.alive = False
            self.cv.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        return True


def discovery_loop(port, stop, addresses=None, bind_ip=""):
    """Answer probes and announce ourselves; the phone listens on DISCOVERY_PORT."""
    name = computer_name()
    beacon = f"{MAGIC} {port} {name}".encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        s.bind((bind_ip, DISCOVERY_PORT))
    except OSError as exc:
        s.close()
        log(f"Discovery unavailable ({exc}). Connect by IP address instead.")
        return
    s.settimeout(1.0)
    last = 0.0
    while not stop.is_set():
        now = time.time()
        if now - last > 1.5:
            last = now
            targets = addresses() if addresses else ("255.255.255.255",)
            for b in targets:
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
    s.close()
