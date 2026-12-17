"""ExtendX's window on Windows and macOS: the same screen the GNOME app shows, without a terminal.

The embeddable Python that ExtendX runs on has no GUI toolkit, so the window is a local
page rendered in a chromeless browser window. Nothing is installed to make this work and
nothing listens outside this computer: the server binds to 127.0.0.1 on a port Windows
picks, and every request has to carry a token made fresh for this run.

The host itself still runs as a separate process, exactly as the GNOME app runs it, with
status as JSON on its stdout and commands on its stdin.
"""
import hmac
import json
import os
import plistlib
import re
import queue
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "ui", "index.html")
ICON = os.path.join(HERE, os.pardir, "packaging", "linux", "extendx.svg")
MAC = sys.platform == "darwin"
if MAC:
    STORE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "extendx")
else:
    STORE = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "ExtendX")
SETTINGS = os.path.join(STORE, "mac-ui.json" if MAC else "windows-ui.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 0 off Windows, where it doesn't exist
LAUNCH_AGENT = os.path.expanduser("~/Library/LaunchAgents/com.extendx.ExtendX.plist")
# Set by ExtendX.app, which shows the page in a window of its own.
MAC_APP = os.environ.get("EXTENDX_APP", "")
MAC_SETTINGS = {
    "arrange": "x-apple.systempreferences:com.apple.Displays-Settings.extension",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "input": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
}
SETUP_LOG = os.path.join(STORE, "setup-display.log")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def sibling(name):
    """python.exe or pythonw.exe from the same install as this one, if it is there."""
    path = os.path.join(os.path.dirname(sys.executable), name)
    return path if os.path.isfile(path) else sys.executable


# The window runs under pythonw.exe, which has no console window to show. The host
# and setup run under python.exe, without a window, so their output pipes work.
CONSOLE_PYTHON = sibling("python.exe")
WINDOWED_PYTHON = sibling("pythonw.exe")

# No Extend switch here: the device picks Extend or Mirror each time it connects.
DEFAULTS = {"touch": False, "encoder": "auto", "fps": 60, "display": "auto",
            "autostart": False, "panel": ""}


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as handle:
            saved = json.load(handle)
        if not isinstance(saved, dict):
            return dict(DEFAULTS)
        if MAC:
            # Older builds saved touch=True even when only the frame rate changed.
            saved["touch"] = saved.get("touchOptIn") is True
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_settings(values):
    os.makedirs(STORE, exist_ok=True)
    if MAC:
        values = dict(values)
        values["touchOptIn"] = values.pop("touch", False)
    with open(SETTINGS, "w", encoding="utf-8") as handle:
        json.dump(values, handle, indent=1)


def set_autostart(on):
    """Start the window when the user logs in, through the ordinary Run key."""
    if MAC:
        return set_launch_agent(on)
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            command = f'"{WINDOWED_PYTHON}" "{os.path.join(HERE, "extendx_ui.py")}"'
            winreg.SetValueEx(key, "ExtendX", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "ExtendX")
            except FileNotFoundError:
                pass


def set_launch_agent(on):
    """macOS: start the window when the user logs in, through a LaunchAgent."""
    if not on:
        try:
            os.remove(LAUNCH_AGENT)
        except FileNotFoundError:
            pass
        return
    # Through the app when there is one, so the permissions given to it apply.
    command = ["/usr/bin/open", "-a", MAC_APP] if MAC_APP else [sys.executable, os.path.join(HERE, "extendx_ui.py")]
    os.makedirs(os.path.dirname(LAUNCH_AGENT), exist_ok=True)
    with open(LAUNCH_AGENT, "wb") as handle:
        plistlib.dump({"Label": "com.extendx.ExtendX", "ProgramArguments": command, "RunAtLoad": True}, handle)


class Hub:
    """Fans one host's events out to every open window."""

    def __init__(self):
        self.listeners = []
        self.lock = threading.Lock()
        self.log = []
        self.state = {"running": False, "ready": None, "approve": None, "pair": None, "stream": None,
                      "error": "", "setup": "", "usb": None}

    def subscribe(self):
        channel = queue.Queue(maxsize=256)
        with self.lock:
            self.listeners.append(channel)
        return channel

    def unsubscribe(self, channel):
        with self.lock:
            if channel in self.listeners:
                self.listeners.remove(channel)

    def publish(self, message):
        with self.lock:
            for channel in list(self.listeners):
                try:
                    channel.put_nowait(message)
                except queue.Full:
                    self.listeners.remove(channel)   # a window that stopped reading

    def say(self, line):
        self.log = (self.log + [line])[-400:]
        self.publish({"type": "log", "line": line})

    def snapshot(self, settings):
        return {"type": "state", "state": self.state, "settings": settings,
                "log": self.log[-120:]}


class Host:
    """The capture host as a child process, in --events mode."""

    def __init__(self, hub, settings=None):
        self.hub = hub
        self.settings = settings if settings is not None else {}
        self.process = None
        self.lock = threading.Lock()

    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self, settings):
        with self.lock:
            if self.running():
                return
            if MAC:
                command = [sys.executable, "-EsBu", os.path.join(HERE, "extendx_mac.py"),
                           "--events", "--fps", str(int(settings["fps"]))]
            else:
                command = [CONSOLE_PYTHON, "-u", os.path.join(HERE, "extendx_windows.py"),
                           "--events", "--fps", str(int(settings["fps"])),
                           "--encoder", str(settings["encoder"]),
                           "--display", str(settings["display"])]
            if settings["touch"]:
                command.append("--allow-input")
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, creationflags=NO_WINDOW)
            self.hub.state.update(running=True, ready=None, error="", stream=None, approve=None, pair=None)
            self.hub.publish({"type": "running", "running": True})
            for pipe, reader in ((self.process.stdout, self._events),
                                 (self.process.stderr, self._log)):
                threading.Thread(target=reader, args=(self.process, pipe), daemon=True).start()
            threading.Thread(target=self._wait, args=(self.process,), daemon=True).start()

    def _events(self, process, pipe):
        for line in pipe:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.hub.say(line)
                continue
            kind = message.get("event")
            if kind == "ready":
                self.hub.state["ready"] = message
            elif kind == "approve_request":
                self.hub.state["approve"] = message
            elif kind == "pair_request":
                self.hub.state.update(approve=None, pair=message)
            elif kind == "pair_done":
                self.hub.state.update(approve=None, pair=None)
            elif kind == "streaming":
                self.hub.state["stream"] = message
            elif kind == "connecting":
                self.hub.state.update(approve=None, pair=None)
                self._learn_panel(message.get("panel", ""))
            elif kind == "disconnected":
                self.hub.state.update(stream=None, approve=None, pair=None)
            elif kind == "error":
                self.hub.state["error"] = message.get("message", "")
            elif kind == "usb_device":
                self.hub.state["usb"] = message
            self.hub.publish({"type": "event", "event": message})

    def _learn_panel(self, panel):
        """Remember the device's own size the first time it connects.

        That is the size the virtual display has to offer for a sharp picture, and
        the device already knows it, so nobody has to look it up or type it in.
        """
        if not panel or self.settings.get("panel") or "panel" not in DEFAULTS:
            return
        self.settings["panel"] = panel
        save_settings(self.settings)
        self.hub.publish({"type": "settings", "settings": self.settings})
        self.hub.say(f"Your device's screen is {panel}. Set Up will offer that size.")

    def restart(self, settings):
        """Apply a setting the host only reads at start. The device reconnects."""
        self.stop()
        self.start(settings)

    def _log(self, process, pipe):
        for line in pipe:
            self.hub.say(line.rstrip())

    def _wait(self, process):
        code = process.wait()
        if self.process is process:
            self.hub.state.update(running=False, stream=None, approve=None, pair=None)
            self.hub.publish({"type": "running", "running": False, "code": code})
            self.hub.say("Sharing stopped." if code in (0, 1) else f"Host exited ({code}).")

    def send(self, command):
        if self.running():
            try:
                self.process.stdin.write(command + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError):
                pass

    def stop(self):
        with self.lock:
            process, self.process = self.process, None
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)          # the port must be free before a restart
                self.hub.state.update(running=False, stream=None, approve=None, pair=None)
                self.hub.publish({"type": "running", "running": False})


def setup_display(hub, panel, done=None):
    """Run the driver install with Administrator rights and show what it prints.

    ShellExecute cannot hand back a pipe, so the elevated copy writes to a log file
    that the window then follows.
    """
    os.makedirs(STORE, exist_ok=True)
    script = os.path.join(HERE, "extendx_windows.py")
    # Run Python itself, with no shell in between. "cmd /c" strips the outer pair of
    # quotes from a command that begins with one, which mangled both the script path
    # and the redirect, so nothing ran. The elevated copy writes its own progress.
    arguments = f'-u "{script}" --setup-display --yes --log "{SETUP_LOG}"'
    if panel:
        arguments += f" --panel {panel}"
    try:
        os.remove(SETUP_LOG)        # so a stale run is never mistaken for this one
    except OSError:
        pass
    hub.state["setup"] = "running"
    hub.publish({"type": "setup", "status": "running"})
    hub.say("Waiting for the Administrator prompt. Choose Yes to install the display driver.")
    # runas asks Windows for the prompt; a refused prompt returns 5 (access denied).
    import ctypes

    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", CONSOLE_PYTHON, arguments, os.path.dirname(script), 0)
    if result <= 32:
        hub.state["setup"] = "refused"
        hub.say("The Administrator prompt was refused, so nothing was installed.")
        hub.publish({"type": "setup", "status": "refused"})
        return
    threading.Thread(target=_follow_setup, args=(hub, done), daemon=True).start()


# The last line setup writes, whichever way it ends.
SETUP_END = ("Ready:", "ExtendX setup:", "has not come up yet", "No virtual display appeared",
             "Dry run:", "Nothing was installed")


def _follow_setup(hub, done=None, limit=600):
    seen, deadline = 0, time.monotonic() + limit
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            with open(SETUP_LOG, encoding="utf-8", errors="replace") as handle:
                handle.seek(seen)
                fresh = handle.read()
                seen = handle.tell()
        except OSError:
            continue
        for line in fresh.splitlines():
            if line.strip():
                hub.say(line.rstrip())
        if any(mark in fresh for mark in SETUP_END):
            ready = "Ready:" in fresh
            break
    else:
        ready = False
    hub.state["setup"] = "done"
    hub.publish({"type": "setup", "status": "done"})
    if ready and done:
        done()      # the host only looks for a display to extend onto when it starts


class Handler(BaseHTTPRequestHandler):
    server_version = "ExtendX"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass        # the window's own log is what matters

    # --- guards ---------------------------------------------------------------
    def allowed(self):
        """Loopback, right token, right Host header. Anything else gets nothing.

        The Host check matters because a name that resolves to 127.0.0.1 would
        otherwise let a web page in a browser reach this server.
        """
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return False
        host = self.headers.get("Host", "")
        if host.rsplit(":", 1)[0].strip("[]") not in ("127.0.0.1", "::1", "localhost"):
            return False
        sent = ""
        if "?" in self.path:
            for pair in self.path.split("?", 1)[1].split("&"):
                if pair.startswith("t="):
                    sent = pair[2:]
        sent = sent or self.headers.get("X-ExtendX-Token", "")
        return hmac.compare_digest(sent, self.server.token)

    def route(self):
        return self.path.split("?", 1)[0]

    def reply(self, code, body=b"", kind="text/plain; charset=utf-8", stream=False):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if stream:
            self.send_header("Connection", "close")
            self.end_headers()
            return
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # --- routes ---------------------------------------------------------------
    def do_GET(self):
        if not self.allowed():
            return self.reply(404, b"Not found")
        route = self.route()
        if route == "/":
            try:
                with open(PAGE, "rb") as page:
                    body = page.read()
            except OSError:
                return self.reply(500, b"index.html is missing from host/ui")
            body = body.replace(b"__TOKEN__", self.server.token.encode())
            body = body.replace(b"__PLATFORM__", b"mac" if MAC else b"windows")
            return self.reply(200, body, "text/html; charset=utf-8")
        if route == "/icon.svg":
            try:
                with open(ICON, "rb") as icon:
                    return self.reply(200, icon.read(), "image/svg+xml")
            except OSError:
                return self.reply(404, b"no icon")
        if route == "/events":
            return self.stream_events()
        return self.reply(404, b"Not found")

    def stream_events(self):
        hub, channel = self.server.hub, self.server.hub.subscribe()
        self.reply(200, kind="text/event-stream", stream=True)
        try:
            self.push(hub.snapshot(self.server.settings))
            while True:
                try:
                    self.push(channel.get(timeout=15))
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
        except (OSError, ValueError):
            pass
        finally:
            hub.unsubscribe(channel)

    def push(self, message):
        self.wfile.write(b"data: " + json.dumps(message).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self):
        if not self.allowed() or self.route() != "/action":
            return self.reply(404, b"Not found")
        try:
            length = min(int(self.headers.get("Content-Length", 0)), 1 << 16)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, OSError):
            return self.reply(400, b"Bad request")
        try:
            answer = self.act(body)
        except (OSError, ValueError) as exc:
            answer = {"ok": False, "message": str(exc)}
        return self.reply(200, json.dumps(answer).encode(), "application/json")

    def act(self, body):
        hub, host = self.server.hub, self.server.host
        settings = self.server.settings
        action = body.get("action")
        if action == "start":
            host.start(settings)
        elif action == "stop":
            host.stop()
        elif action in ("approve", "deny", "disconnect"):
            if action in ("approve", "deny"):
                hub.state["approve"] = None
                hub.publish({"type": "event", "event": {"event": "approve_done"}})
            if action == "deny" and hub.state["pair"] is not None:
                hub.state["pair"] = None
                hub.publish({"type": "event", "event": {"event": "pair_done", "ok": False}})
            host.send(action)
        elif action == "setting":
            name, value = body.get("name"), body.get("value")
            if name not in DEFAULTS:
                return {"ok": False, "message": "unknown setting"}
            if MAC and name == "touch" and not isinstance(value, bool):
                return {"ok": False, "message": "Touch Input must be on or off"}
            if name == "fps":
                value = max(10, min(int(value), 144))
            if name in ("touch", "autostart"):
                value = bool(value)
            if name in ("encoder", "display", "panel"):
                value = str(value)[:64]
            settings[name] = value
            save_settings(settings)
            if name == "autostart":
                set_autostart(value)
            hub.publish({"type": "settings", "settings": settings})
            if host.running() and name in ("touch", "encoder", "fps", "display"):
                # The host reads these at start, and the device learns some of them
                # (touch, for one) only when it connects. So restart, rather than
                # leave a switch that looks on and does nothing.
                hub.say("Restarting sharing to apply that. Reconnect your device if it does not on its own.")
                threading.Thread(target=host.restart, args=(settings,), daemon=True).start()
        elif action in ("usb_allow", "usb_ignore"):
            serial = str(body.get("serial", ""))
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", serial):
                return {"ok": False, "message": "unknown device"}
            hub.state["usb"] = None
            host.send(f"{action} {serial}")
        elif action == "open" and MAC and body.get("what") in MAC_SETTINGS:
            subprocess.Popen(["/usr/bin/open", MAC_SETTINGS[body["what"]]])
        elif action == "setup" and not MAC:
            def after():
                if host.running():
                    hub.say("Restarting sharing so your device can pick Extend.")
                    host.restart(settings)
            # While extending, the size the device asks for right now wins: its app can
            # ask for less than its panel, and that is the size that has to match.
            stream = hub.state.get("stream") or {}
            size = stream.get("panel", "") if stream.get("exact") is False else ""
            if not re.fullmatch(r"\d{3,5}x\d{3,5}", size):
                size = settings.get("panel", "")
            threading.Thread(target=setup_display, args=(hub, size, after), daemon=True).start()
        elif action == "arrange" and MAC:
            subprocess.Popen(["/usr/bin/open", MAC_SETTINGS["arrange"]])
        elif action == "arrange":
            subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:display"],
                             creationflags=subprocess.CREATE_NO_WINDOW)
        elif action == "quit":
            host.stop()
            threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
        elif action != "ping":
            return {"ok": False, "message": "unknown action"}
        self.server.seen = time.monotonic()
        return {"ok": True}


WINDOWS_ICON = os.path.join(os.path.dirname(HERE), "packaging", "windows", "extendx.ico")
START_MENU = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
                          "Programs", "ExtendX.lnk")


def add_to_start_menu(path=START_MENU):
    """Put ExtendX in the Start menu, with its own icon and no console window.

    Only when it is missing, so a shortcut the user renamed or moved is left alone.
    """
    if not os.environ.get("APPDATA") or os.path.exists(path):
        return False
    target = WINDOWED_PYTHON
    script = os.path.join(HERE, "extendx_ui.py")
    # PowerShell reads these from the environment, so no path is ever parsed as code.
    command = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:X_LINK); "
               "$s.TargetPath = $env:X_TARGET; $s.Arguments = '\"' + $env:X_SCRIPT + '\"'; "
               "$s.WorkingDirectory = $env:X_DIR; $s.IconLocation = $env:X_ICON + ',0'; "
               "$s.Description = 'Use a phone or tablet as a screen for this computer'; "
               "$s.Save()")
    environment = dict(os.environ, X_LINK=path, X_TARGET=target, X_SCRIPT=script,
                       X_DIR=os.path.dirname(HERE), X_ICON=WINDOWS_ICON)
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                       env=environment, capture_output=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return os.path.exists(path)


def open_window(url):
    """Show the page as its own window, so it reads as an app and not a browser tab."""
    if MAC:
        return open_mac_window(url)
    for exe in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge"), shutil.which("chrome"),
    ):
        if exe and os.path.isfile(exe):
            # No CREATE_NO_WINDOW here: it suppresses the window we are trying to show.
            subprocess.Popen([exe, f"--app={url}", "--window-size=520,860"])
            return True
    return webbrowser.open(url)


def open_mac_window(url):
    if MAC_APP:
        print(url, flush=True)      # ExtendX.app reads this and shows the page
        return True
    for app in ("Google Chrome", "Microsoft Edge", "Chromium"):
        if os.path.isdir(f"/Applications/{app}.app"):
            subprocess.Popen(["/usr/bin/open", "-na", app, "--args", f"--app={url}", "--window-size=520,860"])
            return True
    return webbrowser.open(url)


INSTANCE = os.path.join(STORE, "window.json")
MUTEX = "Local\\ExtendXWindow"


def claim_instance():
    """True if this is the only ExtendX window process for this user.

    A named mutex is the race-free signal; the file only says where the running
    one listens, so a second launch can bring its window back instead.
    """
    if MAC:
        import fcntl

        os.makedirs(STORE, exist_ok=True)
        claim_instance.handle = open(os.path.join(STORE, "window.lock"), "w")   # held for life
        try:
            fcntl.flock(claim_instance.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    claim_instance.handle = kernel32.CreateMutexW(None, False, MUTEX)   # held for life
    return kernel32.GetLastError() != 183                               # ALREADY_EXISTS


def remember_instance(port, token):
    os.makedirs(STORE, exist_ok=True)
    with open(INSTANCE, "w", encoding="utf-8") as handle:
        json.dump({"port": port, "token": token, "pid": os.getpid()}, handle)


def focus_window(title="ExtendX"):
    """Bring an open ExtendX window to the front. False if there is none."""
    if MAC:
        return False                # reach_running opens it again instead
    import ctypes

    user32 = ctypes.windll.user32
    window = user32.FindWindowW(None, title)
    if not window:
        return False
    user32.ShowWindow(window, 9)            # SW_RESTORE, in case it was minimised
    user32.SetForegroundWindow(window)      # allowed: the user just launched us
    return True


def reach_running():
    """Show the window of the ExtendX that is already running. False if it is gone."""
    if focus_window():
        return True
    try:
        with open(INSTANCE, encoding="utf-8") as handle:
            found = json.load(handle)
        port, token = int(found["port"]), str(found["token"])
    except (OSError, ValueError, KeyError):
        return False
    with socket.socket() as probe:          # is it really still listening?
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) != 0:
            return False
    return open_window(f"http://127.0.0.1:{port}/?t={token}")


def watchdog(server):
    """Close the window and sharing is still on? Leave it running, as GNOME does.

    With nothing shared and no window for a while, there is nothing to stay open for.
    """
    while True:
        time.sleep(5)
        quiet = time.monotonic() - server.seen > 40
        if quiet and not server.host.running() and not server.hub.listeners:
            os._exit(0)


def main():
    if sys.platform not in ("win32", "darwin"):
        sys.exit("ExtendX: this window is for Windows and macOS. On GNOME, run extendx_app.py.")
    if not claim_instance():
        if reach_running():
            return
        # The mutex outlived its window (a crash): carry on and take over.
    hub = Hub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.token = secrets.token_urlsafe(32)
    server.hub = hub
    server.settings = load_settings()
    server.host = Host(hub, server.settings)
    server.seen = time.monotonic()
    url = f"http://127.0.0.1:{server.server_port}/?t={server.token}"
    remember_instance(server.server_port, server.token)
    threading.Thread(target=add_to_start_menu, daemon=True).start()
    threading.Thread(target=watchdog, args=(server,), daemon=True).start()
    if not open_window(url):
        if sys.stdout:          # pythonw.exe has nowhere to print
            print("Open this address in a browser:", url)
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.host.stop()


if __name__ == "__main__":
    main()
