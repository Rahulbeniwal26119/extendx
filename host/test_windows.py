"""Exercise Windows capture with a test pattern, without reading the desktop."""
import base64
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

if sys.platform != "win32":
    raise unittest.SkipTest("Requires the Windows host and FFmpeg build")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import imageio_ffmpeg

import extendx_cursor as cursor
import extendx_display as display
import extendx_protocol as protocol
import extendx_setup as setup
import extendx_ui as ui
import extendx_windows as windows


def fake_display(name=r"\.\DISPLAY1", width=640, height=360, *, device_id=r"PCI\VEN_TEST",
                 flags=display.ATTACHED | display.PRIMARY, x=0, y=0, refresh=144):
    return display.Display(name, "Test adapter", device_id, flags, x, y, width, height, refresh)


class TetherTests(unittest.TestCase):
    def test_detect_usb_network_drivers_without_guessing_subnets(self):
        with patch.object(windows, "adapter_guid", return_value="{adapter}"), \
                patch.object(windows, "registry_text") as read:
            for service in ("usbrndis6", "UsbNcm", "ssudrndis"):
                read.side_effect = [r"USB\VID_1234", service]
                self.assertEqual(windows.tether_adapter(1), "{adapter}")
            read.side_effect = [r"USB\VID_1234", "Realtek"]
            self.assertIsNone(windows.tether_adapter(2))
            read.side_effect = [r"PCI\VEN_1234"]
            self.assertIsNone(windows.tether_adapter(3))

    def test_tether_targets_are_scoped_to_the_cable(self):
        usb = ipaddress.IPv4Interface("10.217.23.79/24")
        adapters = [(1, ipaddress.IPv4Interface("192.168.2.100/24")),
                    (2, ipaddress.IPv4Interface("169.254.9.1/16")), (3, usb)]
        with patch.object(windows, "ipv4_interfaces", return_value=adapters), \
                patch.object(windows, "tether_adapter", side_effect={1: None, 2: "usb", 3: "usb"}.get):
            self.assertEqual(list(windows.tether_interfaces()), [("usb", usb)])
        with patch.object(windows, "registry_text", return_value="10.217.23.192"):
            self.assertEqual(windows.tether_targets("usb", usb), {"10.217.23.192", "10.217.23.255"})
        with patch.object(windows, "registry_text", return_value="192.168.2.1"):
            self.assertEqual(windows.tether_targets("usb", usb), {"10.217.23.255"})

    def test_usb_only_waits_and_rebinds_after_dhcp_change(self):
        first = ("usb", ipaddress.IPv4Interface("10.1.2.3/24"))
        second = ("usb", ipaddress.IPv4Interface("10.4.5.6/24"))
        args = SimpleNamespace(usb=True)
        links = [iter(()), iter([first]), iter(()), iter([second])]
        with patch.object(windows, "tether_interfaces", side_effect=links), \
                patch.object(windows.time, "sleep") as sleep, \
                patch.object(windows, "serve_network", side_effect=[None, KeyboardInterrupt]) as serve:
            with self.assertRaises(KeyboardInterrupt):
                windows.serve(args)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual([c.args for c in serve.call_args_list], [(args, first), (args, second)])

    def test_usb_stream_and_discovery_bind_only_to_tether_address(self):
        link = ("usb", ipaddress.IPv4Interface("10.1.2.3/24"))
        args = SimpleNamespace(port=7860, allow_input=False, display="auto", extend=True)
        with patch.object(windows.socket, "socket") as listener, \
                patch.object(windows, "discovery_loop") as discovery, \
                patch.object(windows, "tether_interfaces", return_value=iter(())):
            windows.serve_network(args, link)
            listener.return_value.__enter__.return_value.bind.assert_called_once_with(("10.1.2.3", 7860))
            self.assertEqual(discovery.call_args.args[-1], "10.1.2.3")
            self.assertTrue(discovery.call_args.args[1].is_set())


class CaptureTests(unittest.TestCase):
    def test_fit_without_upscaling(self):
        self.assertEqual(windows.picture_size((1920, 1080), 800, 1280), (1280, 720))
        self.assertEqual(windows.picture_size((1080, 1920), 1280, 800), (720, 1280))
        self.assertEqual(windows.picture_size((1365, 769), 2560, 1440), (1364, 768))
        self.assertEqual(windows.picture_size((3840, 2160), 3840, 2160), (2560, 1440))

    def test_packet_ready_without_next_frame(self):
        video = io.BytesIO(b"firstsecond")
        packets = windows.access_units(video, io.BytesIO(b"EX 5 K\nEX 6 N\n"))
        self.assertEqual(next(packets), (True, b"first"))
        self.assertEqual(video.tell(), 5)
        self.assertEqual(next(packets), (False, b"second"))
        with self.assertRaises(ValueError):
            next(windows.access_units(io.BytesIO(b"short"), io.BytesIO(b"EX 15 K\n")))

    def test_native_desktop_capture_avoids_cpu_copy(self):
        cmd = windows.encoder_command("ffmpeg", (1920, 1080), (1920, 1080), 120, "d3d11", "nvenc")
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("ddagrab=", graph)
        self.assertNotIn("hwdownload", graph)
        self.assertIn("h264_nvenc", cmd)
        self.assertEqual(cmd[cmd.index("-delay") + 1], "0")

    def test_desktop_duplication_with_cpu_encoding(self):
        cmd = windows.encoder_command("ffmpeg", (1920, 1080), (1280, 720), 120, "d3d11", "x264")
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("hwdownload,format=bgra,scale=1280:720", graph)
        self.assertIn("libx264", cmd)
        self.assertNotIn("h264_nvenc", cmd)

    def test_usb_allows_more_video_detail(self):
        for usb, quality, bitrate in ((False, "19", "12000k"), (True, "15", "40000k")):
            for encoder, option in (("x264", "-crf"), ("nvenc", "-cq")):
                cmd = windows.encoder_command("ffmpeg", (1920, 1080), (1920, 1080), 60, "d3d11", encoder, usb)
                self.assertEqual(cmd[cmd.index(option) + 1], quality)
                self.assertEqual(cmd[cmd.index("-maxrate") + 1], bitrate)

    def encode_pattern(self, pattern, fps):
        source = ["-f", "lavfi", "-i", f"{pattern}:size=640x360:rate={fps}:duration=2,format=bgra"]
        with patch.object(windows, "desktop_input", return_value=source):
            cmd = windows.encoder_command(imageio_ffmpeg.get_ffmpeg_exe(), (640, 360),
                                          (640, 360), fps, "gdi", "x264")
        result = subprocess.run(cmd, capture_output=True, check=True, timeout=15)
        return list(windows.access_units(io.BytesIO(result.stdout), io.BytesIO(result.stderr)))

    def test_idle_cpu_stream_refines_then_skips_repeats_without_forcing_idrs(self):
        frames = self.encode_pattern("color=c=blue", 60)
        self.assertTrue(frames[0][0])
        self.assertEqual(sum(key for key, frame in frames), 1)
        self.assertGreaterEqual(len(frames), 11)
        self.assertLessEqual(len(frames), 12)

    def test_moving_cpu_stream_keeps_every_frame_at_120_fps(self):
        frames = self.encode_pattern("testsrc2=alpha=255", 120)
        self.assertEqual(len(frames), 240)
        self.assertEqual([i for i, (key, _) in enumerate(frames) if key], [0, 120])

    def test_idle_recovery_starts_a_new_stream_only_after_a_loss(self):
        session = windows.WindowsSession(None, None, None)
        session.capture_size = (1920, 1080)
        session.last_key = -10
        session.need_key = False
        messages = [(typ, 0, 0, 0, 0) for typ in (protocol.MSG_PING, protocol.MSG_KEYFRAME)]
        with patch.object(session, "_messages", return_value=messages), \
                patch.object(session, "_start_capture") as restart:
            session._inputs(b"")
            restart.assert_called_once_with(session.capture_size)

    def test_cursor_overlay_disables_both_capture_cursors(self):
        size = (1920, 1080)
        cmd = windows.encoder_command("ffmpeg", size, size, 60, "d3d11", "x264", draw_mouse=False)
        self.assertIn("draw_mouse=0", cmd[cmd.index("-filter_complex") + 1])
        cmd = windows.encoder_command("ffmpeg", size, size, 60, "gdi", "x264", draw_mouse=False)
        self.assertEqual(cmd[cmd.index("-draw_mouse") + 1], "0")

    def test_cursor_packets_track_resize_and_visibility_without_repeating_shapes(self):
        session = SimpleNamespace(source=(1920, 1080), _send_unacked=Mock(), _origin=lambda: (0, 0))
        overlay = cursor.Cursor(session)
        with patch.object(cursor, "cursor_sprite", return_value=b"sprite") as render:
            overlay.update((7, 900, 300), (1280, 720))
            overlay.update((7, 900, 300), (1280, 720))
            overlay.update((7, 903, 300), (1280, 720))
            overlay.update((7, 903, 300), (1920, 1080))
            overlay.update((7, -1, 300), (1920, 1080))
            self.assertEqual(render.call_count, 2)
        packets = [c.args for c in session._send_unacked.call_args_list]
        self.assertEqual([flag for data, flag in packets], [8, 4, 4, 8, 4, 4])
        self.assertEqual(struct.unpack(">iiB", packets[1][0]), (600, 200, 1))
        self.assertEqual(struct.unpack(">iiB", packets[-1][0]), (0, 0, 0))

    def test_congested_queue_resumes_only_at_a_keyframe(self):
        session = windows.WindowsSession(None, None, None)
        session.enqueue_timeout = 0.008
        size = (640, 360)
        session._deliver(True, 0, b"first", size)
        session._deliver(False, 1, b"second", size)
        session._deliver(False, 2, b"dropped", size)
        self.assertEqual(session.stats["dropped"], 1)
        self.assertEqual(session.out_q.get_nowait()[2], b"first")
        self.assertEqual(session.out_q.get_nowait()[2], b"second")
        session._deliver(False, 3, b"missing reference", size)
        session._deliver(True, 4, b"recovered", size)
        self.assertEqual(session.out_q.get_nowait()[2], b"recovered")
        self.assertFalse(session.need_key)

    def test_mouse_drag_releases_on_disconnect(self):
        with patch.object(windows.ctypes, "windll") as api:
            mouse = windows.Mouse((0, 0, 1920, 1080))
            mouse.touch(protocol.TOUCH_DOWN, 7, 0, 0)
            mouse.touch(protocol.TOUCH_DOWN, 5, 0.5, 0.5)
            mouse.touch(protocol.TOUCH_UP, 5, 0.5, 0.5)
            mouse.touch(protocol.TOUCH_MOVE, 7, 1, 1)
            self.assertEqual(api.user32.SetCursorPos.call_count, 2)
            api.user32.SetCursorPos.assert_called_with(1919, 1079)
            mouse.release()
            mouse.release()
            self.assertEqual([c.args[0] for c in api.user32.mouse_event.call_args_list], [2, 4])


def video_pattern(source, fps, draw_mouse=True, origin=(0, 0)):
    return ["-re", "-f", "lavfi", "-i", f"testsrc2=size={source[0]}x{source[1]}:rate={fps}"]


class DisplayTests(unittest.TestCase):
    def test_virtual_displays_are_the_ones_without_graphics_hardware(self):
        self.assertFalse(fake_display(device_id=r"PCI\VEN_10DE&DEV_25A2").virtual)
        self.assertFalse(fake_display(device_id=r"ACPI\QCOM0C40").virtual)
        self.assertTrue(fake_display(device_id=r"Root\MTTVDD").virtual)
        self.assertTrue(fake_display(device_id=r"ROOT\VirtualDisplayDriver").virtual)
        # A driver that hangs its display off its own virtual bus has no ROOT\ prefix.
        self.assertTrue(fake_display(
            device_id="VID_DATRONICSOFT_PID_SPACEDESK_VIRTUAL_DISPLAY_0003").virtual)
        self.assertEqual(fake_display(device_id=r"Root\MTTVDD").driver, "Virtual Display Driver")
        self.assertEqual(fake_display(device_id=r"Root\Something").driver, "Test adapter")

    def test_a_driver_made_for_the_job_beats_another_app_s_display(self):
        other = fake_display(r"\\.\DISPLAY2", 1920, 1080, flags=display.ATTACHED, x=1920,
                             device_id="VID_DATRONICSOFT_PID_SPACEDESK_VIRTUAL_DISPLAY_0003")
        made_for_it = fake_display(r"\\.\DISPLAY3", 1024, 768, flags=display.ATTACHED, x=3840,
                                   device_id=r"Root\MTTVDD")
        with patch.object(display, "displays", return_value=[fake_display(), other, made_for_it]):
            self.assertEqual(display.extendable(), [made_for_it, other])

    def test_extending_ignores_real_monitors_and_the_primary_one(self):
        real = fake_display(r"\.\DISPLAY1", device_id=r"PCI\VEN_10DE")
        # A driver that took over the primary display would mirror, not extend.
        primary = fake_display(r"\.\DISPLAY2", device_id=r"Root\MTTVDD")
        spare = fake_display(r"\.\DISPLAY3", 2800, 1752, device_id=r"Root\MTTVDD",
                             flags=display.ATTACHED, x=1920)
        with patch.object(display, "displays", return_value=[real, primary, spare]):
            self.assertEqual(display.extendable(), [spare])
            self.assertEqual(windows.extend_target("auto"), spare)
            self.assertEqual(windows.extend_target("DISPLAY3"), None)  # find() is not patched

    def test_extend_hint_names_a_driver_that_is_installed_but_off(self):
        off = fake_display(r"\.\DISPLAY5", 0, 0, device_id=r"Root\MTTVDD", flags=0)
        with patch.object(display, "displays", return_value=[off]):
            self.assertIn("Virtual Display Driver is installed", windows.extend_hint())
        with patch.object(display, "displays", return_value=[fake_display()]):
            self.assertIn("virtual display driver", windows.extend_hint())

    def test_the_window_knows_whether_set_up_should_install_or_turn_on(self):
        off = fake_display(r"\\.\DISPLAY5", 0, 0, device_id=r"Root\MTTVDD", flags=0)
        other = fake_display(r"\\.\DISPLAY6", 0, 0, device_id=r"SWD\VID_DATRONICSOFT", flags=0)
        with patch.object(display, "displays", return_value=[fake_display(), off]):
            self.assertEqual(windows.driver_state(None), "off")
        with patch.object(display, "displays", return_value=[fake_display(), other]):
            self.assertEqual(windows.driver_state(None), "missing")
        self.assertEqual(windows.driver_state(off), "on")

    def test_best_mode_matches_the_panel_shape_before_its_size(self):
        offered = [(1920, 1080, 60), (1600, 1024, 60), (2560, 1600, 60), (2560, 1600, 30)]
        with patch.object(display, "modes", return_value=offered):
            # A 16:10 panel takes the 16:10 mode, not the larger 16:9 one.
            self.assertEqual(display.best_mode("d", 2560, 1600), (2560, 1600, 60))
            self.assertEqual(display.best_mode("d", 1280, 800), (2560, 1600, 60))
            # An exact match always wins.
            self.assertEqual(display.best_mode("d", 1920, 1080), (1920, 1080, 60))
        with patch.object(display, "modes", return_value=[]):
            self.assertIsNone(display.best_mode("d", 1920, 1080))

    def test_a_virtual_display_on_the_graphics_card_is_duplicated_not_gdi_grabbed(self):
        session = windows.WindowsSession.__new__(windows.WindowsSession)
        screen = fake_display(r"\\.\DISPLAY20", 2560, 1440, device_id=r"Root\MttVDD",
                              flags=display.ATTACHED, x=1920)
        with patch.object(display, "dxgi_outputs",
                          return_value={r"\\.\DISPLAY1": (0, 0), screen.name: (0, 1)}):
            self.assertEqual(session._duplication_output(screen), 1)
        with patch.object(display, "dxgi_outputs", return_value={screen.name: (1, 0)}):
            self.assertIsNone(session._duplication_output(screen))

    def test_the_cursor_is_drawn_where_it_is_on_the_extended_screen(self):
        sent = []
        session = SimpleNamespace(source=(2560, 1440), _origin=lambda: (1920, 0),
                                  _send_unacked=lambda data, flag: sent.append((data, flag)))
        overlay = cursor.Cursor(session)
        with patch.object(cursor, "cursor_sprite", return_value=b"sprite"):
            overlay.update((1, 1920 + 1280, 720), (1280, 720))
            self.assertEqual(overlay.position, (640, 360, True))
            overlay.update((1, 100, 100), (1280, 720))          # on the laptop's screen
            self.assertEqual(overlay.position[2], False)

    def test_gdi_capture_follows_the_monitor_around_the_desktop(self):
        cmd = windows.desktop_input((2800, 1752), 60, True, (-2800, -120))
        self.assertEqual(cmd[cmd.index("-offset_x") + 1], "-2800")
        self.assertEqual(cmd[cmd.index("-offset_y") + 1], "-120")
        self.assertEqual(cmd[cmd.index("-video_size") + 1], "2800x1752")

    def test_duplication_reads_the_output_it_was_given(self):
        cmd = windows.encoder_command("ffmpeg", (2800, 1752), (2800, 1752), 60, "d3d11",
                                      "nvenc", output_idx=2)
        self.assertIn("ddagrab=output_idx=2", cmd[cmd.index("-filter_complex") + 1])

    def test_switching_modes_hands_the_virtual_display_back(self):
        spare = fake_display(r"\.\DISPLAY2", 1024, 768, device_id=r"Root\MTTVDD",
                             flags=display.ATTACHED, x=640)
        args = SimpleNamespace(display="auto", extend=True, fps=60, allow_input=False,
                               capture="gdi", encoder="x264")
        session = windows.WindowsSession(None, None, args)
        session.mirror = False
        resized = spare._replace(width=640, height=400, refresh=60)
        with patch.object(display, "extendable", return_value=[spare]),                 patch.object(display, "best_mode", return_value=(640, 400, 60)),                 patch.object(display, "dxgi_outputs", return_value={}),                 patch.object(display, "find", return_value=resized),                 patch.object(windows, "mirror_target", return_value=fake_display()),                 patch.object(display, "set_mode", side_effect=lambda d, w, h, hz=60, position=None:
                             d._replace(width=w, height=h, refresh=hz)) as set_mode,                 patch.object(session, "_start_capture"):
            session._select_source((800, 600))
            # Extending hands over the display's own pixels, so nothing is scaled.
            self.assertEqual((session.source, session.size), ((640, 400), (640, 400)))
            session.mirror = True
            session._switch((800, 600))
        self.assertEqual(session.source, (640, 360))     # back to the mirrored display
        self.assertEqual(set_mode.call_args_list[-1][0][1:], (1024, 768, 144))

    def test_a_display_that_cannot_match_the_panel_says_how_to_fix_it(self):
        spare = fake_display(r"\\.\DISPLAY2", 1024, 768, device_id=r"Root\MTTVDD",
                             flags=display.ATTACHED, x=640)
        args = SimpleNamespace(display="auto", extend=True, fps=60, allow_input=False,
                               capture="gdi", encoder="x264")
        session = windows.WindowsSession(None, None, args)
        session.mirror = False
        with patch.object(display, "extendable", return_value=[spare]), \
                patch.object(display, "best_mode", return_value=(1920, 1200, 60)), \
                patch.object(display, "set_mode", side_effect=lambda d, w, h, hz=60, position=None:
                             d._replace(width=w, height=h, refresh=hz)), \
                patch.object(windows, "log") as said:
            session._select_source((2944, 1840))
        advice = " ".join(str(call) for call in said.call_args_list)
        self.assertIn("--setup-display --panel 2944x1840", advice)
        # Said once, not on every resize.
        self.assertTrue(session.panel_hint)

    def test_taps_land_on_the_monitor_being_captured(self):
        mouse = windows.Mouse((1920, -120, 2800, 1752))
        with patch.object(windows.ctypes, "windll") as dll:
            dll.user32.SetCursorPos.return_value = 1
            mouse.touch(windows.TOUCH_DOWN, 0, 0.5, 0.5)
            dll.user32.SetCursorPos.assert_called_once_with(1920 + 1400, -120 + 876)


class WindowTests(unittest.TestCase):
    """The local server behind the ExtendX window, including who may talk to it."""

    def setUp(self):
        from http.server import ThreadingHTTPServer

        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, ignore_errors=True)
        self.enterContext(patch.object(ui, "SETTINGS", str(Path(store) / "ui.json")))
        self.hub = ui.Hub()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        self.server.daemon_threads = True
        self.server.token = "righttoken"
        self.server.hub = self.hub
        self.server.host = Mock(running=Mock(return_value=False))
        self.server.settings = dict(ui.DEFAULTS)
        self.server.seen = 0.0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def get(self, path, host=None):
        import urllib.error
        import urllib.request

        request = urllib.request.Request(self.base + path)
        if host:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as refused:
            return refused.code, refused.read()

    def post(self, payload):
        import urllib.request

        request = urllib.request.Request(
            self.base + "/action?t=" + self.server.token, method="POST",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)

    def test_a_request_without_the_right_token_gets_nothing(self):
        self.assertEqual(self.get("/")[0], 404)
        self.assertEqual(self.get("/?t=wrong")[0], 404)
        self.assertEqual(self.get("/events?t=wrong")[0], 404)
        self.assertEqual(self.get("/?t=" + self.server.token)[0], 200)

    def test_a_page_at_another_name_for_this_computer_is_refused(self):
        # A hostname that resolves to 127.0.0.1 would otherwise let any web page in.
        self.assertEqual(self.get("/?t=" + self.server.token, host="attacker.example")[0], 404)

    def test_the_window_is_served_with_a_token_of_its_own(self):
        code, body = self.get("/?t=" + self.server.token)
        self.assertEqual(code, 200)
        self.assertIn(b"righttoken", body)
        self.assertNotIn(b"__TOKEN__", body)

    def test_unknown_routes_and_actions_do_nothing(self):
        self.assertEqual(self.get("/../extendx_ui.py?t=" + self.server.token)[0], 404)
        self.assertEqual(self.post({"action": "sudo"}), {"ok": False, "message": "unknown action"})

    def test_settings_are_checked_before_they_are_kept(self):
        self.assertFalse(self.post({"action": "setting", "name": "evil", "value": 1})["ok"])
        self.post({"action": "setting", "name": "fps", "value": 9999})
        self.assertEqual(self.server.settings["fps"], 144)
        self.post({"action": "setting", "name": "fps", "value": -5})
        self.assertEqual(self.server.settings["fps"], 10)
        self.post({"action": "setting", "name": "touch", "value": "yes please"})
        self.assertIs(self.server.settings["touch"], True)
        self.post({"action": "setting", "name": "display", "value": "x" * 200})
        self.assertEqual(len(self.server.settings["display"]), 64)

    def test_approving_a_device_tells_the_host_once(self):
        self.hub.state["approve"] = {"name": "tablet"}
        self.assertTrue(self.post({"action": "approve"})["ok"])
        self.server.host.send.assert_called_once_with("approve")
        self.assertIsNone(self.hub.state["approve"])

    def test_cancelling_the_pin_dialog_clears_it_and_tells_the_host(self):
        self.hub.state["pair"] = {"name": "tablet", "pin": "012345"}
        channel = self.hub.subscribe()
        self.assertTrue(self.post({"action": "deny"})["ok"])
        self.server.host.send.assert_called_once_with("deny")
        self.assertIsNone(self.hub.state["pair"])
        messages = []
        while not channel.empty():
            messages.append(channel.get_nowait())
        self.assertIn({"type": "event", "event": {"event": "pair_done", "ok": False}}, messages)

    def test_the_hub_drops_a_window_that_stopped_reading(self):
        channel = self.hub.subscribe()
        for _ in range(ui.Hub().subscribe().maxsize + 10):
            self.hub.publish({"type": "log", "line": "x"})
        self.assertNotIn(channel, self.hub.listeners)

    def test_the_driver_install_runs_python_itself_with_no_shell(self):
        """cmd /c strips the outer quotes of a command that starts with one, which
        mangled the script path and the redirect, so nothing ran at all."""
        hub = ui.Hub()
        with patch("ctypes.windll") as api, \
                patch.object(ui, "_follow_setup"), \
                patch.object(ui, "SETUP_LOG", str(Path(tempfile.mkdtemp()) / "setup.log")):
            api.shell32.ShellExecuteW.return_value = 42
            ui.setup_display(hub, "2944x1840")
            verb, exe, arguments = api.shell32.ShellExecuteW.call_args[0][1:4]
        self.assertEqual(verb, "runas")
        self.assertEqual(exe, sys.executable)
        self.assertNotIn("cmd", exe.lower())
        self.assertNotIn("/c", arguments)
        self.assertNotIn(">", arguments)          # no shell redirect to mangle
        self.assertIn('--log "', arguments)       # the elevated copy logs for itself
        self.assertIn("--panel 2944x1840", arguments)
        self.assertIn(f'"{os.path.join(ui.HERE, "extendx_windows.py")}"', arguments)
        self.assertEqual(hub.state["setup"], "running")

    def test_a_refused_administrator_prompt_is_reported_not_silent(self):
        hub = ui.Hub()
        with patch("ctypes.windll") as api, patch.object(ui, "_follow_setup"):
            api.shell32.ShellExecuteW.return_value = 5   # SE_ERR_ACCESSDENIED
            ui.setup_display(hub, "")
        self.assertEqual(hub.state["setup"], "refused")
        self.assertTrue(any("refused" in line for line in hub.log))

    def test_setup_progress_goes_to_the_log_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = str(Path(folder) / "progress.log")
        stdout, stderr = sys.stdout, sys.stderr
        try:
            stream = setup.tee(path)
            print("hello from setup")
            stream.flush()
        finally:
            sys.stdout, sys.stderr = stdout, stderr
        self.assertIn("hello from setup", Path(path).read_text(encoding="utf-8"))

    def test_host_arguments_follow_the_settings(self):
        hub = ui.Hub()
        host = ui.Host(hub)
        with patch.object(ui.subprocess, "Popen") as spawn:
            spawn.return_value = Mock(poll=Mock(return_value=None), stdout=[], stderr=[])
            host.start({**ui.DEFAULTS, "touch": True, "fps": 90,
                        "encoder": "auto", "display": "DISPLAY2"})
        command = spawn.call_args[0][0]
        self.assertIn("--events", command)
        self.assertIn("--allow-input", command)
        # The device picks Extend or Mirror; the window never takes that away.
        self.assertNotIn("--no-extend", command)
        self.assertNotIn("extend", ui.DEFAULTS)
        self.assertEqual(command[command.index("--fps") + 1], "90")
        self.assertEqual(command[command.index("--display") + 1], "DISPLAY2")


    def test_changing_touch_while_sharing_restarts_so_it_takes_effect(self):
        # The device only learns that touch is allowed when it connects.
        self.server.host = Mock(running=Mock(return_value=True))
        restarted = threading.Event()
        self.server.host.restart.side_effect = lambda settings: restarted.set()
        self.post({"action": "setting", "name": "touch", "value": True})
        self.assertTrue(restarted.wait(5))
        self.assertIs(self.server.host.restart.call_args[0][0]["touch"], True)
        # Not for a setting the host never reads.
        self.server.host.restart.reset_mock()
        self.post({"action": "setting", "name": "panel", "value": "2944x1840"})
        self.server.host.restart.assert_not_called()

    def test_the_devices_size_is_learned_once_from_its_first_connection(self):
        settings = dict(ui.DEFAULTS)
        host = ui.Host(self.hub, settings)
        process = Mock()
        line = json.dumps({"event": "connecting", "name": "tablet", "panel": "2944x1840"})
        host._events(process, [line + "\n"])
        self.assertEqual(settings["panel"], "2944x1840")
        self.assertEqual(ui.load_settings()["panel"], "2944x1840")
        host._events(process, [line.replace("2944x1840", "1920x1200") + "\n"])
        self.assertEqual(settings["panel"], "2944x1840")   # a size the user typed wins

    def test_a_finished_setup_restarts_sharing_so_extend_is_offered(self):
        log = Path(tempfile.mkdtemp()) / "setup.log"
        self.addCleanup(shutil.rmtree, log.parent, ignore_errors=True)
        log.write_text("Turning it on.\nReady: ExtendX can extend onto Virtual Display\n",
                       encoding="utf-8")
        done = Mock()
        with patch.object(ui, "SETUP_LOG", str(log)):
            ui._follow_setup(self.hub, done, limit=5)
        done.assert_called_once()
        log.write_text("Virtual Display Driver is installed but its monitor has not come up "
                       "yet. Restart Windows once, then start sharing again.\n", encoding="utf-8")
        done.reset_mock()
        with patch.object(ui, "SETUP_LOG", str(log)):
            ui._follow_setup(self.hub, done, limit=5)   # stops at once, without a restart
        done.assert_not_called()
        self.assertEqual(self.hub.state["setup"], "done")

    def test_the_start_menu_shortcut_has_the_icon_and_no_console(self):
        self.assertTrue(os.path.isfile(ui.WINDOWS_ICON))
        with open(ui.WINDOWS_ICON, "rb") as icon:
            self.assertEqual(icon.read(4), b"\0\0\1\0")
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        link = folder / "ExtendX.lnk"
        self.assertTrue(ui.add_to_start_menu(str(link)))
        self.assertFalse(ui.add_to_start_menu(str(link)))        # left alone once there
        read = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:X_LINK); "
             "$s.TargetPath; $s.IconLocation"],
            env=dict(os.environ, X_LINK=str(link)), capture_output=True, text=True, timeout=30)
        target, icon = read.stdout.split("\n")[:2]
        self.assertEqual(os.path.basename(target).lower(), os.path.basename(ui.WINDOWED_PYTHON).lower())
        self.assertTrue(icon.lower().startswith(ui.WINDOWS_ICON.lower()))

    def test_fit_to_device_adds_the_size_the_device_asks_for(self):
        self.server.settings["panel"] = "2560x1600"
        with patch.object(ui, "setup_display") as setup_display:
            self.hub.state["stream"] = {"mode": "extend", "exact": False, "panel": "2048x1280"}
            self.post({"action": "setup"})
            self.hub.state["stream"] = {"mode": "extend", "exact": False, "panel": "1; evil"}
            self.post({"action": "setup"})
            self.hub.state["stream"] = None
            self.post({"action": "setup"})
        sizes = [call.args[1] for call in setup_display.call_args_list]
        self.assertEqual(sizes, ["2048x1280", "2560x1600", "2560x1600"])

    def test_a_second_launch_shows_the_first_window_instead(self):
        with patch.object(ui, "claim_instance", return_value=False), \
                patch.object(ui, "reach_running", return_value=True), \
                patch.object(ui, "ThreadingHTTPServer") as server:
            ui.main()
        server.assert_not_called()

    def test_a_stale_instance_file_does_not_stop_a_new_window(self):
        store = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, store, ignore_errors=True)
        with socket.socket() as spare:
            spare.bind(("127.0.0.1", 0))
            port = spare.getsockname()[1]          # free once this block ends
        (store / "window.json").write_text(json.dumps({"port": port, "token": "t", "pid": 1}))
        with patch.object(ui, "INSTANCE", str(store / "window.json")), \
                patch.object(ui, "focus_window", return_value=False), \
                patch.object(ui, "open_window") as opened:
            self.assertFalse(ui.reach_running())
        opened.assert_not_called()
        with patch.object(ui, "MUTEX", f"Local\\ExtendXTest{os.getpid()}"):
            self.assertTrue(ui.claim_instance())    # only this test process holds it
            self.assertFalse(ui.claim_instance())


class PairingWindowTests(unittest.TestCase):
    """The PIN arrives after approval and must survive a window reconnect."""

    def setUp(self):
        self.hub = ui.Hub()
        self.host = ui.Host(self.hub)
        self.process = Mock(poll=Mock(return_value=None), wait=Mock(return_value=0))
        self.host.process = self.process
        self.request = {"event": "pair_request", "name": "tablet", "address": "127.0.0.1",
                        "pin": "012345", "device_id": "test"}

    def receive(self, message):
        self.host._events(self.process, [json.dumps(message) + "\n"])

    def test_pin_is_delivered_live_and_restored_when_the_window_reconnects(self):
        self.receive({"event": "approve_request", "name": "tablet", "access": "view"})
        channel = self.hub.subscribe()
        self.receive(self.request)
        self.assertEqual(channel.get_nowait(), {"type": "event", "event": self.request})
        snapshot = self.hub.snapshot(ui.DEFAULTS)
        self.assertEqual(snapshot["state"]["pair"], self.request)
        self.assertIsNone(snapshot["state"]["approve"])

    def test_finished_pairing_and_disconnects_remove_the_pin(self):
        for done in ({"event": "pair_done", "ok": True},
                     {"event": "pair_done", "ok": False, "message": "timed out"},
                     {"event": "connecting"}, {"event": "disconnected"}):
            with self.subTest(event=done):
                self.receive(self.request)
                self.receive(done)
                self.assertIsNone(self.hub.snapshot(ui.DEFAULTS)["state"]["pair"])

    def test_stopping_or_exiting_the_host_removes_the_pin(self):
        for action in (lambda: self.host.stop(), lambda: self.host._wait(self.process)):
            with self.subTest(action=action):
                self.host.process = self.process
                self.receive(self.request)
                action()
                self.assertIsNone(self.hub.state["pair"])

    def test_deny_closes_a_session_waiting_for_pin_without_disconnecting_a_paired_device(self):
        for pending in (Mock(), None):
            with self.subTest(pending=pending), \
                    patch.object(windows.sys, "stdin", io.StringIO("deny\n")), \
                    patch.object(windows, "answer_approval") as approval, \
                    patch.object(protocol, "_pairing_session", pending), \
                    patch.object(windows.os, "_exit", side_effect=SystemExit):
                connected = Mock()
                with self.assertRaises(SystemExit):
                    windows._commands(lambda: connected)
                approval.assert_called_once_with(False)
                if pending is not None:
                    pending.close.assert_called_once_with()
                connected.close.assert_not_called()


class SetupTests(unittest.TestCase):
    """The driver install, without installing anything."""

    SETTINGS = """<?xml version='1.0' encoding='utf-8'?>
<vdd_settings>
    <resolutions>
        <resolution>
            <width>1920</width>
            <height>1080</height>
            <refresh_rate>60</refresh_rate>
        </resolution>
    </resolutions>
</vdd_settings>
"""

    def settings(self, text=None):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = Path(folder) / "vdd_settings.xml"
        path.write_text(self.SETTINGS if text is None else text, encoding="utf-8")
        self.enterContext(patch.dict(setup.DRIVER, {"settings": str(path)}))
        return path

    def test_panel_sizes_are_read_strictly(self):
        self.assertEqual(setup.parse_panel("2944x1840"), (2944, 1840))
        self.assertEqual(setup.parse_panel(" 2944 X 1840 "), (2944, 1840))
        for bad in ("", "1920", "1920x1080x60", "19x10", "99999x1080", "1920x1080; echo hi"):
            with self.assertRaises(setup.Refused):
                setup.parse_panel(bad)

    def test_the_devices_exact_size_is_offered_in_both_orientations(self):
        # A tablet held upright asks for a portrait display, so add both.
        path = self.settings()
        setup.add_resolution((2944, 1840), 60, None, False)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("</resolution>"), 3)
        self.assertIn("<width>2944</width>", text)
        self.assertIn("<width>1840</width>", text)
        self.assertTrue(text.rstrip().endswith("</vdd_settings>"))

    def test_a_size_already_listed_is_left_alone(self):
        path = self.settings()
        setup.add_resolution((1920, 1080), 60, None, False)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("<width>1920</width>"), 1)   # landscape was there
        self.assertEqual(text.count("<width>1080</width>"), 1)   # portrait was added
        before = text
        setup.add_resolution((1920, 1080), 60, None, False)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_sizes_are_matched_as_whole_entries(self):
        # 2944x1600 and 1920x1840 together must not pass for 2944x1840.
        self.settings(self.SETTINGS.replace("1920", "2944").replace("1080", "1600"))
        path = Path(setup.DRIVER["settings"])
        setup.add_resolution((2944, 1840), 60, None, False)
        self.assertIn("<height>1840</height>", path.read_text(encoding="utf-8"))

    def test_a_dry_run_writes_nothing(self):
        path = self.settings()
        before = path.read_text(encoding="utf-8")
        setup.add_resolution((2944, 1840), 60, None, True)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_settings_without_a_resolution_list_are_refused(self):
        self.settings("<vdd_settings></vdd_settings>")
        with self.assertRaises(setup.Refused):
            setup.add_resolution((2944, 1840), 60, None, False)

    def test_a_package_signed_by_anyone_else_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for name in (setup.DRIVER["inf"], setup.DRIVER["catalog"], "MttVDD.dll"):
            (Path(folder) / name).write_text("x", encoding="utf-8")
        valid = {"status": "Valid", "subject": "CN=Someone Else",
                 "thumbprint": "0" * 40}
        with patch.object(setup, "signature", return_value=valid):
            with self.assertRaises(setup.Refused) as refused:
                setup.check_package(folder)
        self.assertIn("not the publisher ExtendX pinned", str(refused.exception))
        with patch.object(setup, "signature", return_value=dict(valid, status="HashMismatch")):
            with self.assertRaises(setup.Refused):
                setup.check_package(folder)
        # The real thumbprint passes.
        good = dict(valid, thumbprint=setup.DRIVER["thumbprint"].lower())
        with patch.object(setup, "signature", return_value=good):
            setup.check_package(folder)

    def test_an_incomplete_package_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (Path(folder) / setup.DRIVER["inf"]).write_text("x", encoding="utf-8")
        with self.assertRaises(setup.Refused):
            setup.check_package(folder)

    def test_a_download_that_does_not_match_the_pin_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)

        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *rest): return False

        with patch.object(setup.urllib.request, "urlopen",
                          return_value=Response(b"x" * setup.DRIVER["size"])):
            with self.assertRaises(setup.Refused) as refused:
                setup.download(setup.DRIVER["url"], folder)
        self.assertIn("does not match the hash", str(refused.exception))
        with patch.object(setup.urllib.request, "urlopen", return_value=Response(b"short")):
            with self.assertRaises(setup.Refused) as refused:
                setup.download(setup.DRIVER["url"], folder)
        self.assertIn("bytes", str(refused.exception))

    def test_an_unsafe_path_in_the_package_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        archive = Path(folder) / "driver.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("../../evil.dll", "x")
        with self.assertRaises(setup.Refused):
            setup.unpack(str(archive), folder)

    def test_a_missing_settings_file_is_created_with_one_monitor(self):
        # Without it the driver loads and adds no monitor at all.
        package = Path(tempfile.mkdtemp())
        target = Path(tempfile.mkdtemp()) / "VirtualDisplayDriver" / "vdd_settings.xml"
        for folder in (package, target.parent.parent):
            self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (package / "vdd_settings.xml").write_text(
            self.SETTINGS.replace("<resolutions>", "<monitors><count>0</count></monitors>"
                                  "<resolutions>"), encoding="utf-8")
        with patch.dict(setup.DRIVER, {"settings": str(target)}):
            setup.ensure_settings(str(package), None, 60, True)
            self.assertFalse(target.exists())                     # dry run
            setup.ensure_settings(str(package), (2944, 1840), 60, False)
        text = target.read_text(encoding="utf-8")
        self.assertIn("<count>1</count>", text)
        self.assertIn("<width>2944</width>", text)

    def test_turning_on_an_installed_driver_does_not_install_it_again(self):
        off = fake_display(r"\\.\DISPLAY12", 0, 0, device_id=r"ROOT\MTTVDD", flags=0)
        args = SimpleNamespace(log=None, panel="2944x1840", reinstall=False, dry_run=False,
                               yes=True, driver_zip="driver.zip", refresh=60)
        self.settings()             # the settings file is there, so nothing is downloaded
        with patch.object(setup, "installed", return_value=[off]), \
                patch.object(display, "extendable", return_value=[]), \
                patch.object(display, "standby", return_value=False), \
                patch.object(setup, "fetch") as fetch, \
                patch.object(setup, "admin", return_value=True), \
                patch.object(setup, "unpack", return_value="pkg"), \
                patch.object(setup, "check_package"), \
                patch.object(setup, "create_device_node") as create, \
                patch.object(setup, "install_driver") as install, \
                patch.object(setup, "ensure_settings") as settings, \
                patch.object(setup, "restart_device") as restart, \
                patch.object(setup, "report"):
            setup.run(args)
        create.assert_not_called()
        install.assert_not_called()
        settings.assert_called_once_with(None, (2944, 1840), 60, False)
        restart.assert_called_once_with(False)
        fetch.assert_not_called()

    def test_a_driver_that_is_ready_needs_no_administrator_and_no_download(self):
        off = fake_display(r"\\.\DISPLAY20", 0, 0, device_id=r"ROOT\MTTVDD", flags=0)
        args = SimpleNamespace(log=None, panel=None, reinstall=False, dry_run=False,
                               yes=True, driver_zip=None, refresh=60)
        with patch.object(setup, "installed", return_value=[off]), \
                patch.object(display, "extendable", return_value=[]), \
                patch.object(display, "standby", return_value=True), \
                patch.object(setup, "admin", return_value=False), \
                patch.object(setup, "fetch") as fetch, \
                patch.object(setup, "report") as report:
            setup.run(args)
        fetch.assert_not_called()
        report.assert_called_once()

    def test_a_kept_package_is_checked_again_and_used_offline(self):
        cache = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, cache, ignore_errors=True)
        kept = cache / f"vdd-{setup.DRIVER['version']}.zip"
        kept.write_bytes(b"x" * 10)
        with patch.object(setup, "CACHE", str(cache)), \
                patch.object(setup, "download", return_value="fresh.zip") as download:
            # It no longer matches the pin, so it is thrown away and fetched again.
            self.assertEqual(setup.fetch(str(cache)), "fresh.zip")
            download.assert_called_once()
            self.assertFalse(kept.exists())
            kept.write_bytes(b"ok")
            with patch.object(setup, "verify", return_value=str(kept)):
                download.reset_mock()
                self.assertEqual(setup.fetch(str(cache)), str(kept))
                download.assert_not_called()

    def test_no_internet_is_a_plain_message_not_a_traceback(self):
        failure = setup.urllib.error.URLError(TimeoutError("timed out"))
        with patch.object(setup.urllib.request, "urlopen", side_effect=failure):
            with self.assertRaises(setup.Refused) as refused:
                setup.download("https://example.invalid/driver.zip", tempfile.gettempdir())
        self.assertIn("internet connection", str(refused.exception))

    def test_a_reinstall_reuses_the_drivers_device(self):
        args = SimpleNamespace(log=None, panel=None, reinstall=True, dry_run=False,
                               yes=True, driver_zip="driver.zip", refresh=60)
        self.settings()
        with patch.object(setup, "installed", return_value=[]), \
                patch.object(display, "standby", return_value=False), \
                patch.object(setup, "admin", return_value=True), \
                patch.object(setup, "unpack", return_value="pkg"), \
                patch.object(setup, "check_package"), \
                patch.object(setup, "trust_publisher"), \
                patch.object(setup, "device_nodes", return_value=[r"ROOT\DISPLAY\0001"]), \
                patch.object(setup, "create_device_node") as create, \
                patch.object(setup, "install_driver") as install, \
                patch.object(setup, "ensure_settings"), patch.object(setup, "restart_device"), \
                patch.object(setup, "report"):
            setup.run(args)
        create.assert_not_called()                  # a second device would be a second monitor
        install.assert_called_once_with("pkg", False)

    def test_common_tablet_sizes_are_offered_so_the_screen_is_filled(self):
        # The driver's own list is all 16:9; a 16:10 tablet would get bars.
        path = self.settings()
        self.assertTrue(setup.ensure_settings(None, (2560, 1600), 60, False))
        text = path.read_text(encoding="utf-8")
        for w, h in setup.COMMON_PANELS:
            self.assertIn(f"<width>{w}</width>\n            <height>{h}</height>", text)
            self.assertIn(f"<width>{h}</width>\n            <height>{w}</height>", text)
        self.assertEqual(text.count("<width>2560</width>\n            <height>1600</height>"), 1)
        self.assertFalse(setup.ensure_settings(None, (2560, 1600), 60, False))

    def test_the_driver_is_not_restarted_when_nothing_changed(self):
        on = fake_display(r"\\.\DISPLAY20", 2560, 1600, device_id=r"ROOT\MTTVDD",
                          flags=display.ATTACHED)
        args = SimpleNamespace(log=None, panel="2560x1600", reinstall=False, dry_run=False,
                               yes=True, driver_zip=None, refresh=60)
        self.settings()
        with patch.object(setup, "installed", return_value=[on]), \
                patch.object(display, "extendable", return_value=[on]), \
                patch.object(setup, "admin", return_value=True), \
                patch.object(setup, "ensure_settings", return_value=False), \
                patch.object(setup, "restart_device") as restart, \
                patch.object(setup, "report"):
            setup.run(args)
        restart.assert_not_called()

    def test_restarting_a_driver_with_no_device_says_so(self):
        with patch.object(setup, "device_nodes", return_value=[]):
            with self.assertRaises(setup.Refused):
                setup.restart_device(False)
        with patch.object(setup, "device_nodes", return_value=[r"ROOT\DISPLAY\0001"]), \
                patch.object(setup.subprocess, "run",
                             return_value=Mock(returncode=0, stdout="")) as ran:
            setup.restart_device(False)
        self.assertEqual(ran.call_args[0][0], ["pnputil", "/restart-device", r"ROOT\DISPLAY\0001"])

    def test_only_a_driver_made_for_the_job_counts_as_installed(self):
        made_for_it = fake_display(r"\\.\DISPLAY5", 0, 0, flags=0, device_id=r"Root\MTTVDD")
        other = fake_display(device_id="VID_DATRONICSOFT_PID_SPACEDESK_VIRTUAL_DISPLAY_0003")
        with patch.object(display, "displays", return_value=[other, made_for_it]):
            self.assertEqual(setup.installed(), [made_for_it])


class SessionTests(unittest.TestCase):
    def setUp(self):
        for setting in ("HOST_ID_FILE", "TRUSTED_FILE"):
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
                self.enterContext(patch.object(protocol, setting, tmp.name))
        self.enterContext(patch.object(windows, "mirror_target", return_value=fake_display()))
        self.enterContext(patch.object(display, "dxgi_outputs", return_value={}))
        self.enterContext(patch.object(display, "standby", return_value=False))
        self.turn_on = self.enterContext(patch.object(display, "turn_on", return_value=None))
        self.turn_off = self.enterContext(patch.object(display, "turn_off", return_value=True))
        self.enterContext(patch.object(windows, "desktop_input", video_pattern))
        self.approval = self.enterContext(patch.object(windows.WindowsSession, "_approve_pairing"))
        self.enterContext(patch.object(windows, "refresh_rate", return_value=144))
        self.args = SimpleNamespace(ffmpeg=imageio_ffmpeg.get_ffmpeg_exe(), fps=30,
                                    allow_input=False, capture="gdi", encoder="x264",
                                    display="auto", extend=False)

    def connect(self, key=None, *, usb=False, overlay=False):
        server, self.client = socket.socketpair()
        self.client.settimeout(12)
        self.session = windows.WindowsSession(server, ("127.0.0.1", 0), self.args, usb)
        self.worker = threading.Thread(target=self.session.run, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join, 3)
        self.addCleanup(self.client.close)
        reader = self.client.makefile("rb", buffering=0)
        self.addCleanup(reader.close)

        def send(obj):
            self.client.sendall(json.dumps(obj).encode() + b"\n")

        private = ec.generate_private_key(ec.SECP256R1())
        public = private.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
        commit = hashlib.sha256(public).hexdigest()
        send({"auth": True, "enc": 2, "device_id": "test", "commit": commit, "codecs": ["h264"], "cursor": overlay,
              "mode": "extend", "width": 800, "height": 600, "acks": True, "heartbeat": True, "fps": 20})
        greeting = json.loads(reader.readline())
        self.assertEqual(greeting["known"], key is not None)
        self.assertFalse(greeting["open"])
        peer = base64.b64decode(greeting["pub"])
        secret = private.exchange(ec.ECDH(), serialization.load_der_public_key(peer))
        transcript = protocol.transcript("test", greeting["host_id"], greeting["nonce"], commit, peer, public)
        reply = {"pub": base64.b64encode(public).decode()}
        if key:
            reply["proof"] = protocol.auth_proof(key, transcript)
        send(reply)
        answer = json.loads(reader.readline())
        if "error" in answer:
            return answer
        if key is None:
            self.assertEqual(answer["auth"], "pin")
            send({"confirm": protocol.pair_confirm(secret, transcript)})
            self.assertEqual(json.loads(reader.readline())["auth"], "paired")
            key = protocol.new_pairing_key(secret, transcript)
        else:
            self.assertEqual(answer["auth"], "ok")
        self.pair_key = key
        rx, tx = protocol.session_keys(secret, key, transcript)
        self.stream = protocol.SecureSocket(self.client, tx, rx)
        return json.loads(self.stream.recv(4096))

    def control(self, kind, x=0, y=0):
        self.stream.sendall(struct.pack(">BBBff", kind, 0, 0, x, y))

    def frame(self):
        data = self.stream.recv(1 << 24)
        length, flags, pts = struct.unpack_from(">IBQ", data)
        self.assertEqual(len(data), 13 + length)
        self.control(3)
        return flags, data[13:]

    def disconnect(self):
        self.control(6)
        self.worker.join(5)
        self.assertFalse(self.worker.is_alive())
        self.assertIsNone(self.session.process)

    def offer_extend(self, mode=(640, 400, 60)):
        """Pretend a virtual display driver has a spare monitor to draw on."""
        self.args.extend = True
        spare = fake_display(r"\.\DISPLAY2", 1024, 768, device_id=r"Root\MTTVDD",
                             flags=display.ATTACHED, x=640)
        self.enterContext(patch.object(display, "extendable", return_value=[spare]))
        self.enterContext(patch.object(display, "best_mode", return_value=mode))
        self.enterContext(patch.object(
            display, "find", return_value=spare._replace(width=mode[0], height=mode[1],
                                                         refresh=mode[2])))
        self.set_mode = self.enterContext(patch.object(
            display, "set_mode",
            side_effect=lambda d, w, h, hz=60, position=None:
            d._replace(width=w, height=h, refresh=hz)))
        return spare

    def test_extending_resizes_the_display_instead_of_scaling_the_picture(self):
        spare = self.offer_extend()
        header = self.connect()
        self.assertEqual(header["mode"], "extend")
        self.assertEqual(header["modes"], ["extend", "mirror"])
        # The device asked for 800x600; it gets the display's real pixels, not a fit.
        self.assertEqual((header["width"], header["height"]), (640, 400))
        self.set_mode.assert_called_once_with(spare, 640, 400, 60)
        self.assertEqual(self.frame()[0], 1)

    def test_the_virtual_display_returns_to_its_own_size_on_disconnect(self):
        self.offer_extend()
        self.connect()
        self.frame()
        self.disconnect()
        self.assertEqual(self.set_mode.call_args_list[-1][0][1:], (1024, 768, 144))

    def test_without_a_virtual_display_the_device_is_only_offered_mirroring(self):
        self.args.extend = True
        with patch.object(display, "extendable", return_value=[]):
            header = self.connect()
        self.assertEqual(header["mode"], "mirror")
        self.assertEqual(header["modes"], ["mirror"])
        self.assertEqual((header["width"], header["height"]), (640, 360))

    def test_a_virtual_display_that_is_off_turns_on_for_extend_and_off_after(self):
        # Windows often leaves a new virtual monitor off, or makes it a copy of the
        # main screen. Extending gives it a screen of its own only while it is used.
        self.args.extend = True
        on = fake_display(r"\\.\DISPLAY20", 1920, 1080, device_id=r"Root\MttVDD",
                          flags=display.ATTACHED, x=1920)
        self.turn_on.return_value = on
        with patch.object(display, "standby", return_value=True), \
                patch.object(display, "extendable", return_value=[]), \
                patch.object(display, "best_mode", return_value=(1920, 1080, 60)), \
                patch.object(display, "find", return_value=on):
            header = self.connect()
            self.assertEqual(header["mode"], "extend")
            self.assertEqual(header["modes"], ["extend", "mirror"])
            self.turn_on.assert_called_once()
            self.disconnect()
        self.turn_off.assert_called_once_with(on)

    def test_no_extend_flag_keeps_the_host_on_the_real_screen(self):
        self.offer_extend()
        self.args.extend = False
        header = self.connect()
        self.assertEqual(header["mode"], "mirror")
        self.set_mode.assert_not_called()

    def test_declined_pairing_never_captures(self):
        self.approval.side_effect = RuntimeError("declined")
        self.assertEqual(self.connect()["error"], "declined")
        self.assertEqual(protocol.load_trusted(), {})
        self.assertIsNone(self.session.process)

    def test_encrypted_usb_video_decodes_with_the_same_client(self):
        self.assertEqual(self.connect(usb=True)["mode"], "mirror")
        video = b"".join(self.frame()[1] for _ in range(5))
        self.disconnect()
        result = subprocess.run([self.args.ffmpeg, "-v", "error", "-xerror", "-f", "h264", "-i", "pipe:0",
                                 "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1"],
                                input=video, capture_output=True, check=True, timeout=10)
        self.assertEqual(len(result.stdout), 5 * 640 * 360 * 3 // 2)

    def test_cursor_packets_coexist_with_encrypted_video(self):
        sprite = struct.pack(">iiii", 0, 0, 1, 1) + bytes([255] * 4)
        with patch.object(cursor.Cursor, "available", return_value=True), \
                patch.object(cursor, "cursor_state", return_value=(1, 42, 60)), \
                patch.object(cursor, "cursor_sprite", return_value=sprite):
            self.connect(usb=True, overlay=True)
            packets = {}
            for _ in range(20):
                data = self.stream.recv(1 << 24)
                size, flag, pts = struct.unpack_from(protocol.FRAME_HDR, data)
                self.assertEqual(len(data), size + 13)
                packets[flag] = data[13:]
                if flag in (0, protocol.FLAG_KEYFRAME):
                    self.control(protocol.MSG_ACK)
                if {protocol.FLAG_SPRITE, protocol.FLAG_CURSOR, protocol.FLAG_KEYFRAME} <= packets.keys():
                    break
            self.assertEqual(packets[protocol.FLAG_SPRITE], sprite)
            self.assertEqual(packets[protocol.FLAG_CURSOR], struct.pack(">iiB", 42, 60, 1))
            self.assertIn(protocol.FLAG_KEYFRAME, packets)
            self.disconnect()

    def test_encoder_failure_returns_an_encrypted_error(self):
        no_frames = video_pattern((640, 360), 20) + ["-frames:v", "0"]
        with patch.object(windows, "desktop_input", return_value=no_frames):
            result = self.connect()
        self.assertIn("Could not start screen capture", result["error"])
        self.worker.join(5)
        self.assertFalse(self.worker.is_alive())
        self.assertIsNone(self.session.process)

    def test_unavailable_gpu_falls_back_before_header(self):
        self.args.encoder = "auto"
        command = windows.encoder_command

        def simulate_unavailable_gpu(exe, source, size, fps, capture, encoder, usb, draw_mouse,
                                    origin, output_idx):
            if encoder != "x264":
                return [exe, "-version"]
            return command(exe, source, size, fps, capture, encoder, usb, draw_mouse,
                           origin, output_idx)

        with patch.object(windows, "encoder_command", simulate_unavailable_gpu):
            self.assertEqual(self.connect()["mode"], "mirror")
            self.assertEqual(self.session.backend, ("gdi", "x264"))
            self.assertEqual(self.frame()[0], 1)
            self.disconnect()

    def test_cpu_falls_back_to_gdi_without_trying_nvenc(self):
        self.args.capture = "auto"
        command = windows.encoder_command
        attempted = []

        def simulate_no_duplication(exe, source, size, fps, capture, encoder, usb, draw_mouse,
                                    origin, output_idx):
            attempted.append((capture, encoder))
            if capture == "d3d11":
                return [exe, "-version"]
            return command(exe, source, size, fps, capture, encoder, usb, draw_mouse,
                           origin, output_idx)

        # Duplication is only attempted once the display is known to DXGI adapter 0.
        with patch.object(display, "dxgi_outputs", return_value={fake_display().name: (0, 0)}), \
                patch.object(windows, "encoder_command", simulate_no_duplication):
            self.assertEqual(self.connect()["mode"], "mirror")
            self.assertEqual(attempted, [("d3d11", "x264"), ("gdi", "x264")])
            self.assertEqual(self.frame()[0], 1)
            self.disconnect()

    def test_encrypted_mirror_resize_and_reconnect(self):
        header = self.connect()
        self.assertEqual((header["mode"], header["modes"]), ("mirror", ["mirror"]))
        self.assertFalse(header["touch"])
        self.assertEqual((header["width"], header["height"]), (640, 360))
        flags, frame = self.frame()
        self.assertEqual(flags, 1)
        self.assertIn(b"\x00\x00\x01\x67", frame)  # SPS for a new MediaCodec decoder
        self.control(5, 15)
        self.control(4, 320, 200)
        for _ in range(30):
            flags, data = self.frame()
            if flags == 2:
                break
        self.assertEqual(flags, 2)
        self.assertEqual(json.loads(data), {"codec": "h264", "width": 320, "height": 180})
        self.assertEqual(self.session.fps, 15)
        flags, frame = self.frame()
        self.assertEqual(flags, 1)
        self.disconnect()

        # Decode the first frame after resize with an entirely fresh decoder.
        result = subprocess.run([self.args.ffmpeg, "-v", "error", "-f", "h264", "-i", "pipe:0",
                                 "-frames:v", "1", "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1"],
                                input=frame, capture_output=True, check=True, timeout=10)
        self.assertEqual(len(result.stdout), 320 * 180 * 3 // 2)
        self.assertEqual(self.connect(self.pair_key)["mode"], "mirror")
        self.approval.assert_called_once()
        self.assertEqual(self.frame()[0], 1)
        self.disconnect()
