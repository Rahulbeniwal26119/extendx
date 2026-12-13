#!/usr/bin/python3
"""ExtendX viewer — shows an Android device's screen in a window, and sends the mouse and
keyboard back to it. Started by extendx_host.py, one per device shown here.

  stdin  (from the host): u8 type, u32 length (little-endian), payload
           1 video  u8 keyframe, u64 pts_us, H.264 access unit (Annex B)
           2 config JSON {"codec", "width", "height"}: the picture's size (it turns with the device)
           3 audio  raw PCM, s16le 48 kHz stereo
           4 info   JSON {"control", "typing", "sound", "screen" (on), "dim", "paused": bool}
                    paused: the device locked and Android stopped the capture; it carries on
                    (a new config, then video) once it's unlocked
         End of input: the device went away; the window closes.
  stdout (to the host): 11-byte messages for the device, ">BBBff" type, action, slot, x, y
         (the host's INPUT_FMT). Type 6 (bye) means the window was closed.

Mouse: the left button touches (tap, drag, long press), the right button is Back, the
middle button is Home, the wheel scrolls. Typing goes to the text field in focus.
Full screen (F11) shows only the device's screen: no title bar, and the pointer hides when
it rests.
"""
import argparse
import json
import struct
import sys
import threading

import gi

gi.require_version("Gst", "1.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gst, Gtk  # noqa: E402

VIEW_VIDEO, VIEW_CONFIG, VIEW_AUDIO, VIEW_INFO = 1, 2, 3, 4
MSG_TOUCH, MSG_KEYFRAME, MSG_BYE, MSG_KEY, MSG_AUDIO = 1, 2, 6, 11, 12
MSG_SCROLL, MSG_NAV, MSG_TEXT, MSG_DIM = 14, 15, 16, 17
TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP = 0, 1, 2
NAV_BACK, NAV_HOME, NAV_RECENTS, NAV_NOTIFICATIONS, NAV_QUICK_SETTINGS, NAV_POWER, NAV_LOCK = range(1, 8)
MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_META = 1, 2, 4, 8

# Keys the device knows by name (X keysyms; Gdk keyvals are the same numbers).
SPECIAL_KEYS = {
    Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_BackSpace, Gdk.KEY_Delete, Gdk.KEY_KP_Delete,
    Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Escape, Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up,
    Gdk.KEY_Down, Gdk.KEY_Home, Gdk.KEY_End, Gdk.KEY_Page_Up, Gdk.KEY_Page_Down,
    Gdk.KEY_KP_Left, Gdk.KEY_KP_Right, Gdk.KEY_KP_Up, Gdk.KEY_KP_Down,
}
# Hardware decoders first: a phone's screen is mostly still, and they cost the least. NVDEC
# keeps an NVIDIA GPU awake, so the CPU decoder comes before it.
DECODERS = ["vah264dec", "vah264lpdec", "avdec_h264", "nvh264dec", "openh264dec"]
CURSOR_IDLE_S = 2   # in full screen, the pointer hides after resting this long
WHEEL_PIXELS = 40   # a touchpad's scroll, in pixels, that counts as one wheel step
# GTK 4.20+ takes the decoder's NV12 pictures as they are and converts them on the GPU: no
# conversion on the CPU, and under half the bytes to copy (a tablet's screen is ~5 Mpixels).
NV12 = getattr(Gdk.MemoryFormat, "G8_B8R8_420", None) if hasattr(Gdk, "MemoryTextureBuilder") else None
# GStreamer colorimetry names -> (CICP matrix, full range)
MATRIX = {"bt709": 1, "bt601": 6, "smpte240m": 7, "bt2020": 9, "bt2100-pq": 9, "bt2100-hlg": 9, "srgb": 1}


def _set(el, **props):
    for k, v in props.items():
        k = k.replace("_", "-")
        if el.find_property(k) is None:
            continue
        if isinstance(v, str):
            Gst.util_set_object_arg(el, k, v)
        else:
            el.set_property(k, v)


class Viewer(Adw.Application):
    def __init__(self, name):
        super().__init__(application_id="com.extendx.ExtendX.Viewer",
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.device = name
        self.out = sys.stdout.buffer
        self.out_lock = threading.Lock()
        self.video = None            # pipeline
        self.src = None              # its appsrc
        self.decoders = [d for d in DECODERS if Gst.ElementFactory.find(d)]
        self.decoder = 0             # which one is in use (they are tried in turn)
        self.paintable_sink = Gst.ElementFactory.find("gtk4paintablesink") is not None
        self.size = (0, 0)           # the picture's size, in the device's pixels
        self.audio = None
        self.audio_src = None
        self.sound = True
        self.shown_first = False
        self.need_key = True
        self.latest = None           # newest decoded picture (fallback renderer)
        self.latest_pending = False
        self.latest_lock = threading.Lock()
        self.frames_shown = 0
        self.dragging = False
        self.pointer = None          # where the pointer is over the picture (widget pixels)
        self.scroll_acc = [0.0, 0.0]
        self.closing = False
        self.win = None
        self.control = False         # the device takes the mouse and keyboard
        self.screen_on = True        # the device's own screen
        self.paused = False          # the device locked: no picture until it's unlocked
        self.last_motion = 0.0       # when the pointer last moved (monotonic seconds)
        self.cursor_hidden = False
        self.cursor_timer = 0
        self.hint_timer = 0

    # --- window
    def do_activate(self):
        if self.win is not None:
            self.win.present()
            return
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        win = self.win = Adw.ApplicationWindow(application=self, title=self.device)
        win.set_default_size(420, 820)
        win.set_icon_name("extendx")
        win.connect("close-request", self.on_close_request)

        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=self.device, subtitle="Connecting…")
        header.set_title_widget(self.title)
        for icon, tip, nav in (("go-previous-symbolic", "Back (right click)", NAV_BACK),
                               ("go-home-symbolic", "Home (middle click)", NAV_HOME),
                               ("view-app-grid-symbolic", "Recent apps", NAV_RECENTS)):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip)
            b.connect("clicked", lambda _b, n=nav: self.send(MSG_NAV, n))
            header.pack_start(b)

        menu = Gio.Menu()
        for label, action in (("Notifications", "notifications"), ("Quick Settings", "quick"),
                              ("Power Menu", "power"), ("Lock Screen", "lock")):
            menu.append(label, f"app.{action}")
        menu.append("Darken the Device's Screen", "app.dim")
        menu.append("Full Screen", "app.fullscreen")
        for action, nav in (("notifications", NAV_NOTIFICATIONS), ("quick", NAV_QUICK_SETTINGS),
                            ("power", NAV_POWER), ("lock", NAV_LOCK)):
            a = Gio.SimpleAction.new(action, None)
            a.connect("activate", lambda *_a, n=nav: self.send(MSG_NAV, n))
            self.add_action(a)
        fs = Gio.SimpleAction.new("fullscreen", None)
        fs.connect("activate", lambda *_: win.unfullscreen() if win.is_fullscreen() else win.fullscreen())
        self.add_action(fs)
        self.set_accels_for_action("app.fullscreen", ["F11"])
        # Turn the device's own screen down while it's shown here (it keeps sending a bright
        # picture). Android doesn't let an app turn the screen off and still capture it.
        self.dim = Gio.SimpleAction.new_stateful("dim", None, GLib.Variant.new_boolean(False))
        self.dim.set_enabled(False)          # until the device says control is on
        self.dim.connect("change-state", self.on_dim)
        self.add_action(self.dim)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="More"))
        self.sound_button = Gtk.ToggleButton(icon_name="audio-volume-high-symbolic", active=True,
                                             tooltip_text="Play the device's sound here")
        self.sound_button.connect("toggled", self.on_sound_toggled)
        header.pack_end(self.sound_button)

        self.banner = Adw.Banner(title="View only. To use your mouse and keyboard here, turn on "
                                       "ExtendX in the device's Accessibility settings.")
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                   hexpand=True, vexpand=True, focusable=True)
        self.waiting = Adw.StatusPage(icon_name="phone-symbolic", title=f"Waiting for {self.device}…",
                                      description="Allow sharing the screen on the device.")
        self.screen_off = Adw.StatusPage(
            icon_name="system-shutdown-symbolic", title="The device's screen is off",
            description="Turn it on to see it here. To save power while it's shown here, choose "
                        "Darken the Device's Screen in the menu instead.", visible=False)
        self.screen_off.add_css_class("screen-off")
        # In full screen, a short note on how to leave it.
        self.hint = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                 transition_duration=250, halign=Gtk.Align.CENTER,
                                 valign=Gtk.Align.START, margin_top=28, can_target=False,
                                 child=Gtk.Label(label="Press F11 to leave full screen",
                                                 css_classes=["osd", "hint"]))
        overlay = Gtk.Overlay(child=self.picture)
        overlay.add_overlay(self.waiting)
        overlay.add_overlay(self.screen_off)
        overlay.add_overlay(self.hint)
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.append(self.banner)
        frame.append(overlay)
        frame.add_css_class("viewer")
        css = Gtk.CssProvider()
        css.load_from_string(".viewer, .viewer picture { background: black; }"
                             ".viewer .screen-off { background: rgba(0, 0, 0, 0.75); }"
                             ".viewer .hint { padding: 10px 20px; border-radius: 999px; }")
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.view = Adw.ToolbarView(content=frame)
        self.view.add_top_bar(header)
        win.set_content(self.view)
        win.connect("notify::fullscreened", self.on_fullscreen)

        drag = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        drag.connect("drag-begin", self.on_drag_begin)
        drag.connect("drag-update", self.on_drag_update)
        drag.connect("drag-end", self.on_drag_end)
        self.picture.add_controller(drag)
        click = Gtk.GestureClick(button=0)
        click.connect("pressed", self.on_click)
        self.picture.add_controller(click)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self.on_motion)
        motion.connect("leave", lambda _c: setattr(self, "pointer", None))
        self.picture.add_controller(motion)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self.on_scroll)
        self.picture.add_controller(scroll)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        win.add_controller(keys)

        win.present()
        self.picture.grab_focus()
        threading.Thread(target=self.read_host, daemon=True).start()

    # --- full screen: only the device's screen
    def on_fullscreen(self, win, _pspec):
        full = win.is_fullscreen()
        self.view.set_reveal_top_bars(not full)
        self.banner.set_visible(not full)
        if self.hint_timer:
            GLib.source_remove(self.hint_timer)
            self.hint_timer = 0
        self.hint.set_reveal_child(full)
        if full:
            self.hint_timer = GLib.timeout_add(2500, self._hide_hint)
            self.last_motion = GLib.get_monotonic_time() / 1e6
            if not self.cursor_timer:
                self.cursor_timer = GLib.timeout_add(500, self._idle_cursor)
        else:
            if self.cursor_timer:
                GLib.source_remove(self.cursor_timer)
                self.cursor_timer = 0
            self.show_cursor()
        self.picture.grab_focus()

    def _hide_hint(self):
        self.hint_timer = 0
        self.hint.set_reveal_child(False)
        return False

    def on_motion(self, _ctrl, x, y):
        if self.pointer is not None and abs(self.pointer[0] - x) < 1 and abs(self.pointer[1] - y) < 1:
            return                     # not a real move (the pointer changed shape, say)
        self.pointer = (x, y)
        self.last_motion = GLib.get_monotonic_time() / 1e6
        self.show_cursor()

    def show_cursor(self):
        if self.cursor_hidden:
            self.cursor_hidden = False
            self.picture.set_cursor(None)

    def _idle_cursor(self):
        idle = GLib.get_monotonic_time() / 1e6 - self.last_motion
        if not self.cursor_hidden and not self.dragging and idle >= CURSOR_IDLE_S:
            self.cursor_hidden = True
            self.picture.set_cursor_from_name("none")
        return True

    def on_dim(self, action, value):
        action.set_state(value)
        self.send(MSG_DIM, 0, 0, 1.0 if value.get_boolean() else 0.0)

    def on_close_request(self, _win):
        self.closing = True
        self.send(MSG_BYE)
        self.stop_pipelines()
        self.quit()
        return False

    # --- to the device
    def send(self, typ, action=0, slot=0, x=0.0, y=0.0):
        with self.out_lock:
            try:
                self.out.write(struct.pack(">BBBff", typ, action & 0xFF, slot & 0xFF, x, y))
                self.out.flush()
            except (OSError, ValueError):
                pass

    def to_device(self, x, y):
        """Widget pixels -> 0..1 on the device's screen, or None outside the picture."""
        vw, vh = self.size
        w, h = self.picture.get_width(), self.picture.get_height()
        if vw <= 0 or vh <= 0 or w <= 0 or h <= 0:
            return None
        scale = min(w / vw, h / vh)
        dw, dh = vw * scale, vh * scale
        nx, ny = (x - (w - dw) / 2) / dw, (y - (h - dh) / 2) / dh
        return nx, ny

    def on_drag_begin(self, gesture, x, y):
        p = self.to_device(x, y)
        if p is None or not (0 <= p[0] <= 1 and 0 <= p[1] <= 1):
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self.picture.grab_focus()
        self.dragging = True
        self.send(MSG_TOUCH, TOUCH_DOWN, 0, *p)

    def _drag_point(self, gesture, dx, dy):
        ok, sx, sy = gesture.get_start_point()
        p = self.to_device(sx + dx, sy + dy) if ok else None
        return None if p is None else (min(max(p[0], 0.0), 1.0), min(max(p[1], 0.0), 1.0))

    def on_drag_update(self, gesture, dx, dy):
        p = self._drag_point(gesture, dx, dy)
        if self.dragging and p is not None:
            self.send(MSG_TOUCH, TOUCH_MOVE, 0, *p)

    def on_drag_end(self, gesture, dx, dy):
        p = self._drag_point(gesture, dx, dy)
        if self.dragging:
            self.dragging = False
            self.send(MSG_TOUCH, TOUCH_UP, 0, *(p or (0.0, 0.0)))

    def on_click(self, gesture, _n, _x, _y):
        button = gesture.get_current_button()
        if button in (3, 8):          # right button, or a mouse's "back" side button
            self.send(MSG_NAV, NAV_BACK)
        elif button == 2:
            self.send(MSG_NAV, NAV_HOME)

    def on_scroll(self, ctrl, dx, dy):
        if self.pointer is None or self.dragging:
            return False
        p = self.to_device(*self.pointer)
        if p is None or not (0 <= p[0] <= 1 and 0 <= p[1] <= 1):
            return False
        if hasattr(ctrl, "get_unit") and ctrl.get_unit() == Gdk.ScrollUnit.SURFACE:
            dx, dy = dx / WHEEL_PIXELS, dy / WHEEL_PIXELS
        # Sent in tenths of a step, so a touchpad's small moves add up instead of vanishing.
        self.scroll_acc[0] += dx * 10
        self.scroll_acc[1] += dy * 10
        sx = max(-127, min(127, int(self.scroll_acc[0])))
        sy = max(-127, min(127, int(self.scroll_acc[1])))
        if sx or sy:
            self.scroll_acc[0] -= sx
            self.scroll_acc[1] -= sy
            self.send(MSG_SCROLL, sx, sy, *p)
        return True

    def on_key(self, _ctrl, keyval, _keycode, state):
        mods = 0
        if state & Gdk.ModifierType.SHIFT_MASK:
            mods |= MOD_SHIFT
        if state & Gdk.ModifierType.CONTROL_MASK:
            mods |= MOD_CTRL
        if state & Gdk.ModifierType.ALT_MASK:
            mods |= MOD_ALT
        if state & Gdk.ModifierType.SUPER_MASK:
            mods |= MOD_META
        if keyval == Gdk.KEY_F11:
            return False                       # the window's own shortcut
        if mods & (MOD_CTRL | MOD_ALT | MOD_META):
            # Shortcuts (Ctrl+A, Ctrl+C, …) go as keys, by the letter they are named after.
            lower = Gdk.keyval_to_lower(keyval)
            if 0x20 < lower < 0x7F or keyval in SPECIAL_KEYS:
                self.send(MSG_KEY, 1, mods, float(lower))
                return True
            return False
        if keyval in SPECIAL_KEYS:
            self.send(MSG_KEY, 1, mods, float(keyval))
            return True
        ch = Gdk.keyval_to_unicode(keyval)
        if ch >= 0x20 and ch != 0x7F:
            self.send(MSG_TEXT, 0, 0, float(ch))
            return True
        return False

    def on_sound_toggled(self, button):
        self.sound = button.get_active()
        button.set_icon_name("audio-volume-high-symbolic" if self.sound else "audio-volume-muted-symbolic")
        self.send(MSG_AUDIO, 0, 0, 1.0 if self.sound else 0.0)
        if not self.sound:
            self.stop_audio()

    # --- from the host
    def read_host(self):
        inp = sys.stdin.buffer
        try:
            while True:
                hdr = inp.read(5)
                if len(hdr) < 5:
                    break
                typ, length = struct.unpack("<BI", hdr)
                data = inp.read(length) if length else b""
                if len(data) < length:
                    break
                if typ == VIEW_VIDEO:
                    self.push_video(data[0] == 1, data[9:])
                elif typ == VIEW_AUDIO:
                    self.push_audio(data)
                elif typ == VIEW_CONFIG:
                    GLib.idle_add(self.on_config, json.loads(data))
                elif typ == VIEW_INFO:
                    GLib.idle_add(self.on_info, json.loads(data))
        except (OSError, ValueError):
            pass
        GLib.idle_add(self.on_host_gone)

    def on_host_gone(self):
        if not self.closing:
            self.closing = True
            self.stop_pipelines()
            self.quit()
        return False

    def on_config(self, cfg):
        w, h = int(cfg.get("width", 0)), int(cfg.get("height", 0))
        if w <= 0 or h <= 0:
            return False
        turned = self.size != (0, 0) and (w > h) != (self.size[0] > self.size[1])
        first = self.size == (0, 0)
        self.size = (w, h)
        self.title.set_subtitle(f"{w} × {h}")
        if first or turned:
            self.fit_window()
        self.start_video()
        return False

    def on_info(self, info):
        self.control = info.get("control", False)
        self.banner.set_revealed(not self.control)
        self.dim.set_enabled(self.control)
        if "dim" in info:
            self.dim.set_state(GLib.Variant.new_boolean(bool(info["dim"])))
        self.screen_on = info.get("screen", True)
        self.paused = info.get("paused", False)
        if self.paused:
            self.screen_off.set_icon_name("system-lock-screen-symbolic")
            self.screen_off.set_title(f"{self.device} is locked")
            self.screen_off.set_description(
                "Android stops sharing the screen when the device locks. Unlock it and allow "
                "sharing again: it carries on in this window.")
        else:
            self.screen_off.set_icon_name("system-shutdown-symbolic")
            self.screen_off.set_title("The device's screen is off")
            self.screen_off.set_description(
                "Turn it on to see it here. To save power while it's shown here, choose "
                "Darken the Device's Screen in the menu instead.")
        self.screen_off.set_visible((self.paused or not self.screen_on) and self.shown_first)
        sound = info.get("sound", True)
        self.sound_button.set_sensitive(sound)
        if not sound:
            self.sound_button.set_tooltip_text("The device can't share its sound (it needs Android 10 "
                                               "or newer, and ExtendX's permission to record audio)")
        return False

    def fit_window(self):
        """Size the window to the picture's shape, as large as fits comfortably."""
        win = self.win
        if win.is_maximized() or win.is_fullscreen():
            return
        vw, vh = self.size
        avail_w, avail_h = 1600, 900
        surface = win.get_surface()
        mon = Gdk.Display.get_default().get_monitor_at_surface(surface) if surface else None
        if mon is not None:
            g = mon.get_geometry()
            avail_w, avail_h = g.width, g.height
        bar = 47 + (self.banner.get_height() if self.banner.get_revealed() else 0)
        max_w, max_h = avail_w * 0.85, avail_h * 0.85 - bar
        scale = min(max_w / vw, max_h / vh, 1.0)
        win.set_default_size(max(320, round(vw * scale)), max(240, round(vh * scale + bar)))

    # --- video
    def start_video(self):
        """(Re)build the decoder for the current size, then ask the device for a fresh
        keyframe to start from."""
        self.stop_video()
        if not self.decoders:
            self.waiting.set_title("Can't show the picture")
            self.waiting.set_description("Install an H.264 decoder for GStreamer: "
                                         "sudo apt install gstreamer1.0-libav")
            return
        dec = self.decoders[self.decoder % len(self.decoders)]
        fmt = "NV12" if NV12 is not None else "BGRx"
        sink = ("gtk4paintablesink name=sink sync=false" if self.paintable_sink else
                f"videoconvert n-threads=4 ! video/x-raw,format={fmt} ! "
                "appsink name=sink sync=false max-buffers=1 drop=true emit-signals=true")
        desc = ("appsrc name=src is-live=true format=time do-timestamp=true max-bytes=8000000 "
                "caps=video/x-h264,stream-format=byte-stream,alignment=au ! "
                f"h264parse ! {dec} name=dec ! queue max-size-buffers=2 leaky=downstream ! {sink}")
        try:
            p = Gst.parse_launch(desc)
        except GLib.Error as e:
            print(f"pipeline with {dec} failed: {e.message}", file=sys.stderr)
            self.next_decoder()
            return
        _set(p.get_by_name("dec"), thread_type="slice", max_threads=4, low_latency=True)
        sink = p.get_by_name("sink")
        if self.paintable_sink:
            self.picture.set_paintable(sink.get_property("paintable"))
            sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._first_buffer)
        else:
            sink.connect("new-sample", self.on_sample)
        bus = p.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self.on_video_error)
        self.src = p.get_by_name("src")
        self.video = p
        p.set_state(Gst.State.PLAYING)
        self.need_key = True
        self.send(MSG_KEYFRAME)
        print(f"showing {self.size[0]}x{self.size[1]} with {dec}"
              + ("" if self.paintable_sink else " (install gstreamer1.0-gtk4 for a lighter picture)"),
              file=sys.stderr)

    def stop_video(self):
        p, self.video, self.src = self.video, None, None
        if p is not None:
            p.get_bus().remove_signal_watch()
            p.set_state(Gst.State.NULL)

    def next_decoder(self):
        self.decoder += 1
        if self.decoder >= len(self.decoders) * 2:      # every one failed, twice
            self.waiting.set_title("Can't show the picture")
            self.waiting.set_description("No H.264 decoder here could play it. "
                                         "Try: sudo apt install gstreamer1.0-libav")
            self.waiting.set_visible(True)
            return
        GLib.timeout_add(200, lambda: (self.start_video(), False)[1])

    def on_video_error(self, _bus, msg):
        err, _dbg = msg.parse_error()
        dec = self.decoders[self.decoder % len(self.decoders)] if self.decoders else "?"
        print(f"! {dec}: {err.message}; trying the next decoder", file=sys.stderr)
        self.stop_video()
        self.next_decoder()

    def push_video(self, key, data):
        src = self.src
        if src is None:
            return
        if self.need_key:
            if not key:
                return
            self.need_key = False
        src.emit("push-buffer", Gst.Buffer.new_wrapped(data))

    def _first_buffer(self, _pad, _info):
        if not self.shown_first:
            self.shown_first = True
            GLib.idle_add(self.waiting.set_visible, False)
        return Gst.PadProbeReturn.OK

    def on_sample(self, sink):
        """Without gtk4paintablesink: copy each picture into a texture (only the newest one
        waiting is shown)."""
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        st = sample.get_caps().get_structure(0)
        w, h = st.get_value("width"), st.get_value("height")
        colorimetry = st.get_string("colorimetry") or ""
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        data = GLib.Bytes.new(info.data)
        buf.unmap(info)
        with self.latest_lock:
            self.latest = (w, h, colorimetry, data)
            if self.latest_pending:
                return Gst.FlowReturn.OK
            self.latest_pending = True
        GLib.idle_add(self.show_latest)
        return Gst.FlowReturn.OK

    def texture(self, w, h, colorimetry, data):
        if NV12 is None:
            return Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.B8G8R8X8, data, w * 4)
        # Plain NV12, as GStreamer lays it out for a sink that takes no layout hints: a Y plane,
        # then the interleaved UV plane, each row padded to 4 bytes.
        stride = (w + 3) & ~3
        b = Gdk.MemoryTextureBuilder()
        b.set_bytes(data)
        b.set_width(w)
        b.set_height(h)
        b.set_format(NV12)
        b.set_stride_for_plane(0, stride)
        b.set_offset(1, stride * h)
        b.set_stride_for_plane(1, stride)
        b.set_color_state(self.color_state(colorimetry))
        return b.build()

    def color_state(self, colorimetry):
        """The picture's YUV colors, as GStreamer names them (e.g. "bt709", "1:3:5:1"). The
        transfer is taken as sRGB's: phones' screens are sRGB, and it matches what
        videoconvert shows."""
        key = colorimetry
        cached = getattr(self, "_color", None)
        if cached and cached[0] == key:
            return cached[1]
        name = colorimetry.lower()
        matrix, full = MATRIX.get(name, 0), False
        parts = name.split(":")
        if len(parts) == 4:          # range:matrix:transfer:primaries (GstVideoColorimetry numbers)
            full = parts[0] == "1"
            matrix = {"1": 0, "2": 9, "3": 1, "4": 6, "5": 7, "6": 9}.get(parts[1], 0)
        if matrix == 0:
            matrix = 1 if self.size[1] >= 720 or self.size[0] >= 720 else 6
        p = Gdk.CicpParams()
        p.set_color_primaries(1)
        p.set_transfer_function(13)
        p.set_matrix_coefficients(matrix)
        p.set_range(Gdk.CicpRange.FULL if full else Gdk.CicpRange.NARROW)
        cs = p.build_color_state()
        self._color = (key, cs)
        return cs

    def show_latest(self):
        with self.latest_lock:
            latest, self.latest, self.latest_pending = self.latest, None, False
        if latest is None or self.video is None:
            return False
        try:
            tex = self.texture(*latest)
        except GLib.Error as e:
            print("! can't show the picture:", e.message, file=sys.stderr)
            return False
        self.picture.set_paintable(tex)
        self.frames_shown += 1
        if not self.shown_first:
            self.shown_first = True
            self.waiting.set_visible(False)
        return False

    # --- sound
    def push_audio(self, data):
        if not self.sound or self.closing:
            return
        if self.audio is None:
            GLib.idle_add(self.start_audio)
            return
        src = self.audio_src
        if src is not None:
            src.emit("push-buffer", Gst.Buffer.new_wrapped(data))

    def start_audio(self):
        if self.audio is not None or not self.sound:
            return False
        try:
            p = Gst.parse_launch(
                "appsrc name=src is-live=true format=time do-timestamp=true "
                "caps=audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=2 ! "
                "queue max-size-time=150000000 leaky=downstream ! audioconvert ! audioresample ! "
                "autoaudiosink sync=false")
        except GLib.Error as e:
            print("sound unavailable:", e.message, file=sys.stderr)
            self.sound = False
            return False
        self.audio_src = p.get_by_name("src")
        self.audio = p
        p.set_state(Gst.State.PLAYING)
        return False

    def stop_audio(self):
        p, self.audio, self.audio_src = self.audio, None, None
        if p is not None:
            p.set_state(Gst.State.NULL)

    def stop_pipelines(self):
        self.stop_video()
        self.stop_audio()


def main():
    ap = argparse.ArgumentParser(description="ExtendX viewer: a device's screen in a window")
    ap.add_argument("--name", default="Android device")
    args = ap.parse_args()
    Gst.init(None)
    sys.exit(Viewer(args.name).run([sys.argv[0]]))


if __name__ == "__main__":
    main()
