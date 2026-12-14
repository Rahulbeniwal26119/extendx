#!/usr/bin/env python3
"""ExtendX desktop app: start and stop sharing, see what's connected, change settings.

Runs extendx_host.py as a child process with --events and reads its JSON status lines.
"""
import collections
import json
import os
import shutil
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gst, Gtk  # noqa: E402

APP_ID = "com.extendx.ExtendX"
HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(HERE, "extendx_host.py")
UINPUT = "/dev/uinput"
SYSTEM_RULES = "/usr/lib/udev/rules.d/70-extendx.rules"
SOURCE_RULES = os.path.join(HERE, "..", "packaging", "linux", "70-extendx.rules")   # source checkout


def pen_allowed():
    """May ExtendX create its virtual pen (pressure and tilt)? Needs the udev rule."""
    return os.access(UINPUT, os.W_OK)


# "Put Windows Back": a small GNOME Shell extension (on Wayland only the shell may move other
# apps' windows). The .deb installs it for everyone; a source checkout copies it for this user.
WINDOWS_EXT = "extendx-windows@rahulbeniwal26119.github.io"
WINDOWS_EXT_SOURCE = os.path.join(HERE, "..", "packaging", "gnome-shell", WINDOWS_EXT)
WINDOWS_EXT_SYSTEM = os.path.join("/usr/share/gnome-shell/extensions", WINDOWS_EXT)
WINDOWS_EXT_USER = os.path.join(GLib.get_user_data_dir(), "gnome-shell", "extensions", WINDOWS_EXT)


def windows_ext_state():
    """'on', 'pending' (turned on; GNOME picks it up at the next login), 'broken' or 'off'."""
    try:
        info = Gio.bus_get_sync(Gio.BusType.SESSION).call_sync(
            "org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell.Extensions", "GetExtensionInfo",
            GLib.Variant("(s)", (WINDOWS_EXT,)), GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
    except GLib.Error:
        info = {}
    state = int(info.get("state", 0))
    if state == 1:                      # ENABLED / ACTIVE
        return "on"
    if state in (3, 4):                 # ERROR, OUT_OF_DATE
        return "broken"
    try:
        enabled = WINDOWS_EXT in Gio.Settings(schema_id="org.gnome.shell").get_strv("enabled-extensions")
    except Exception:
        enabled = False
    return "pending" if enabled else "off"
CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), "extendx")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
AUTOSTART_FILE = os.path.join(GLib.get_user_config_dir(), "autostart", APP_ID + ".desktop")
TRUSTED_FILE = os.path.join(CONFIG_DIR, "trusted.json")    # written by the host when pairing
DEFAULTS = {"encoder": "auto", "touch": True, "autostart": False}

# (GStreamer element, label). "auto" lets the host pick.
ENCODERS = [
    ("auto", "Automatic"),
    ("x264enc", "x264 · CPU"),
    ("nvh264enc", "NVIDIA NVENC · GPU"),
    ("vah264lpenc", "VA-API low power · Intel/AMD GPU"),
    ("vah264enc", "VA-API · Intel/AMD GPU"),
    ("openh264enc", "OpenH264 · CPU"),
]
SKIP_IFACES = ("lo", "docker", "br-", "veth", "virbr", "tun", "tap", "tailscale", "wg", "vmnet", "zt")


def read_version():
    for p in (os.path.join(HERE, "VERSION"), os.path.join(HERE, "..", "VERSION")):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            pass
    return "dev"


VERSION = read_version()


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            return {**DEFAULTS, **json.load(f)}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(s):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump(s, f, indent=2)


def load_trusted():
    try:
        with open(TRUSTED_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def forget_device(device_id):
    data = load_trusted()
    if data.pop(device_id, None) is not None:
        tmp = TRUSTED_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, TRUSTED_FILE)


def iface_kind(name):
    """'usb', 'wifi' or 'ethernet' for a network interface."""
    if name.startswith(("wl", "wifi")):
        return "wifi"
    try:
        driver = os.path.basename(os.readlink(f"/sys/class/net/{name}/device/driver"))
    except OSError:
        driver = ""
    if driver in ("rndis_host", "cdc_ncm", "cdc_ether", "ipheth") or name.startswith("usb"):
        return "usb"
    return "ethernet"


def local_addresses():
    """[(kind, interface, ipv4, prefix)] for interfaces a device could reach us on."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=2).stdout
        data = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    res = []
    for itf in data:
        name = itf.get("ifname", "")
        if name.startswith(SKIP_IFACES) or "UP" not in itf.get("flags", []):
            continue
        for a in itf.get("addr_info", []):
            if a.get("family") == "inet":
                res.append((iface_kind(name), name, a["local"], a.get("prefixlen", 24)))
    order = {"usb": 0, "ethernet": 1, "wifi": 2}
    return sorted(res, key=lambda r: order[r[0]])


def same_subnet(a, b, prefix):
    def num(ip):
        p = [int(x) for x in ip.split(".")]
        return (p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]
    try:
        mask = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF
        return num(a) & mask == num(b) & mask
    except (ValueError, IndexError):
        return False


KIND_LABEL = {"usb": "USB tethering", "wifi": "Wi-Fi", "ethernet": "Ethernet"}
KIND_ICON = {"usb": "drive-removable-media-symbolic", "wifi": "network-wireless-symbolic",
             "ethernet": "network-wired-symbolic"}


# --------------------------------------------------------------------------- host process
class HostProcess:
    """extendx_host.py --events as a child. Callbacks run on the GTK main loop."""

    def __init__(self, on_event, on_log, on_exit):
        self.on_event, self.on_log, self.on_exit = on_event, on_log, on_exit
        self.proc = None

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, extra_args):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", HOST, "--events", *extra_args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1)
        p = self.proc
        threading.Thread(target=self._read_events, args=(p,), daemon=True).start()
        threading.Thread(target=self._read_log, args=(p,), daemon=True).start()
        threading.Thread(target=self._wait, args=(p,), daemon=True).start()

    def _read_events(self, p):
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                GLib.idle_add(self.on_log, line.rstrip())
                continue
            GLib.idle_add(self.on_event, ev)

    def _read_log(self, p):
        for line in p.stderr:
            GLib.idle_add(self.on_log, line.rstrip())

    def _wait(self, p):
        rc = p.wait()
        GLib.idle_add(self.on_exit, p, rc)

    def send(self, command):
        if self.running:
            try:
                self.proc.stdin.write(command + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def stop(self):
        p, self.proc = self.proc, None
        if p is None or p.poll() is not None:
            return
        p.terminate()   # the host removes the virtual monitor on SIGTERM

        def reap():
            try:
                p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                p.kill()
        threading.Thread(target=reap, daemon=True).start()


# --------------------------------------------------------------------------- window
class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="ExtendX")
        self.app = app
        self.set_default_size(500, 780)

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Show Log", "app.log")
        menu.append("About ExtendX", "app.about")
        menu.append("Quit", "app.quit")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Menu"))
        view.add_top_bar(header)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                       margin_top=12, margin_bottom=24, margin_start=18, margin_end=18)

        # --- status hero
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, halign=Gtk.Align.CENTER)
        self.icon = Gtk.Image(icon_name="extendx", pixel_size=112)
        hero.append(self.icon)
        self.title = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.title.add_css_class("title-1")
        hero.append(self.title)
        self.subtitle = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=42)
        self.subtitle.add_css_class("dim-label")
        hero.append(self.subtitle)
        self.stats = Gtk.Label()
        self.stats.add_css_class("numeric")
        self.stats.add_css_class("heading")
        hero.append(self.stats)
        self.spinner = Gtk.Spinner(spinning=True, width_request=24, height_request=24)
        hero.append(self.spinner)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=8)
        self.main_btn = Gtk.Button()
        self.main_btn.add_css_class("pill")
        self.main_btn.connect("clicked", lambda *_: app.toggle_sharing())
        buttons.append(self.main_btn)
        self.disc_btn = Gtk.Button(label="Disconnect")
        self.disc_btn.add_css_class("pill")
        self.disc_btn.connect("clicked", lambda *_: app.host.send("disconnect"))
        buttons.append(self.disc_btn)
        # While a device shows its screen here: end just that (ExtendX keeps waiting).
        self.share_btn = Gtk.Button(label="Stop Showing")
        self.share_btn.add_css_class("pill")
        self.share_btn.add_css_class("destructive-action")
        self.share_btn.connect("clicked", lambda *_: app.host.send("stop_share"))
        buttons.append(self.share_btn)
        hero.append(buttons)
        self.display_btn = Gtk.Button(label="Arrange Displays…", halign=Gtk.Align.CENTER)
        self.display_btn.add_css_class("flat")
        self.display_btn.connect("clicked", lambda *_: app.open_display_settings())
        hero.append(self.display_btn)
        # The device's files, once it shares them (⚙ › Files on the device).
        self.files_btn = Gtk.Button(label="Open Device Files", halign=Gtk.Align.CENTER, visible=False)
        self.files_btn.add_css_class("flat")
        self.files_btn.connect("clicked", lambda *_: app.open_device_files())
        hero.append(self.files_btn)
        page.append(hero)

        # --- how to connect
        self.conn_group = Adw.PreferencesGroup(
            title="Connect Your Device",
            description="Plug the device in with a USB cable for the sharpest picture: ExtendX "
                        "asks once, then it connects by itself. Over Wi-Fi, the app finds this "
                        "computer on its own; if it doesn't, type one of these addresses in it.")
        self.addr_rows = []
        page.append(self.conn_group)

        # --- paired devices
        self.paired_group = Adw.PreferencesGroup(
            title="Paired Devices",
            description="Devices that entered a PIN once. Only these can use this computer's screen.")
        self.paired_rows = []
        page.append(self.paired_group)

        # --- settings
        group = Adw.PreferencesGroup(title="Settings")
        self.autostart_row = Adw.SwitchRow(
            title="Start When I Log In",
            subtitle="ExtendX waits in the background, ready for your device")
        self.autostart_row.set_active(app.settings["autostart"])
        self.autostart_row.connect("notify::active", lambda r, _: app.set_autostart(r.get_active()))
        group.add(self.autostart_row)

        self.touch_row = Adw.SwitchRow(title="Touch Input",
                                       subtitle="Touches on the device act as a touchscreen")
        self.touch_row.set_active(app.settings["touch"])
        self.touch_row.connect("notify::active", lambda r, _: app.set_setting("touch", r.get_active()))
        group.add(self.touch_row)

        self.encoders = [(k, label) for k, label in ENCODERS
                         if k == "auto" or Gst.ElementFactory.find(k) is not None]
        self.enc_row = Adw.ComboRow(
            title="Video Encoder",
            subtitle="Automatic uses an Intel/AMD GPU if there is one, otherwise the CPU, "
                     "which keeps NVIDIA laptops cool",
            model=Gtk.StringList.new([label for _, label in self.encoders]))
        keys = [k for k, _ in self.encoders]
        self.enc_row.set_selected(keys.index(app.settings["encoder"]) if app.settings["encoder"] in keys else 0)
        self.enc_row.connect("notify::selected",
                             lambda r, _: app.set_setting("encoder", keys[r.get_selected()]))
        group.add(self.enc_row)

        # Pen pressure needs a one-time system permission (the .deb sets it up; a source
        # checkout doesn't), so say so here and offer to fix it.
        self.pen_row = Adw.ActionRow(title="Pen Pressure")
        self.pen_btn = Gtk.Button(label="Enable…", valign=Gtk.Align.CENTER)
        self.pen_btn.add_css_class("suggested-action")
        self.pen_btn.connect("clicked", lambda *_: app.enable_pen())
        self.pen_row.add_suffix(self.pen_btn)
        group.add(self.pen_row)
        self.refresh_pen()

        # GNOME extension: windows go back to the device when it reconnects, and the pointer
        # stays visible on it (GNOME 50 loses it after it crosses screens).
        self.windows_row = Adw.ActionRow(title="GNOME Helper")
        self.windows_btn = Gtk.Button(label="Turn On", valign=Gtk.Align.CENTER)
        self.windows_btn.add_css_class("suggested-action")
        self.windows_btn.connect("clicked", lambda *_: app.enable_windows_ext())
        self.windows_row.add_suffix(self.windows_btn)
        group.add(self.windows_row)
        self.refresh_windows_ext()
        page.append(group)

        clamp = Adw.Clamp(maximum_size=560, child=page)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp)
        view.set_content(scroller)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        self.connect("close-request", self._on_close)
        self.refresh_addresses()
        self.refresh_paired()
        GLib.timeout_add_seconds(3, self._tick)

    def _tick(self):
        if self.get_visible():
            self.refresh_addresses()
            self.refresh_pen()
            self.refresh_windows_ext()
        return True

    def refresh_pen(self):
        on = pen_allowed()
        self.pen_row.set_subtitle(
            "On: a stylus draws with pressure and tilt, and resting your palm is ignored" if on else
            "Off: your device's pen works like a finger. Turning it on needs your password once.")
        self.pen_btn.set_visible(not on)

    def refresh_windows_ext(self):
        state = windows_ext_state()
        self.windows_row.set_subtitle({
            "on": "On: windows move back to your device when it reconnects, you can show one window on it, and the pointer stays "
                  "visible on it",
            "pending": "Almost done: log out and back in once to finish turning it on",
            "broken": "Not working with this version of GNOME. Update ExtendX.",
            "off": "Recommended. Puts windows back on your device when it reconnects, and keeps "
                   "the pointer visible on it. Adds a small GNOME extension.",
        }[state])
        self.windows_btn.set_visible(state == "off")

    def _on_close(self, *_):
        return self.app.on_window_close()

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4))

    def refresh_addresses(self):
        addrs = local_addresses()
        key = [(k, ip) for k, _, ip, _ in addrs]
        if key == getattr(self, "_addr_key", None):
            return
        self._addr_key = key
        for r in self.addr_rows:
            self.conn_group.remove(r)
        self.addr_rows = []
        if not addrs:
            row = Adw.ActionRow(title="No network connection",
                                subtitle="Connect to Wi-Fi, or plug in the device with USB tethering on")
            row.add_prefix(Gtk.Image(icon_name="network-offline-symbolic"))
            self.addr_rows.append(row)
        for kind, name, ip, _ in addrs:
            row = Adw.ActionRow(title=KIND_LABEL[kind],
                                subtitle=f"{ip}  ·  {name}")
            row.set_subtitle_selectable(True)
            row.add_prefix(Gtk.Image(icon_name=KIND_ICON[kind]))
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Copy address")
            copy.add_css_class("flat")
            copy.connect("clicked", lambda _b, ip=ip: self._copy(ip))
            row.add_suffix(copy)
            self.addr_rows.append(row)
        for r in self.addr_rows:
            self.conn_group.add(r)

    def refresh_paired(self):
        for r in self.paired_rows:
            self.paired_group.remove(r)
        self.paired_rows = []
        devices = sorted(load_trusted().items(), key=lambda kv: -kv[1].get("last_seen", 0))
        if not devices:
            row = Adw.ActionRow(title="No devices yet",
                                subtitle="The first time a device connects, this computer shows a PIN to enter on it")
            row.add_prefix(Gtk.Image(icon_name="dialog-password-symbolic"))
            self.paired_rows.append(row)
        for dev_id, info in devices:
            row = Adw.ActionRow(title=GLib.markup_escape_text(info.get("name", "Device")),
                                subtitle="Last used " + self._ago(info.get("last_seen")))
            row.add_prefix(Gtk.Image(icon_name="phone-symbolic"))
            btn = Gtk.Button(label="Forget", valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, d=dev_id, n=info.get("name", "Device"): self.app.forget(d, n))
            row.add_suffix(btn)
            self.paired_rows.append(row)
        for r in self.paired_rows:
            self.paired_group.add(r)

    @staticmethod
    def _ago(ts):
        if not ts:
            return "never"
        import time
        d = int(time.time() - ts)
        if d < 90:
            return "just now"
        if d < 3600:
            return f"{d // 60} minutes ago"
        if d < 86400:
            return f"{d // 3600} hours ago"
        return f"{d // 86400} days ago"

    def _copy(self, text):
        Gdk.Display.get_default().get_clipboard().set(text)
        self.toast(f"Copied {text}")

    def show_state(self, state, title, subtitle="", stats="", sharing=False):
        self.title.set_label(title)
        self.subtitle.set_label(subtitle)
        self.subtitle.set_visible(bool(subtitle))
        self.stats.set_label(stats)
        self.stats.set_visible(bool(stats))
        self.spinner.set_visible(state in ("starting", "waiting") and not sharing)
        self.icon.set_opacity(0.45 if state in ("off", "error") else 1.0)
        on = state in ("starting", "waiting", "connected")
        self.main_btn.set_label("Stop" if on else "Start")
        for c in ("suggested-action", "destructive-action"):
            self.main_btn.remove_css_class(c)
        self.main_btn.add_css_class("destructive-action" if on else "suggested-action")
        # Sharing: "Stop Showing" ends the device's window; "Stop" would end ExtendX itself.
        self.main_btn.set_visible(not sharing)
        self.disc_btn.set_visible(state == "connected")
        self.share_btn.set_visible(sharing)
        self.display_btn.set_visible(state == "connected")
        self.files_btn.set_visible(state == "connected" and bool(self.app.files_url))


# --------------------------------------------------------------------------- application
class ExtendXApp(Adw.Application):
    def __init__(self, background=False):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.settings = load_settings()
        self.start_in_background = background
        self.win = None
        self.held = False
        self.told_background = False
        self.log_lines = collections.deque(maxlen=500)
        self.host = HostProcess(self.on_event, self.on_log, self.on_exit)
        self.state = "off"
        self.device = None          # dict from the "connecting" event
        self.shared = None          # a device showing its screen here ("share_started" event)
        self.files_url = None       # dav:// address of the connected device's files, while shared
        self.pending_restart = False
        self.stopping = False
        self.pair_dialog = None

    # --- lifecycle
    def do_startup(self):
        Adw.Application.do_startup(self)
        Gst.init(None)
        dev_icons = os.path.join(HERE, "..", "packaging", "linux")
        if os.path.isdir(dev_icons):
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(dev_icons)
        for name, cb in (("quit", self.on_quit), ("about", self.on_about), ("log", self.on_show_log)):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", cb)
            self.add_action(a)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.win = MainWindow(self)
        self.render()
        self.start_sharing()

    def do_activate(self):
        if self.start_in_background:
            self.start_in_background = False
            self.hold_in_background()
            return
        self.release_background()
        self.win.present()
        self.clear_notifications()     # the window is open: nothing left to point at

    def hold_in_background(self):
        if not self.held:
            self.hold()
            self.held = True

    def release_background(self):
        if self.held:
            self.release()
            self.held = False

    def on_window_close(self):
        if self.state in ("starting", "waiting", "connected"):
            self.win.set_visible(False)
            self.hold_in_background()
            if not self.told_background:
                self.told_background = True
                self.notify("background", "ExtendX is still running",
                            "Your device can connect at any time. Open ExtendX to stop it.")
            return True     # keep the window, just hidden
        self.host.stop()
        return False

    def on_quit(self, *_):
        self.stopping = True
        self.host.stop()
        self.release_background()
        self.quit()

    # --- sharing
    def toggle_sharing(self):
        if self.host.running:
            self.stop_sharing()
        else:
            self.start_sharing()

    def host_args(self):
        args = ["--encoder", self.settings["encoder"]]
        if not self.settings["touch"]:
            args.append("--no-input")
        if os.environ.get("EXTENDX_PORT"):          # for testing next to another host
            args += ["--port", os.environ["EXTENDX_PORT"]]
        return args

    def start_sharing(self):
        if self.host.running:
            return
        if not os.path.exists(HOST):
            self.set_state("error", error=f"Missing {HOST}")
            return
        self.stopping = False
        self.device = None
        self.set_state("starting")
        self.host.start(self.host_args())

    def stop_sharing(self):
        self.stopping = True
        self.host.stop()
        self.device = None
        self.set_state("off")

    def restart_if_idle(self):
        if not self.host.running:
            return
        if self.state == "connected":
            self.pending_restart = True
            self.win.toast("Applies when the device disconnects")
            return
        self.host.stop()
        GLib.timeout_add(600, lambda: (self.start_sharing(), False)[1])

    # --- host callbacks
    def on_event(self, ev):
        kind = ev.get("event")
        if kind == "ready":
            self.set_state("waiting")
        elif kind == "connecting":
            self.device = dict(ev)
        elif kind == "streaming":
            if self.device is not None:
                switched = self.state == "connected"   # a mode switch restarts the stream
                self.device.update(ev)
                self.device["live"] = ""
                self.set_state("connected")
                if not switched and not self.win.get_visible():
                    self.notify("connected", f"{self.device.get('name', 'Device')} connected",
                                "It's mirroring your screen." if ev.get("mode") == "mirror"
                                else "It's now an extra display.")
        elif kind in ("resized", "fps"):
            if self.device is not None:
                self.device.update(ev)
                self.render()
        elif kind == "stats":
            if self.device is not None and self.state == "connected":
                live = f"{ev.get('fps', 0)} fps  ·  {ev.get('mbit', 0)} Mbit/s"
                if ev.get("rtt") is not None:
                    live += f"  ·  link {ev['rtt']:.0f} ms"
                self.device["live"] = live
                self.render()
        elif kind == "disconnected":
            if self.device and ev.get("address") == self.device.get("address"):
                name = self.device.get("name", "Device")
                self.device = None
                self.files_url = None
                self.clear_notifications("connected")
                self.set_state("waiting")
                self.win.toast(f"{name} disconnected")
                if self.pending_restart:
                    self.pending_restart = False
                    self.restart_if_idle()
        elif kind == "files":
            if self.device is not None and ev.get("device_id") == self.device.get("device_id"):
                self.files_url = ev.get("url")
                self.render()
                if self.files_url:
                    self.win.toast(f"{ev.get('name') or 'The device'}'s files are open in Files")
        elif kind == "share_started":
            self.shared = dict(ev)
            self.render()
            name = ev.get("name", "A device")
            self.win.toast(f"Showing {name}'s screen in a window")
        elif kind in ("share_resized", "share_stats"):
            if self.shared is not None:
                self.shared.update({k: v for k, v in ev.items() if k != "event"})
                self.render()
        elif kind == "share_ended":
            if self.shared and ev.get("address") == self.shared.get("address"):
                self.shared = None
                self.render()
                self.win.toast(f"{ev.get('name') or 'The device'} stopped showing its screen")
        elif kind == "pair_request":
            self.show_pin(ev)
        elif kind == "usb_device":
            self.show_usb_prompt(ev)
        elif kind == "pair_done":
            self.clear_notifications("pair")
            if self.pair_dialog is not None:
                self.pair_dialog.force_close()
                self.pair_dialog = None
            self.win.refresh_paired()
            if ev.get("ok"):
                self.win.toast(f"Paired with {ev.get('name', 'device')}")
        elif kind == "error":
            if ev.get("fatal"):
                self.set_state("error", error=ev.get("message", "Error"))
            else:
                self.win.toast(ev.get("message", "Error"))
        return False

    def on_log(self, line):
        self.log_lines.append(line)
        return False

    def on_exit(self, proc, rc):
        if self.host.proc is not None and self.host.proc is not proc:
            return False    # an older process we already replaced
        self.host.proc = None
        self.device = None
        self.shared = None
        if self.stopping or rc == 0:
            if self.state != "error":
                self.set_state("off")
        elif self.state != "error":
            last = next((l for l in reversed(self.log_lines) if l.strip()), "")
            self.set_state("error", error="ExtendX stopped unexpectedly." + (f"\n{last}" if last else ""))
        return False

    # --- state → UI
    def set_state(self, state, error=None):
        self.state = state
        self.error = error
        self.render()

    def device_link(self, address):
        for kind, _, ip, prefix in local_addresses():
            if same_subnet(ip, address, prefix):
                return KIND_LABEL[kind]
        return "network"

    def render(self):
        w = self.win
        if w is None:
            return
        s = self.state
        if s == "off":
            w.show_state(s, "ExtendX Is Off", "Start it to use a phone or tablet as a second screen, "
                                              "or to show its screen here.")
        elif s == "starting":
            w.show_state(s, "Starting…")
        elif s == "waiting" and self.shared:
            d = self.shared
            link = "USB cable" if d.get("link") == "usb" else self.device_link(d.get("address", ""))
            parts = []
            if d.get("width"):
                parts.append(f"{d['width']} × {d['height']}")
            if d.get("profile"):
                parts.append(f"H.264 {d['profile']}")
            parts.append(f"via {link}")
            stats = f"{d['fps']} fps  ·  {d.get('mbit', 0)} Mbit/s" if "fps" in d else ""
            w.show_state(s, f"Showing {d.get('name', 'a device')}",
                         "  ·  ".join(parts) + "\nIts screen is in a window on this computer.",
                         stats, sharing=True)
        elif s == "waiting":
            w.show_state(s, "Ready for Your Device",
                         "Open the ExtendX app on your phone or tablet and tap this computer, to use "
                         "it as a second screen or to show its screen here.")
        elif s == "connected" and self.device:
            d = self.device
            link = "USB cable" if d.get("link") == "usb" else self.device_link(d.get("address", ""))
            sub = f"{d.get('width')} × {d.get('height')}  ·  {d.get('fps')} Hz  ·  via {link}"
            if d.get("mode") == "mirror":
                sub = f"Mirroring your screen  ·  {sub}"
            elif d.get("mode") == "window":
                sub = f"Showing one window  ·  {sub}"
            w.show_state(s, f"Connected to {d.get('name', 'device')}", sub, d.get("live", ""))
        elif s == "error":
            w.show_state(s, "Something Went Wrong", self.error or "")

    # --- pairing
    def show_pin(self, ev):
        if self.pair_dialog is not None:
            self.pair_dialog.force_close()
        name = ev.get("name", "A device")
        pin = ev.get("pin", "")
        addr = ev.get("address", "")
        where = "over the USB cable" if addr == "127.0.0.1" else addr
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        label = Gtk.Label(label=f"{pin[:3]} {pin[3:]}", selectable=True)
        label.add_css_class("title-1")
        label.add_css_class("numeric")
        body.append(label)
        dlg = Adw.AlertDialog(
            heading=f"Pair with {name}?",
            body=f"{name} ({where}) wants to use this computer's screen. "
                 "Enter this PIN on it. If you didn't start this, choose Deny.",
            extra_child=body)
        dlg.add_response("deny", "Deny")
        dlg.set_response_appearance("deny", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_close_response("deny")

        def on_response(_d, response):
            if response == "deny" and self.pair_dialog is dlg:
                self.host.send("deny")
            if self.pair_dialog is dlg:
                self.pair_dialog = None
        dlg.connect("response", on_response)
        self.pair_dialog = dlg
        self.release_background()
        self.win.present()
        dlg.present(self.win)
        self.notify("pair", f"Pair with {name}?", f"Enter PIN {pin} on the device.")

    # --- USB cable (accessory mode)
    def show_usb_prompt(self, ev):
        serial, name = ev.get("serial", ""), ev.get("name", "An Android device")
        dlg = Adw.AlertDialog(
            heading=f"Use {name} as a display?",
            body="It's plugged in by USB. ExtendX can use it as an extra display over the cable, "
                 "with no tethering or Wi-Fi needed.\n\nThe device will ask to open ExtendX: "
                 "tick \u201cAlways\u201d there, and next time plugging in is all it takes.")
        dlg.add_response("ignore", "Don\u2019t Use")
        dlg.add_response("allow", "Use as Display")
        dlg.set_response_appearance("allow", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("allow")
        dlg.set_close_response("later")

        def on_response(_d, response):
            self.clear_notifications("usb")
            if response == "allow":
                self.host.send(f"usb_allow {serial}")
                self.win.toast(f"Switching {name} to display mode…")
            elif response == "ignore":
                self.host.send(f"usb_ignore {serial}")
                self.win.toast(f"ExtendX won't use {name} over USB")
        dlg.connect("response", on_response)
        self.release_background()
        self.win.present()
        dlg.present(self.win)
        self.notify("usb", f"Use {name} as a display?", "Open ExtendX to choose.")

    def forget(self, device_id, name):
        forget_device(device_id)
        self.win.refresh_paired()
        self.win.toast(f"Forgot {name}. It will need a PIN next time.")
        if self.device and self.device.get("device_id") == device_id:
            self.host.send("disconnect")

    # --- settings
    def set_setting(self, key, value):
        if self.settings.get(key) == value:
            return
        self.settings[key] = value
        save_settings(self.settings)
        self.restart_if_idle()

    def set_autostart(self, on):
        self.settings["autostart"] = on
        save_settings(self.settings)
        if on:
            exe = shutil.which("extendx")
            cmd = f"{exe} app --background" if exe else \
                f"{sys.executable} {os.path.abspath(__file__)} --background"
            os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
            with open(AUTOSTART_FILE, "w") as f:
                f.write("[Desktop Entry]\nType=Application\nName=ExtendX\n"
                        f"Exec={cmd}\nIcon=extendx\nNoDisplay=true\n"
                        "X-GNOME-Autostart-enabled=true\n")
        else:
            try:
                os.remove(AUTOSTART_FILE)
            except FileNotFoundError:
                pass

    # --- misc
    def enable_pen(self):
        """Install the udev rule as root (GNOME asks for the password), then apply it."""
        src = SOURCE_RULES if os.path.isfile(SOURCE_RULES) else SYSTEM_RULES
        if not os.path.isfile(src) or not shutil.which("pkexec"):
            self.win.toast("Couldn't ask for permission here. See Troubleshooting in the docs.")
            return
        script = ('set -e; '
                  '[ "$1" = "{dst}" ] || install -Dm644 "$1" "{dst}"; '
                  'udevadm control --reload-rules; '
                  'udevadm trigger --subsystem-match=misc --sysname-match=uinput --action=change; '
                  'udevadm trigger --subsystem-match=usb --action=change; '
                  'udevadm settle --timeout=5').format(dst=SYSTEM_RULES)
        try:
            proc = Gio.Subprocess.new(["pkexec", "/bin/sh", "-c", script, "sh", os.path.realpath(src)],
                                      Gio.SubprocessFlags.NONE)
        except GLib.Error as e:
            self.win.toast(f"Couldn't ask for permission: {e.message}")
            return
        self.win.pen_btn.set_sensitive(False)

        def done(p, res):
            self.win.pen_btn.set_sensitive(True)
            try:
                p.wait_finish(res)
            except GLib.Error:
                pass
            code = p.get_exit_status() if p.get_if_exited() else -1
            if code in (126, 127):          # the password prompt was dismissed or refused
                self.win.toast("Pen pressure was not turned on")
                return
            # The permission lands a moment after udev finishes.
            def check(tries=[10]):
                if pen_allowed():
                    self.win.refresh_pen()
                    self.win.toast("Pen pressure is on. Reconnect your device to use it.")
                    return False
                tries[0] -= 1
                if tries[0] <= 0:
                    self.win.refresh_pen()
                    self.win.toast("Pen pressure is still off. Log out and back in, then try again.")
                    return False
                return True
            GLib.timeout_add(300, check)
        proc.wait_async(None, done)

    def enable_windows_ext(self):
        """Install the extension for this user if GNOME can't find one, and turn it on."""
        try:
            if os.path.isdir(WINDOWS_EXT_SOURCE):          # source checkout: keep the copy current
                shutil.copytree(WINDOWS_EXT_SOURCE, WINDOWS_EXT_USER, dirs_exist_ok=True)
            elif not os.path.isdir(WINDOWS_EXT_SYSTEM):
                self.win.toast("The extension is missing. Reinstall ExtendX.")
                return
            settings = Gio.Settings(schema_id="org.gnome.shell")
            enabled = settings.get_strv("enabled-extensions")
            if WINDOWS_EXT not in enabled:
                settings.set_strv("enabled-extensions", enabled + [WINDOWS_EXT])
            if settings.get_boolean("disable-user-extensions"):
                self.win.toast("GNOME extensions are switched off. Turn them on in the Extensions app.")
        except (OSError, GLib.Error) as e:
            self.win.toast(f"Couldn't turn it on: {e}")
            return
        try:   # works at once if GNOME already knows the extension (else: at the next login)
            Gio.bus_get_sync(Gio.BusType.SESSION).call_sync(
                "org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell.Extensions", "EnableExtension",
                GLib.Variant("(s)", (WINDOWS_EXT,)), None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error:
            pass
        self.win.refresh_windows_ext()
        self.win.toast("GNOME Helper is on" if windows_ext_state() == "on" else
                       "Log out and back in once to finish turning on GNOME Helper")

    def open_device_files(self):
        if self.files_url:
            subprocess.Popen(["gio", "open", self.files_url], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def open_display_settings(self):
        for cmd in (["gnome-control-center", "display"], ["gnome-control-center", "displays"]):
            if shutil.which(cmd[0]):
                subprocess.Popen(cmd, start_new_session=True)
                return

    def notify(self, key, title, body):
        """One notification per kind: a new one replaces the last instead of piling up
        (the dock shows unread notifications as a number on the icon)."""
        n = Gio.Notification.new(title)
        if body:
            n.set_body(body)
        n.set_icon(Gio.ThemedIcon.new("extendx"))
        self.send_notification(key, n)

    def clear_notifications(self, *keys):
        """Withdraw notifications that no longer apply (all of them with no keys)."""
        for key in keys or ("background", "connected", "pair", "usb"):
            self.withdraw_notification(key)

    def on_about(self, *_):
        about = Adw.AboutDialog(
            application_name="ExtendX", application_icon="extendx", version=VERSION,
            comments="Use an Android phone or tablet as a real extended monitor, or mirror your "
                     "screen to it. Touch and pen pressure work too. "
                     "Works offline over Wi-Fi or a USB cable.")
        about.present(self.win)

    def on_show_log(self, *_):
        buf = Gtk.TextBuffer()
        buf.set_text("\n".join(self.log_lines) or "Nothing logged yet.")
        tv = Gtk.TextView(buffer=buf, editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                          top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        sw = Gtk.ScrolledWindow(child=tv, vexpand=True)
        view = Adw.ToolbarView(content=sw)
        view.add_top_bar(Adw.HeaderBar())
        dlg = Adw.Dialog(title="ExtendX Log", content_width=720, content_height=480, child=view)
        dlg.present(self.win)
        GLib.idle_add(lambda: (sw.get_vadjustment().set_value(sw.get_vadjustment().get_upper()), False)[1])


def main():
    background = "--background" in sys.argv[1:]
    app = ExtendXApp(background=background)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
