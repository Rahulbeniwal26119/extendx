#!/usr/bin/env python3
"""ExtendX host for macOS: an Android tablet or phone as another display for a Mac.

The Linux host's counterpart, with the same protocol, events and commands. The native
helper (macos/extendx-mac, built by macos/build.sh) adds the virtual display, captures it
with ScreenCaptureKit and encodes it with VideoToolbox; this file talks to the device,
turns its touches into mouse and scroll events, and bridges USB cables.

Needs Screen Recording. Optional touch control also needs Accessibility.
"""
import argparse
import ctypes
import json
import math
import os
import platform
import plistlib
import queue
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

import extendx_protocol as protocol
from extendx_protocol import (CONFIG_DIR, DEFAULT_PORT, FLAG_AUDIO, FLAG_CURSOR, FLAG_SPRITE, MSG_AUDIO,
                              MSG_FPS, MSG_KEY, MSG_KEYFRAME, MSG_MODE, MSG_PEN, MSG_PEN_AXES, MSG_RESIZE, MSG_TOUCH,
                              PEN_DOWN, PEN_FLAG_BUTTON1, PEN_HOVER, PEN_LEAVE, PEN_MOVE, PEN_UP,
                              TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP, StreamSession, _write_private,
                              computer_name, discovery_loop, event, log)

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "macos", "extendx-mac")
USB_HELPER = os.path.join(HERE, "macos", "extendx-usb")
USB_FILE = os.path.join(CONFIG_DIR, "usb.json")   # {"allow": [serials], "ignore": [serials]}

# extendx-mac capture's messages (the Linux helper's format): u8 type, u32 length, payload
H_VIDEO, H_CURSOR, H_SPRITE, H_FORMAT, H_STATS, H_SOURCE = 1, 2, 3, 4, 5, 6
EXIT_NO_SCREEN_RECORDING = 5
SCREEN_RECORDING_OFF = ("Screen Recording is off for ExtendX. Allow it in System Settings › Privacy & "
                        "Security › Screen & System Audio Recording, then connect again.")
TOUCH_OFF = ("Touches are ignored until ExtendX may control this Mac: allow it in System Settings › "
             "Privacy & Security › Accessibility, then quit and reopen ExtendX.")
DISPLAY_TIMEOUT = 10.0     # seconds for macOS to add or resize the virtual display
FIRST_FRAME_TIMEOUT = 12.0  # the first encoder of a process alone can take 2.5 s
KEYFRAME_GAP = 0.1         # each "key" encodes an extra frame: don't pile them up
RESTARTS_ALLOWED = 3       # capture restarts within RESTART_WINDOW before giving up
RESTART_WINDOW = 30.0
AUDIO_CHUNK = 3840         # 20 ms of 48 kHz stereo s16le
AUDIO_FRAME = 4
AUDIO_OK = tuple(int(p) for p in (platform.mac_ver()[0] or "0").split(".")[:2]) >= (14, 2)


# --------------------------------------------------------------------------- CoreGraphics
class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
for _name, _res, _args in (
        ("CGMainDisplayID", ctypes.c_uint32, []),
        ("CGDisplayBounds", CGRect, [ctypes.c_uint32]),
        ("CGEventCreateMouseEvent", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]),
        ("CGEventCreateKeyboardEvent", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]),
        ("CGEventCreateScrollWheelEvent2", ctypes.c_void_p,
         [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]),
        ("CGEventSetFlags", None, [ctypes.c_void_p, ctypes.c_uint64]),
        ("CGEventSetIntegerValueField", None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]),
        ("CGEventSetDoubleValueField", None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_double]),
        ("CGEventPost", None, [ctypes.c_uint32, ctypes.c_void_p]),
        ("CGPreflightScreenCaptureAccess", ctypes.c_bool, []),
        ("CGRequestScreenCaptureAccess", ctypes.c_bool, []),
        ("CGPreflightPostEventAccess", ctypes.c_bool, []),
        ("CGRequestPostEventAccess", ctypes.c_bool, [])):
    getattr(cg, _name).restype, getattr(cg, _name).argtypes = _res, _args
cf.CFRelease.argtypes = [ctypes.c_void_p]

HID_TAP = 0
LEFT, RIGHT = 0, 1                       # CGMouseButton
MOVE, LDOWN, LUP, DRAG, RDOWN, RUP, RDRAG = range(7)
MOUSE = {MOVE: (5, LEFT), LDOWN: (1, LEFT), LUP: (2, LEFT), DRAG: (6, LEFT),
         RDOWN: (3, RIGHT), RUP: (4, RIGHT), RDRAG: (7, RIGHT)}   # -> (CGEventType, button)
FIELD_CLICKS, FIELD_PRESSURE, FIELD_SUBTYPE, FIELD_TABLET_PRESSURE, FIELD_SCROLL_PHASE = 1, 2, 7, 19, 99
FIELD_MOMENTUM_PHASE = 123
SUBTYPE_TABLET = 1
SCROLL_PIXELS = 0
PHASE_BEGAN, PHASE_CHANGED, PHASE_ENDED = 1, 2, 4
MOMENTUM_BEGIN, MOMENTUM_CONTINUE, MOMENTUM_END = 1, 2, 3
SHIFT, CONTROL, OPTION, COMMAND = 0x20000, 0x40000, 0x80000, 0x100000
# The device's shortcut bar (X keysyms) -> Mac key code and modifier. Its Ctrl is Command,
# so Undo (Ctrl+Z) and Redo (Ctrl+Shift+Z) do what they say on a Mac; Super is Control.
KEYS = {0xffe3: (0x37, COMMAND), 0xffe1: (0x38, SHIFT), 0xffe9: (0x3A, OPTION), 0xffeb: (0x3B, CONTROL),
        0xff1b: (0x35, 0), 0x7a: (0x06, 0)}


def display_bounds(display):
    """-> (x, y, w, h) of a display on the desktop, in points."""
    r = cg.CGDisplayBounds(display)
    return r.origin.x, r.origin.y, r.size.width, r.size.height


# --------------------------------------------------------------------------- touch, pen, keys
IDLE, PRESS, DRAGGING, SCROLLING, SPENT = range(5)
SLOP = 10.0                 # points a finger may wander and still tap
DRAG_HOLD = 0.3             # seconds still before moving: drag; moving sooner scrolls
LONG_PRESS = 0.6            # seconds still, then lifted: right click
MULTI_TAP = 0.4             # taps closer than this count as double, triple... clicks
TWO_FINGER_TAP = 0.35
FLING_MIN, FLING_MAX = 300.0, 8000.0    # points/s: a flick this fast coasts on (at most this fast)
FLING_STOP = 30.0
FLING_FRICTION = 0.135      # speed left after a second of coasting (iOS's usual deceleration)
FLING_RATE = 120            # coasting steps per second
FLING_STALE = 0.08          # seconds still before lifting: no coasting
MIN_STEP = 1 / 240          # touches can arrive in bursts; don't read that as speed


class Input:
    """The device's touches, pen and shortcut keys as the Mac's mouse, scrolling and keyboard.
    One finger: tap = click (quick taps: double, triple click), swipe = scroll (a flick coasts
    on), touch, hold briefly and move = drag with the button held, hold long and lift = right
    click. Two fingers: drag = scroll, tap = right click. The pen is the mouse itself:
    hovering moves the pointer, touching presses the button."""

    def __init__(self, area):
        self.area = area            # -> (x, y, w, h): the device's screen on the desktop, in points
        self.lock = threading.Lock()
        self.flags = 0              # modifiers held from the device
        self.keys = set()
        self.fingers = {}           # slot -> where it is
        self.state = IDLE
        self.first = None           # the slot that started the gesture
        self.origin = (0.0, 0.0)
        self.began = 0.0
        self.taps = (0.0, (0.0, 0.0), 0)    # the last tap: when, where, its click count
        self.centre = (0.0, 0.0)
        self.scrolled = False
        self.moved_at = 0.0
        self.velocity = (0.0, 0.0)  # of the scrolling fingers, points/s
        self.rest = [0.0, 0.0]      # scrolling below a whole point, carried over
        self.coast = None           # [vx, vy] while a flick coasts
        self.coasts = 0             # bumped to stop the one coasting
        self.pen_button = None

    def _point(self, nx, ny):
        x, y, w, h = self.area()
        return x + min(max(nx, 0.0), 1.0) * (w - 1), y + min(max(ny, 0.0), 1.0) * (h - 1)

    def touch(self, action, slot, nx, ny):
        if not (math.isfinite(nx) and math.isfinite(ny)):
            return
        with self.lock:
            p = self._point(nx, ny)
            if action == TOUCH_DOWN:
                self._down(slot, p)
            elif slot in self.fingers and action == TOUCH_MOVE:
                self._move(slot, p)
            elif slot in self.fingers and action == TOUCH_UP:
                self._up(slot, p)

    def _down(self, slot, p):
        self.fingers[slot] = p
        if len(self.fingers) == 1:
            self._stop_coasting()
            self.state, self.first, self.origin, self.began = PRESS, slot, p, time.monotonic()
            self._mouse(MOVE, p)
        elif self.state == PRESS:
            self._start_scroll(self._centre())
        elif self.state == SCROLLING:
            self.centre = self._centre()    # another finger: the middle moves, the content doesn't

    def _start_scroll(self, centre):
        self.state, self.scrolled, self.centre, self.rest = SCROLLING, False, centre, [0.0, 0.0]

    def _move(self, slot, p):
        self.fingers[slot] = p
        now = time.monotonic()
        if self.state == PRESS and math.dist(p, self.origin) > SLOP:
            if now - self.began >= DRAG_HOLD:
                self.state = DRAGGING
                self._mouse(LDOWN, self.origin)
                self._mouse(DRAG, p)
                return
            self._start_scroll(self.origin)
        if self.state == DRAGGING and slot == self.first:
            self._mouse(DRAG, p)
        elif self.state == SCROLLING:
            c = self._centre()
            if not self.scrolled:
                if math.dist(c, self.centre) <= SLOP:
                    return
                self.scrolled, self.centre, self.moved_at, self.velocity = True, c, now, (0.0, 0.0)
                self._scroll(0.0, 0.0, PHASE_BEGAN)
                return
            # The content follows the fingers, as on the device itself.
            dx, dy = c[0] - self.centre[0], c[1] - self.centre[1]
            self._scroll(dx, dy, PHASE_CHANGED)
            step = max(now - self.moved_at, MIN_STEP)
            self.velocity = (0.6 * self.velocity[0] + 0.4 * dx / step, 0.6 * self.velocity[1] + 0.4 * dy / step)
            self.centre, self.moved_at = c, now

    def _up(self, slot, p):
        del self.fingers[slot]
        now = time.monotonic()
        if self.state == PRESS:
            if now - self.began >= LONG_PRESS:
                self._right_click(self.origin)
            else:
                self._click(self.origin)
            self.state = SPENT
        elif self.state == DRAGGING and slot == self.first:
            self._mouse(LUP, p)
            self.state = SPENT
        elif self.state == SCROLLING:
            if self.scrolled:
                self._scroll(0.0, 0.0, PHASE_ENDED)
                if now - self.moved_at < FLING_STALE and math.hypot(*self.velocity) > FLING_MIN:
                    self._fling(self.velocity)
            elif now - self.began < TWO_FINGER_TAP:
                self._right_click(self.origin)
            self.state = SPENT
        if not self.fingers:
            self.state = IDLE

    def _centre(self):
        xs, ys = zip(*self.fingers.values())
        return sum(xs) / len(xs), sum(ys) / len(ys)

    def _fling(self, velocity):
        keep = min(1.0, FLING_MAX / math.hypot(*velocity))
        self.coast = [velocity[0] * keep, velocity[1] * keep]
        self.coasts += 1
        threading.Thread(target=self._coasting, args=(self.coasts,), daemon=True).start()

    def _coasting(self, mine):
        """Scrolling slows down on its own after a flick, as macOS's momentum does."""
        last, phase = time.monotonic(), MOMENTUM_BEGIN
        while True:
            time.sleep(1 / FLING_RATE)
            with self.lock:
                if mine != self.coasts:
                    return          # a touch stopped it
                now = time.monotonic()
                slow = FLING_FRICTION ** (now - last)
                vx, vy = self.coast[0] * slow, self.coast[1] * slow
                if math.hypot(vx, vy) < FLING_STOP:
                    self._stop_coasting()
                    return
                self._scroll(vx * (now - last), vy * (now - last), momentum=phase)
                self.coast, last, phase = [vx, vy], now, MOMENTUM_CONTINUE

    def _stop_coasting(self):
        if self.coast is not None:
            self.coast = None
            self.coasts += 1
            self._scroll(0.0, 0.0, momentum=MOMENTUM_END)

    def _click(self, p):
        now = time.monotonic()
        last, where, count = self.taps
        count = count + 1 if now - last < MULTI_TAP and math.dist(p, where) < 2 * SLOP else 1
        self.taps = (now, p, count)
        self._mouse(LDOWN, p, count)
        self._mouse(LUP, p, count)

    def _right_click(self, p):
        self._mouse(RDOWN, p)
        self._mouse(RUP, p)

    def pen(self, action, flags, nx, ny, pressure):
        if not (math.isfinite(nx) and math.isfinite(ny)):
            return
        with self.lock:
            p = self._point(nx, ny)
            if action == PEN_DOWN and self.pen_button is None:
                self.pen_button = RIGHT if flags & PEN_FLAG_BUTTON1 else LEFT
                self._mouse(RDOWN if self.pen_button == RIGHT else LDOWN, p, pressure=pressure)
            elif action in (PEN_HOVER, PEN_MOVE):
                kind = MOVE if self.pen_button is None else RDRAG if self.pen_button == RIGHT else DRAG
                self._mouse(kind, p, pressure=None if kind == MOVE else pressure)
            elif action in (PEN_UP, PEN_LEAVE) and self.pen_button is not None:
                self._mouse(RUP if self.pen_button == RIGHT else LUP, p)
                self.pen_button = None

    def key(self, keysym, pressed):
        code, flag = KEYS.get(keysym, (None, 0))
        if code is None:
            return
        with self.lock:
            if pressed:
                self.keys.add(keysym)
                self.flags |= flag
            elif keysym in self.keys:
                self.keys.discard(keysym)
                self.flags &= ~flag
            else:
                return
            self._keyboard(code, pressed)

    def release(self):
        """Nothing may stay held after the device leaves or the picture changes."""
        with self.lock:
            self._stop_coasting()
            if self.state == DRAGGING and self.first in self.fingers:
                self._mouse(LUP, self.fingers[self.first])
            if self.pen_button is not None:
                x, y, w, h = self.area()
                self._mouse(RUP if self.pen_button == RIGHT else LUP, (x + w / 2, y + h / 2))
            self.fingers, self.state, self.pen_button = {}, IDLE, None
            for keysym in list(self.keys):
                self.flags &= ~KEYS[keysym][1]
                self._keyboard(KEYS[keysym][0], False)
            self.keys.clear()

    # The events themselves (a test replaces these three).
    def _mouse(self, kind, p, clicks=1, pressure=None):
        etype, button = MOUSE[kind]
        e = cg.CGEventCreateMouseEvent(None, etype, CGPoint(*p), button)
        if not e:
            return
        cg.CGEventSetIntegerValueField(e, FIELD_CLICKS, clicks)
        if pressure is not None:
            cg.CGEventSetIntegerValueField(e, FIELD_SUBTYPE, SUBTYPE_TABLET)
            cg.CGEventSetDoubleValueField(e, FIELD_PRESSURE, pressure)
            cg.CGEventSetIntegerValueField(e, FIELD_TABLET_PRESSURE, round(pressure * 65535))
        self._post(e)

    def _scroll(self, dx, dy, phase=0, momentum=0):
        self.rest[0] += dx
        self.rest[1] += dy
        ix, iy = int(self.rest[0]), int(self.rest[1])
        if not (ix or iy) and (phase == PHASE_CHANGED or momentum == MOMENTUM_CONTINUE):
            return
        self.rest[0] -= ix
        self.rest[1] -= iy
        e = cg.CGEventCreateScrollWheelEvent2(None, SCROLL_PIXELS, 2, iy, ix, 0)
        if e:
            cg.CGEventSetIntegerValueField(e, FIELD_SCROLL_PHASE, phase)
            cg.CGEventSetIntegerValueField(e, FIELD_MOMENTUM_PHASE, momentum)
            self._post(e)

    def _keyboard(self, code, pressed):
        e = cg.CGEventCreateKeyboardEvent(None, code, pressed)
        if e:
            self._post(e)

    def _post(self, e):
        cg.CGEventSetFlags(e, self.flags)
        cg.CGEventPost(HID_TAP, e)
        cf.CFRelease(e)


# --------------------------------------------------------------------------- the helper
def helper_lines(pipe):
    """A helper can be stopped while this thread is still reading its last lines."""
    try:
        with pipe:
            yield from pipe
    except ValueError:  # finish() closed the pipe
        return


def spawn(*args):
    p = subprocess.Popen([HELPER, *map(str, args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)   # buffered: read(n) returns n bytes

    def relay():
        for line in helper_lines(p.stderr):
            log("  [mac]", line.decode(errors="replace").strip().removeprefix("extendx-mac: "))
    threading.Thread(target=relay, daemon=True).start()
    return p


def tell(p, line):
    try:
        p.stdin.write(line.encode() + b"\n")
        p.stdin.flush()
        return True
    except (OSError, ValueError):
        return False


def finish(p, timeout=3.0):
    """Signal EOF, kill a stuck helper if necessary, then release its pipes."""
    try:
        p.stdin.close()
    except OSError:
        pass
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    p.stdout.close()
    p.stderr.close()


class MacSession(StreamSession):
    def __init__(self, sock, addr, args):
        super().__init__(sock, addr, args)
        self.on_ready = None
        self.codec = "h264"
        self.lock = threading.RLock()   # display and capture changes, one at a time
        self.stopped = threading.Event()   # wake the watchdog and stats loop on disconnect
        self.capture = None             # extendx-mac capture, for the whole session
        self.display = None             # extendx-mac display, while extending
        self.display_lines = None       # its answers
        self.display_id = None          # what is captured
        self.mirror = False
        self.rotate = False
        self.audio_ok = False
        self.audio = None               # extendx-mac audio, while the sound plays on the device
        self.audio_lock = threading.Lock()
        self.input = None
        self.pressure = 1.0             # the pen's, sent just before each pen event
        self.want_size = (0, 0)
        self.stream_size = (0, 0)       # the picture's size, as the helper last announced it
        self.switched = threading.Event()   # the helper took the last "stream" command
        self.last_sprite = None
        self.last_cursor = None
        self.last_key = 0.0
        self.restarts = []
        self.helper_stats = (0, 0, 0)

    def _choose_size(self, w, h):
        # The Linux host's rule: apps that can rotate ask for portrait when held upright;
        # the long side is capped.
        portrait = self.rotate and h > w
        w, h = max(w, h), min(w, h)
        cap = self.args.max_width
        if w > cap:
            h = round(h * cap / w)
            w = cap
        w, h = w - (w % 2), h - (h % 2)
        return (h, w) if portrait else (w, h)

    def kbps(self):
        """More frames need more bits: scale the base bitrate up to 2x at >=120 fps."""
        return int(self.args.bitrate * min(max(self.fps / 60, 1.0), 2.0))

    def mode_name(self):
        return "mirror" if self.mirror else "extend"

    # --- capture
    def _spawn_capture(self):
        p = spawn("capture", *(["--cursor"] if self.cursor_ok else []))
        self.capture = p
        threading.Thread(target=self._read_capture, args=(p,), daemon=True).start()

    def _read_capture(self, p):
        out = p.stdout
        try:
            while True:
                head = out.read(5)
                if len(head) < 5:
                    break
                typ, n = struct.unpack("<BI", head)
                data = out.read(n) if n else b""
                if len(data) < n:
                    break
                if p is not self.capture:
                    continue
                if typ == H_VIDEO:
                    self._deliver(bool(data[0] & 1), struct.unpack_from("<Q", data, 1)[0], data[9:],
                                  self.stream_size)
                elif typ == H_CURSOR:
                    self._send_cursor(*struct.unpack("<iiB", data))
                elif typ == H_SPRITE:
                    self._send_sprite(*struct.unpack_from("<iiII", data), data[16:])
                elif typ == H_FORMAT:
                    self.stream_size = struct.unpack("<II", data)
                    self.switched.set()
                elif typ == H_STATS:
                    s = struct.unpack("<III", data)
                    self.helper_stats = tuple(a + b for a, b in zip(self.helper_stats, s))
        except (OSError, ValueError):
            pass
        finish(p)
        if p is self.capture and self.alive:
            threading.Thread(target=self._capture_ended, args=(p, p.returncode), daemon=True).start()

    def _capture_ended(self, p, code):
        log(f"! capture helper stopped (exit {code})")
        with self.lock:
            if p is not self.capture or not self.alive or not self.first_frame.is_set():
                return              # (before the first picture, the start reports it)
            self.capture = None
            now = time.monotonic()
            self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW] + [now]
            if code == EXIT_NO_SCREEN_RECORDING or len(self.restarts) > RESTARTS_ALLOWED:
                event("error", message=SCREEN_RECORDING_OFF if code == EXIT_NO_SCREEN_RECORDING
                      else "The screen capture keeps stopping")
            else:
                try:
                    self.need_key = True
                    self._show(*self.want_size)
                    return
                except RuntimeError as e:
                    log("! could not restart capture:", e)
        self.close()

    def _request_keyframe(self):
        now = time.monotonic()
        if now - self.last_key >= KEYFRAME_GAP and self.capture is not None:
            self.last_key = now
            tell(self.capture, "key")

    def _send_cursor(self, x, y, visible):
        self.last_cursor = (x, y, visible)
        self._send_unacked(struct.pack(">iiB", x, y, visible), FLAG_CURSOR)

    def _send_sprite(self, hx, hy, w, h, rgba):
        self.last_sprite = struct.pack(">iiII", hx, hy, w, h) + rgba
        self._send_unacked(self.last_sprite, FLAG_SPRITE)

    # --- the virtual display
    def _display_at(self, w, h):
        """The virtual display, w x h now. -> its display id. Call with self.lock."""
        if self.display is None or self.display.poll() is not None:
            # Created once, big enough for every size this session may ask for.
            self.display = p = spawn("display", "--width", w, "--height", h, "--fps", self.fps,
                                     "--max", max(self.args.max_width, w, h), "--name", self.name)
            self.display_lines = lines = queue.Queue()

            def read():
                for line in helper_lines(p.stdout):
                    lines.put(line)
                lines.put(None)
                finish(p)
            threading.Thread(target=read, daemon=True).start()
        elif not tell(self.display, f"size {w} {h} {self.fps}"):
            raise RuntimeError("the virtual display stopped")
        try:
            line = self.display_lines.get(timeout=DISPLAY_TIMEOUT)
        except queue.Empty:
            line = None
        if not line:
            raise RuntimeError("macOS did not add the display")
        return int(json.loads(line)["id"])

    def _stop_display(self):
        p, self.display = self.display, None
        if p is not None:
            finish(p)

    def _show(self, w, h):
        """Stream w x h: the virtual display at that size, or the mirrored display fitted
        into it. Returns once the helper has switched over. Call with self.lock."""
        if not self.alive:
            return
        if self.capture is None or self.capture.poll() is not None:
            self._spawn_capture()
        if self.mirror:
            target = self.args.mirror_display or cg.CGMainDisplayID()
            box, fit = (max(w, h), min(w, h)), 1    # a wide screen fitted into a portrait box shrinks
        else:
            target, box, fit = self._display_at(w, h), (w, h), 0
        self.switched.clear()
        self.awaiting_first = True
        self.last_sample = time.monotonic()
        if not tell(self.capture, f"stream {target} {box[0]} {box[1]} {self.fps} {self.kbps()} {fit}"):
            raise RuntimeError("the capture helper stopped")
        deadline = time.monotonic() + DISPLAY_TIMEOUT
        while not self.switched.wait(0.05):
            if time.monotonic() > deadline or self.capture.poll() is not None:
                raise RuntimeError(SCREEN_RECORDING_OFF if self.capture.returncode == EXIT_NO_SCREEN_RECORDING
                                   else "could not capture the display")
        self.display_id = target
        if self.mirror:
            self._stop_display()        # only now: the old picture stops with it

    def resize(self, w, h):
        w, h = self._choose_size(int(w), int(h))
        if w < 320 or h < 200:
            return
        log(f"  resize requested: {w}x{h}")
        with self.lock:
            self.want_size = (w, h)
            self._show(w, h)

    def set_fps(self, fps):
        fps = max(10, min(int(fps), self.args.fps))
        if fps == self.fps:
            return
        log(f"  frame rate requested: {fps} fps")
        event("fps", fps=fps)
        with self.lock:
            self.fps = fps
            self._show(*self.want_size)

    def _announce(self):
        w, h = self.stream_size
        log(f"  streaming h264 via VideoToolbox @ {self.fps} fps, {self.kbps()} kbps, {w}x{h}, "
            f"{self.mode_name()}" + (", cursor drawn by the device" if self.cursor_ok else ""))
        event("streaming", codec="h264", encoder="VideoToolbox", capture="ScreenCaptureKit", fps=self.fps,
              kbps=self.kbps(), width=w, height=h, mode=self.mode_name(), link=self.link)

    def set_mode(self, mirror):
        with self.lock:
            if not self.alive or mirror == self.mirror:
                return
            log(f"  switching to {'mirror' if mirror else 'extend'} mode")
            if self.input is not None:
                self.input.release()
            self.mirror = mirror
            try:
                self._show(*self.want_size)
                self._announce()
            except RuntimeError as e:
                log("! mode switch failed:", e)
                event("error", message="Could not switch display mode")
                self.close()

    # --- sound
    def set_audio(self, on):
        """Play the Mac's sound on the device (on) or on the Mac again (off)."""
        with self.audio_lock:
            if on and self.audio is None and self.audio_ok and AUDIO_OK and self.alive:
                self.audio = p = spawn("audio")
                threading.Thread(target=self._read_audio, args=(p,), daemon=True).start()
                log("  sound: playing on the device")
                event("audio", on=True)
            elif not on and self.audio is not None:
                p, self.audio = self.audio, None
                finish(p)
                log("  sound: back on this computer")
                event("audio", on=False)

    def _read_audio(self, p):
        pending = b""
        while True:
            try:
                data = p.stdout.read1(AUDIO_CHUNK)
            except (OSError, ValueError):
                break
            if not data:
                break
            pending += data
            whole = len(pending) - len(pending) % AUDIO_FRAME   # the device plays whole frames
            self._send_unacked(pending[:whole], FLAG_AUDIO)
            pending = pending[whole:]
        finish(p)
        with self.audio_lock:
            if p is self.audio:     # it stopped by itself: no permission, or no output device
                self.audio = None
                log(f"! sound on the device stopped (exit {p.returncode})")
                event("audio", on=False)

    # --- the session
    def _input_loop(self, rest):
        try:
            for typ, action, slot, x, y in self._messages(rest):
                if typ == MSG_TOUCH and self.input is not None:
                    self.input.touch(action, slot, x, y)
                elif typ == MSG_PEN_AXES:
                    self.pressure = min(max(x, 0.0), 1.0) if math.isfinite(x) else 1.0
                elif typ == MSG_PEN and self.input is not None:
                    self.input.pen(action, slot, x, y, self.pressure)
                elif typ == MSG_KEY and self.input is not None:
                    self.input.key(int(x), action == 1)
                elif typ == MSG_MODE and x < 1.5:
                    threading.Thread(target=self.set_mode, args=(x >= 0.5,), daemon=True).start()
                elif typ == MSG_AUDIO:
                    threading.Thread(target=self.set_audio, args=(x >= 0.5,), daemon=True).start()
                elif typ == MSG_KEYFRAME:
                    self._request_keyframe()
                elif typ == MSG_FPS:
                    self.set_fps(x)
                elif typ == MSG_RESIZE:
                    self.resize(x, y)
        except (OSError, EOFError, RuntimeError) as e:
            if self.alive:
                log("! session:", e)
        self.close()

    def _watchdog(self):
        while not self.stopped.wait(1):
            # The app pings every second. Silence means it's gone without saying bye
            # (killed, crashed); over a USB cable nothing else would tell us.
            if self.heartbeat and time.monotonic() - self.last_rx > protocol.HEARTBEAT_TIMEOUT:
                log(f"! {self.addr[0]} stopped responding, removing its display")
                self.close()
                return
            # A new stream always opens with a picture; none means it is stuck.
            if self.awaiting_first and time.monotonic() - self.last_sample > FIRST_FRAME_TIMEOUT / 2:
                log("! no picture from the new stream, starting it again")
                with self.lock:
                    try:
                        self._show(*self.want_size)
                    except RuntimeError as e:
                        log("! capture restart failed:", e)

    def _stats_loop(self):
        period = 2 if protocol.EVENTS else 5
        while not self.stopped.wait(period):
            st, rtt = self.stats, list(self.rtt)
            self.rtt.clear()
            rtt_avg = round(sum(rtt) / len(rtt), 1) if rtt else None
            event("stats", fps=round(st["sent"] / period), mbit=round(st["bytes"] * 8 / period / 1e6, 1),
                  dropped=st["dropped"], rtt=rtt_avg, rtt_max=round(max(rtt), 1) if rtt else None)
            hs, self.helper_stats = self.helper_stats, (0, 0, 0)
            self.stats = {"sent": 0, "dropped": 0, "bytes": 0, "lat": 0.0, "n": 0}
            if self.args.stats:
                link = f"  link {rtt_avg} ms (max {max(rtt):.0f})" if rtt else ""
                log(f"  {st['sent'] / period:.0f} fps  {st['bytes'] * 8 / period / 1e6:.1f} Mbit/s  "
                    f"dropped {st['dropped']}  in-flight {self.inflight}{link}  | captured "
                    f"{hs[0] / period:.0f} fps, encoded {hs[1] / period:.0f} fps, cursor {hs[2] / period:.0f}/s")

    def run(self):
        try:
            hello, rest = self._read_hello()
            self.rotate = bool(hello.get("rotate", False))
            self.audio_ok = hello.get("audio") in ("on", "off")
            rest = self._authenticate(hello, rest)
            self.sock.settimeout(None)
            if hello.get("share"):
                raise RuntimeError("Showing the device's screen on a Mac isn't supported yet.")
            if "h264" not in hello.get("codecs", ["h264"]):
                raise RuntimeError("this device can't play H.264")
            if not cg.CGPreflightScreenCaptureAccess():
                raise RuntimeError(SCREEN_RECORDING_OFF)    # before a display is added for nothing
            if self.on_ready is not None:
                self.on_ready(self)          # only now may it replace the current device
            self.name = str(hello.get("name", "device"))[:64]
            w, h = self._choose_size(int(hello["width"]), int(hello["height"]))
            self.acks = bool(hello.get("acks", False))
            self.heartbeat = bool(hello.get("heartbeat", False))
            self.fps = max(10, min(int(hello.get("fps", 60)), self.args.fps))
            self.cursor_ok = bool(hello.get("cursor", False))
            self.mirror = hello.get("mode") == "mirror" or self.args.mirror
            self.link = "usb" if hello.get("link") == "usb" else "network"
            log(f"+ {self.name} ({self.addr[0]}) wants {w}x{h} @ {self.fps} fps")
            event("connecting", name=self.name, address=self.addr[0], width=w, height=h, fps=self.fps,
                  device_id=self.device_id, link=self.link)
            with self.lock:
                self.want_size = (w, h)
                self._show(w, h)
            deadline = time.monotonic() + FIRST_FRAME_TIMEOUT
            while not self.first_frame.wait(0.05):
                p = self.capture
                if p is None or p.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(SCREEN_RECORDING_OFF if p is not None and p.returncode == EXIT_NO_SCREEN_RECORDING
                                       else "no picture from the screen capture")
            self.size = self.stream_size
            if self.args.allow_input:
                if cg.CGPreflightPostEventAccess():
                    self.input = Input(lambda: display_bounds(self.display_id))
                else:
                    log("! " + TOUCH_OFF)
                    event("error", message=TOUCH_OFF)
            self._announce()
            header = json.dumps({"v": 1, "codec": "h264", "width": self.size[0], "height": self.size[1],
                                 "mode": self.mode_name(), "modes": ["extend", "mirror"],
                                 "pen": self.input is not None, "rotate": True, "audio": AUDIO_OK,
                                 "keys": self.input is not None, "touch": self.input is not None,
                                 "files": False}) + "\n"
            with self.send_lock:            # the header goes out before any frame or cursor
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
            threading.Thread(target=self._stats_loop, daemon=True).start()
            self._input_loop(rest)
        except Exception as e:  # noqa: BLE001 - reported to the device and the app, then closed
            log("! session error:", e)
            event("error", message=str(e))
            try:
                self.sock.sendall((json.dumps({"v": 1, "error": str(e)}) + "\n").encode())
            except OSError:
                pass
        finally:
            self.close()

    def close(self):
        if not self._close_transport():
            return
        self.stopped.set()
        if self.input is not None:
            self.input.release()
        self.set_audio(False)
        with self.lock:             # waits out a change in progress (each step is bounded)
            capture, self.capture = self.capture, None
            if capture is not None:
                finish(capture)
            had_display = self.display is not None
            self._stop_display()
        if self.first_frame.is_set():
            log(f"- {self.addr[0]} disconnected" + (", display removed" if had_display else ""))
            event("disconnected", address=self.addr[0], device_id=self.device_id)


# --------------------------------------------------------------------------- USB cable (AOA)
AOA_VID = 0x18d1
AOA_PIDS = {0x2d00, 0x2d01, 0x2d04, 0x2d05}      # accessory (+adb, +audio)
# Interfaces that mark an Android device: ADB, MTP/PTP, RNDIS/NCM tethering
ANDROID_IFACES = {(0xff, 0x42, 0x01), (0x06, 0x01, 0x01), (0xe0, 0x01, 0x03), (0xef, 0x04, 0x01),
                  (0x02, 0x0d, 0x00)}
USB_RETRY = 15.0            # seconds before asking a device that refused to switch again


def load_usb_lists():
    try:
        with open(USB_FILE) as f:
            d = json.load(f)
        return set(d.get("allow", [])), set(d.get("ignore", []))
    except (OSError, ValueError):
        return set(), set()


def save_usb_lists(allow, ignore):
    _write_private(USB_FILE, json.dumps({"allow": sorted(allow), "ignore": sorted(ignore)}, indent=2))


def usb_devices():
    """USB devices from the I/O Registry: [{location, serial, name, android, accessory}]"""
    raw = subprocess.run(["ioreg", "-a", "-r", "-c", "IOUSBHostDevice", "-l"], capture_output=True,
                         timeout=5).stdout
    out = []
    for d in plistlib.loads(raw) if raw else []:
        ifaces, mtp = set(), False
        for c in d.get("IORegistryEntryChildren", []):
            if "bInterfaceClass" in c:
                ifaces.add((c["bInterfaceClass"], c.get("bInterfaceSubClass", 0), c.get("bInterfaceProtocol", 0)))
                mtp = mtp or "MTP" in str(c.get("kUSBString", ""))
        vid, pid = d.get("idVendor", 0), d.get("idProduct", 0)
        name = " ".join(x for x in (d.get("USB Vendor Name"), d.get("USB Product Name")) if x) or f"{vid:04x}:{pid:04x}"
        out.append({"location": f"{d.get('locationID', 0):x}", "serial": d.get("USB Serial Number", ""),
                    "name": name, "accessory": vid == AOA_VID and pid in AOA_PIDS,
                    "android": bool(ifaces & ANDROID_IFACES) or mtp})
    return out


class UsbWatcher:
    """Switches approved Android devices into accessory mode and bridges them to the host."""

    def __init__(self, port, stop, allow_any=False):
        self.port, self.stop, self.allow_any = port, stop, allow_any
        self.bridges = {}       # location -> Popen
        self.tried = {}         # serial -> last switch attempt
        self.offered = set()    # serials we asked the user about (this plug-in)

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
            except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException) as e:
                log("! USB scan:", e)
            self.stop.wait(1.0)
        for p in list(self.bridges.values()):
            p.terminate()

    def scan(self):
        devs = usb_devices()
        self.offered &= {d["serial"] for d in devs if d["serial"]}   # unplugged: may ask again
        for loc, p in list(self.bridges.items()):
            if p.poll() is not None:
                del self.bridges[loc]
        allow, ignore = load_usb_lists()
        for d in devs:
            if d["accessory"]:
                if d["location"] not in self.bridges:
                    self.start_bridge(d)
                continue
            serial = d["serial"]
            if not d["android"] or not serial or serial in ignore:
                continue
            if serial in allow or self.allow_any:
                if time.time() - self.tried.get(serial, 0) > USB_RETRY:
                    self.tried[serial] = time.time()
                    self.switch(d)
            elif serial not in self.offered:
                self.offered.add(serial)
                log(f"  USB: {d['name']} plugged in. Approve it in the ExtendX app to use it over the cable")
                event("usb_device", serial=serial, name=d["name"])

    def switch(self, d):
        r = subprocess.run([USB_HELPER, "switch", d["location"]], capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            log(f"  USB: {d['name']} switched to accessory mode")
        else:
            log(f"! USB: could not switch {d['name']}: {(r.stderr or r.stdout).strip()}")

    def start_bridge(self, d):
        log(f"  USB: bridging {d['name']} (location {d['location']})")
        p = subprocess.Popen([USB_HELPER, "bridge", d["location"], str(self.port)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.bridges[d["location"]] = p

        def relay():
            for line in helper_lines(p.stderr):
                log("  [usb]", line.rstrip())
        threading.Thread(target=relay, daemon=True).start()


# --------------------------------------------------------------------------- discovery
def ipv4_networks():
    """-> [(address, broadcast)] of every IPv4 interface that has a broadcast address."""
    try:
        text = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return re.findall(r"\binet ([\d.]+) netmask \S+ broadcast ([\d.]+)", text)


def broadcast_addresses():
    """Broadcast address of every IPv4 interface (Wi-Fi, Ethernet, USB tethering)."""
    return {"255.255.255.255"} | {b for _, b in ipv4_networks()}


# --------------------------------------------------------------------------- main
def mac_name():
    """The name the Mac shows in Sharing settings (the hostname is often a network's name)."""
    try:
        return subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True,
                              timeout=2).stdout.strip()[:64]
    except (OSError, subprocess.SubprocessError):
        return ""


def ask_permissions(want_input):
    """Ask macOS once for what is missing (it adds ExtendX to the lists in System Settings)."""
    have = {"screen": bool(cg.CGPreflightScreenCaptureAccess()),
            "input": want_input and bool(cg.CGPreflightPostEventAccess())}
    if not have["screen"]:
        cg.CGRequestScreenCaptureAccess()
        log("! Screen Recording is off: allow it in System Settings › Privacy & Security › "
            "Screen & System Audio Recording (for the app ExtendX runs in), then restart ExtendX.")
    if want_input and not have["input"]:
        cg.CGRequestPostEventAccess()
        log("! Touch control is off: allow it in System Settings › Privacy & Security › Accessibility.")
    return have


def main():
    ap = argparse.ArgumentParser(description="ExtendX host for macOS: an Android device as another display")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--name", default="", help="computer name shown on devices (default: hostname)")
    ap.add_argument("--fps", type=int, default=120, help="highest frame rate a device may ask for (default 120)")
    ap.add_argument("--bitrate", type=int, default=20000, help="kbit/s (default 20000)")
    ap.add_argument("--max-width", type=int, default=2560, help="cap the display's long side (default 2560)")
    touch = ap.add_mutually_exclusive_group()
    touch.add_argument("--allow-input", action="store_true",
                       help="enable touch, pen and shortcut keys (asks for Accessibility)")
    touch.add_argument("--no-input", dest="allow_input", action="store_false", help=argparse.SUPPRESS)
    ap.add_argument("--mirror", action="store_true",
                    help="mirror a display for every device instead of adding one "
                         "(devices can also choose this themselves)")
    ap.add_argument("--mirror-display", type=int, default=0, metavar="ID",
                    help="display to mirror (default: the main display)")
    ap.add_argument("--stats", action="store_true", help="print fps / bitrate / latency every 5 s")
    ap.add_argument("--no-usb", action="store_true", help="don't use Android devices over the USB cable")
    ap.add_argument("--usb-any", action="store_true",
                    help="use every Android device plugged in by USB, without asking")
    ap.add_argument("--no-pairing", action="store_true",
                    help="let any device connect without pairing (trusted networks only)")
    ap.add_argument("--events", action="store_true",
                    help="machine-readable status on stdout and commands on stdin (desktop app)")
    args = ap.parse_args()
    protocol.HOST_NAME = args.name.strip()[:64] or (not os.environ.get("EXTENDX_NAME") and mac_name()) or ""
    protocol.EVENTS = args.events
    if not os.access(HELPER, os.X_OK):
        sys.exit(f"{HELPER} is missing: run host/macos/build.sh")
    have = ask_permissions(args.allow_input)

    stop = threading.Event()
    threading.Thread(target=discovery_loop, args=(args.port, stop, broadcast_addresses), daemon=True).start()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("0.0.0.0", args.port))
    except OSError as e:
        event("error", message=f"Port {args.port} is already in use. Is ExtendX already running?", fatal=True)
        sys.exit(f"port {args.port}: {e.strerror}. Is ExtendX already running?")
    srv.listen(2)

    current = {"s": None}
    take_lock = threading.Lock()

    def take_over(sess):
        """A device passed pairing: it becomes the current one, replacing any other."""
        with take_lock:
            old = current["s"]
            if old is not None and old is not sess and old.alive:
                log(f"  {sess.addr[0]} replaces the current device")
                old.close()
            current["s"] = sess

    def accept_loop():
        while not stop.is_set():
            try:
                sock, addr = srv.accept()
            except OSError:
                break
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
            sess = MacSession(sock, addr, args)
            sess.on_ready = take_over
            threading.Thread(target=sess.run, daemon=True).start()

    threading.Thread(target=accept_loop, daemon=True).start()
    usb = UsbWatcher(args.port, stop, allow_any=args.usb_any) if not args.no_usb else None
    if usb is not None:
        threading.Thread(target=usb.run, daemon=True).start()
    log(f"ExtendX host on {computer_name()}:{args.port}  encoder: VideoToolbox")
    log("Open the ExtendX app on your phone/tablet (same Wi-Fi, or a USB cable).")
    event("ready", port=args.port, host=computer_name(), encoders=["VideoToolbox"], permissions=have,
          addresses=[{"ip": ip, "usb": False} for ip, _ in ipv4_networks()])

    def command_loop():
        """--events: one command per line on stdin. EOF (the app went away) stops the host."""
        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "disconnect" and current["s"] is not None:
                current["s"].close()
            elif cmd == "deny":
                pending = protocol._pairing_session
                if pending is not None:
                    pending.close()
            elif cmd.startswith("usb_allow ") and usb is not None:
                usb.allow(cmd.split(" ", 1)[1])
            elif cmd.startswith("usb_ignore ") and usb is not None:
                usb.ignore(cmd.split(" ", 1)[1])
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if protocol.EVENTS:
        threading.Thread(target=command_loop, daemon=True).start()
    while not stop.wait(1):
        pass
    srv.close()
    if current["s"] is not None:
        current["s"].close()        # removes the display before the host exits
    if usb is not None:
        for p in list(usb.bridges.values()):
            p.terminate()           # each tells its device that the stream ended


if __name__ == "__main__":
    main()
