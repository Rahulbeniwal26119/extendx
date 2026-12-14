"""The macOS host: touch gestures, the window's server, and a whole session against the
helper's test pattern (no screen is read, no display is added, no event reaches the Mac)."""
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.request

if sys.platform != "darwin":
    raise unittest.SkipTest("Requires macOS")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import extendx_mac as mac
import extendx_protocol as protocol
import extendx_ui as ui


class Recorder(mac.Input):
    """Input whose events are written down instead of posted."""

    def __init__(self):
        super().__init__(lambda: (0.0, 0.0, 1001.0, 801.0))   # 0..1 -> 0..1000 x 0..800 points
        self.events = []

    def _mouse(self, kind, p, clicks=1, pressure=None):
        self.events.append(("mouse", kind, round(p[0]), round(p[1]), clicks, self.flags))

    def _scroll(self, dx, dy, phase=0, momentum=0):
        self.events.append(("scroll", dx, dy, phase, momentum))

    def _keyboard(self, code, pressed):
        self.events.append(("key", code, pressed, self.flags))


class GestureTests(unittest.TestCase):
    def setUp(self):
        self.i = Recorder()

    def kinds(self):
        return [e[1] if e[0] == "mouse" else e[0] for e in self.i.events]

    def scrolls(self):
        return [e for e in self.i.events if e[0] == "scroll"]

    def test_tap_clicks_and_quick_taps_count_up(self):
        for _ in range(2):
            self.i.touch(mac.TOUCH_DOWN, 0, 0.5, 0.5)
            self.i.touch(mac.TOUCH_UP, 0, 0.5, 0.5)
        self.assertEqual(self.i.events[:3], [("mouse", mac.MOVE, 500, 400, 1, 0),
                                             ("mouse", mac.LDOWN, 500, 400, 1, 0),
                                             ("mouse", mac.LUP, 500, 400, 1, 0)])
        self.assertEqual(self.i.events[4][1:5], (mac.LDOWN, 500, 400, 2))

    def test_a_swipe_scrolls_with_the_content_following(self):
        self.i.touch(mac.TOUCH_DOWN, 0, 0.5, 0.5)
        self.i.touch(mac.TOUCH_MOVE, 0, 0.5, 0.505)       # within the slop: still a tap
        self.assertEqual(self.kinds(), [mac.MOVE])
        for y in (0.45, 0.4, 0.35):                       # up the screen, right away
            time.sleep(0.1)                               # slow: no coasting afterwards
            self.i.touch(mac.TOUCH_MOVE, 0, 0.5, y)
        time.sleep(0.1)
        self.i.touch(mac.TOUCH_UP, 0, 0.5, 0.35)
        scrolls = self.scrolls()
        self.assertEqual([e[3] for e in scrolls], [mac.PHASE_BEGAN, mac.PHASE_CHANGED, mac.PHASE_CHANGED,
                                                    mac.PHASE_ENDED])
        self.assertAlmostEqual(sum(e[2] for e in scrolls), -80.0)   # 0.45 -> 0.35 of 800 points
        self.assertNotIn(mac.LDOWN, self.kinds())
        self.assertIsNone(self.i.coast)

    def test_a_flick_coasts_until_the_next_touch(self):
        self.i.touch(mac.TOUCH_DOWN, 0, 0.5, 0.8)
        for y in (0.7, 0.6, 0.5, 0.4):
            self.i.touch(mac.TOUCH_MOVE, 0, 0.5, y)
            time.sleep(0.01)
        self.i.touch(mac.TOUCH_UP, 0, 0.5, 0.4)
        time.sleep(0.1)
        coasting = [e for e in self.scrolls() if e[4]]
        self.assertEqual(coasting[0][4], mac.MOMENTUM_BEGIN)
        self.assertLess(coasting[0][2], 0)                # still moving up
        self.i.touch(mac.TOUCH_DOWN, 0, 0.5, 0.5)         # a finger stops it
        self.assertEqual(self.scrolls()[-1][4], mac.MOMENTUM_END)
        count = len(self.i.events)
        time.sleep(0.05)
        self.assertEqual(len(self.i.events), count)

    def test_hold_then_move_drags_from_where_the_finger_landed(self):
        with patch.object(mac, "DRAG_HOLD", 0.05):
            self.i.touch(mac.TOUCH_DOWN, 3, 0.1, 0.1)
            time.sleep(0.1)
            self.i.touch(mac.TOUCH_MOVE, 3, 0.2, 0.1)
            self.i.touch(mac.TOUCH_MOVE, 3, 0.3, 0.2)
            self.i.touch(mac.TOUCH_UP, 3, 0.3, 0.2)
        self.assertEqual(self.kinds(), [mac.MOVE, mac.LDOWN, mac.DRAG, mac.DRAG, mac.LUP])
        self.assertEqual(self.i.events[1][2:4], (100, 80))
        self.assertEqual(self.i.events[-1][2:4], (300, 160))

    def test_two_fingers_scroll_and_tap_to_right_click(self):
        self.i.touch(mac.TOUCH_DOWN, 0, 0.4, 0.5)
        self.i.touch(mac.TOUCH_DOWN, 1, 0.6, 0.5)
        self.i.touch(mac.TOUCH_UP, 1, 0.6, 0.5)
        self.i.touch(mac.TOUCH_UP, 0, 0.4, 0.5)
        self.assertEqual(self.kinds(), [mac.MOVE, mac.RDOWN, mac.RUP])
        self.i.events.clear()
        self.i.touch(mac.TOUCH_DOWN, 0, 0.4, 0.5)
        self.i.touch(mac.TOUCH_DOWN, 1, 0.6, 0.5)
        for y in (0.45, 0.4):
            self.i.touch(mac.TOUCH_MOVE, 0, 0.4, y)
            self.i.touch(mac.TOUCH_MOVE, 1, 0.6, y)
        self.i.touch(mac.TOUCH_UP, 0, 0.4, 0.4)
        self.assertEqual(self.scrolls()[0][3], mac.PHASE_BEGAN)
        self.assertNotIn(mac.RDOWN, self.kinds())

    def test_a_long_press_right_clicks_when_lifted(self):
        with patch.object(mac, "LONG_PRESS", 0.05):
            self.i.touch(mac.TOUCH_DOWN, 0, 0.2, 0.2)
            time.sleep(0.1)
            self.i.touch(mac.TOUCH_UP, 0, 0.2, 0.2)
        self.assertEqual(self.kinds(), [mac.MOVE, mac.RDOWN, mac.RUP])

    def test_shortcut_keys_hold_modifiers_until_released(self):
        self.i.key(0xffe3, True)                         # the device's Ctrl: Command
        self.i.touch(mac.TOUCH_DOWN, 0, 0.5, 0.5)
        self.i.touch(mac.TOUCH_UP, 0, 0.5, 0.5)          # Command-click
        self.i.key(0x1234, True)                         # not on the bar: ignored
        self.i.release()
        self.assertEqual(self.i.events[0], ("key", 0x37, True, mac.COMMAND))
        self.assertEqual(self.i.events[2][5], mac.COMMAND)
        self.assertEqual(self.i.events[-1], ("key", 0x37, False, 0))


class WindowTests(unittest.TestCase):
    """The ExtendX window's server, on a Mac."""

    def setUp(self):
        from http.server import ThreadingHTTPServer

        self.enterContext(patch.object(ui, "SETTINGS", os.path.join(self.enterContext(tempfile.TemporaryDirectory()),
                                                                    "ui.json")))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        self.server.daemon_threads = True
        self.server.token, self.server.hub, self.server.seen = "righttoken", ui.Hub(), 0.0
        self.server.host = Mock(running=Mock(return_value=False))
        self.server.settings = dict(ui.DEFAULTS)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def post(self, payload):
        request = urllib.request.Request(self.base + "/action?t=righttoken", method="POST",
                                         data=json.dumps(payload).encode())
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)

    def test_the_page_shows_the_mac_parts(self):
        with urllib.request.urlopen(self.base + "/?t=righttoken", timeout=10) as answer:
            body = answer.read()
        self.assertIn(b'data-platform="mac"', body)
        self.assertNotIn(b"__PLATFORM__", body)

    def test_usb_answers_reach_the_host_only_for_a_plain_serial(self):
        self.assertTrue(self.post({"action": "usb_allow", "serial": "HA27K19A"})["ok"])
        self.server.host.send.assert_called_once_with("usb_allow HA27K19A")
        self.assertFalse(self.post({"action": "usb_ignore", "serial": "x\nstop"})["ok"])
        self.assertFalse(self.post({"action": "open", "what": "/Applications/Calculator.app"})["ok"])
        self.assertFalse(self.post({"action": "setup"})["ok"])     # the Windows driver install
        self.server.host.send.assert_called_once()

    def test_the_host_runs_the_mac_host_with_touch_unless_turned_off(self):
        self.assertTrue(ui.DEFAULTS["touch"])
        with patch.object(ui.subprocess, "Popen") as spawn:
            spawn.return_value = Mock(poll=Mock(return_value=None), stdout=[], stderr=[])
            ui.Host(ui.Hub()).start({**ui.DEFAULTS, "touch": False, "fps": 90})
        command = spawn.call_args[0][0]
        self.assertTrue(command[2].endswith("extendx_mac.py"))
        self.assertEqual(command[command.index("--fps") + 1], "90")
        self.assertIn("--no-input", command)
        self.assertEqual(spawn.call_args[1]["creationflags"], 0)


@unittest.skipUnless(os.access(mac.HELPER, os.X_OK), "run host/macos/build.sh first")
class SessionTests(unittest.TestCase):
    def setUp(self):
        for setting in ("TRUSTED_FILE", "HOST_ID_FILE"):
            path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), setting)
            self.enterContext(patch.object(protocol, setting, path))
        # The test picture needs no permission, whatever runs the tests.
        self.enterContext(patch.object(mac.cg, "CGPreflightScreenCaptureAccess", return_value=True))
        real_spawn = mac.spawn
        self.enterContext(patch.object(mac, "spawn", lambda *a: real_spawn(*a, *(
            ["--source", "pattern"] if a[0] == "capture" else []))))
        self.args = SimpleNamespace(max_width=2560, bitrate=4000, fps=60, no_input=True, mirror=True,
                                    mirror_display=0, stats=False)

    def connect(self):
        server, self.client = socket.socketpair()
        self.client.settimeout(15)
        self.session = mac.MacSession(server, ("127.0.0.1", 0), self.args)
        self.worker = threading.Thread(target=self.session.run, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join, 5)
        self.addCleanup(self.client.close)
        reader = self.client.makefile("rb", buffering=0)
        self.addCleanup(reader.close)

        def send(obj):
            self.client.sendall(json.dumps(obj).encode() + b"\n")

        private = ec.generate_private_key(ec.SECP256R1())
        public = private.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
        commit = hashlib.sha256(public).hexdigest()
        send({"auth": True, "enc": 2, "device_id": "test", "commit": commit, "codecs": ["h264"], "cursor": True,
              "mode": "mirror", "rotate": True, "width": 800, "height": 600, "acks": True, "heartbeat": True,
              "fps": 30})
        greeting = json.loads(reader.readline())
        peer = base64.b64decode(greeting["pub"])
        secret = private.exchange(ec.ECDH(), serialization.load_der_public_key(peer))
        transcript = protocol.transcript("test", greeting["host_id"], greeting["nonce"], commit, peer, public)
        send({"pub": base64.b64encode(public).decode()})
        self.assertEqual(json.loads(reader.readline())["auth"], "pin")
        send({"confirm": protocol.pair_confirm(secret, transcript)})
        self.assertEqual(json.loads(reader.readline())["auth"], "paired")
        rx, tx = protocol.session_keys(secret, protocol.new_pairing_key(secret, transcript), transcript)
        self.stream = protocol.SecureSocket(self.client, tx, rx)
        return json.loads(self.stream.recv(4096))

    def control(self, kind, x=0.0, y=0.0):
        self.stream.sendall(struct.pack(protocol.INPUT_FMT, kind, 0, 0, x, y))

    def packet(self):
        """-> (flags, payload) of the next video or size packet; frames are acked."""
        while True:
            data = self.stream.recv(1 << 24)
            length, flags, _ = struct.unpack_from(protocol.FRAME_HDR, data)
            self.assertEqual(len(data), 13 + length)
            if flags & (protocol.FLAG_CURSOR | protocol.FLAG_SPRITE):
                continue
            if not flags & protocol.FLAG_CONFIG:
                self.control(protocol.MSG_ACK)
            return flags, data[13:]

    def test_mirror_session_streams_resizes_and_ends(self):
        header = self.connect()
        self.assertEqual((header["codec"], header["width"], header["height"]), ("h264", 800, 600))
        self.assertEqual((header["mode"], header["modes"], header["rotate"]), ("mirror", ["extend", "mirror"], True))
        self.assertFalse(header["touch"])
        flags, data = self.packet()
        self.assertTrue(flags & protocol.FLAG_KEYFRAME)
        self.assertEqual(data[:4], b"\0\0\0\1")
        self.assertEqual(data[4] & 0x1F, 7)              # SPS first: a decoder can start here
        self.control(protocol.MSG_RESIZE, 1000, 700)
        while not (flags := self.packet()[0]) & protocol.FLAG_CONFIG:
            pass
        flags, data = self.packet()
        self.assertTrue(flags & protocol.FLAG_KEYFRAME)
        self.assertEqual(self.session.stream_size, (1000, 700))
        self.control(protocol.MSG_KEYFRAME)
        deadline = time.monotonic() + 3
        while not self.packet()[0] & protocol.FLAG_KEYFRAME:
            self.assertLess(time.monotonic(), deadline)
        capture = self.session.capture
        self.control(protocol.MSG_BYE)
        self.worker.join(5)
        self.assertFalse(self.worker.is_alive())
        self.assertIsNotNone(capture.poll())             # the helper is gone with the session


if __name__ == "__main__":
    unittest.main()
