"""Extend or mirror a Windows display to Android over Wi-Fi or USB tethering."""
import argparse
import ctypes
import ipaddress
import math
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import uuid

import imageio_ffmpeg

import extendx_display as display
import extendx_protocol as protocol
import extendx_setup
from extendx_cursor import Cursor
from extendx_protocol import (
    DEFAULT_PORT, HEARTBEAT_TIMEOUT, MSG_FPS, MSG_KEYFRAME, MSG_MODE, MSG_PING, MSG_RESIZE,
    MSG_TOUCH, TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP, StreamSession, computer_name, discovery_loop,
    event, log,
)

# With --events the terminal is the desktop app, not a person, so approval arrives as a
# command on stdin. Only one device pairs at a time, so one gate is enough.
_approval = threading.Event()
_approved = False


def answer_approval(ok):
    global _approved
    _approved = ok
    _approval.set()


class IPv4Row(ctypes.Structure):
    """Windows IP Helper's MIB_IPADDRROW. Addresses are in network byte order."""

    _fields_ = [
        ("address", ctypes.c_ubyte * 4), ("index", ctypes.c_uint32),
        ("mask", ctypes.c_ubyte * 4), ("broadcast", ctypes.c_uint32),
        ("reassembly_size", ctypes.c_uint32), ("unused", ctypes.c_uint16),
        ("flags", ctypes.c_uint16),
    ]


def ipv4_interfaces():
    """Yield the index and IPv4 interface of each connected Windows adapter."""
    get_table = ctypes.windll.iphlpapi.GetIpAddrTable
    size = ctypes.c_uint32()
    if get_table(None, ctypes.byref(size), False) != 122:  # ERROR_INSUFFICIENT_BUFFER
        return
    table = ctypes.create_string_buffer(size.value)
    if get_table(table, ctypes.byref(size), False) != 0:
        return  # interface list changed between calls, retry on the next beacon
    count = ctypes.c_uint32.from_buffer(table).value
    for row in (IPv4Row * count).from_buffer(table, ctypes.sizeof(ctypes.c_uint32)):
        ip = ipaddress.IPv4Address(bytes(row.address))
        if ip.is_loopback or ip.is_unspecified or row.flags & 0x0048:  # disconnected or deleted
            continue
        mask = ipaddress.IPv4Address(bytes(row.mask))
        interface = ipaddress.IPv4Interface((ip, str(mask)))
        if 0 < interface.network.prefixlen < 31:
            yield row.index, interface


def broadcast_addresses():
    """Announce on each LAN even when Windows routes global broadcasts to a virtual NIC."""
    targets = {"255.255.255.255"}
    for _, interface in ipv4_interfaces():
        targets.add(str(interface.network.broadcast_address))
    return targets


def adapter_guid(index):
    api = ctypes.windll.iphlpapi
    luid = ctypes.c_uint64()
    guid = ctypes.create_string_buffer(16)
    if api.ConvertInterfaceIndexToLuid(index, ctypes.byref(luid)) == 0 and \
            api.ConvertInterfaceLuidToGuid(ctypes.byref(luid), guid) == 0:
        return "{" + str(uuid.UUID(bytes_le=guid.raw)) + "}"


def registry_text(path, name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet" + path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return ""


def tether_adapter(index):
    """Identify USB RNDIS/NCM by driver, independent of language and address range."""
    guid = adapter_guid(index)
    if not guid:
        return None
    net = r"\Control\Network\{4d36e972-e325-11ce-bfc1-08002be10318}"
    device = registry_text(net + rf"\{guid}\Connection", "PnpInstanceID")
    if not device.upper().startswith("USB\\"):
        return None
    service = registry_text(rf"\Enum\{device}", "Service").lower()
    if "rndis" in service or service in ("usbncm", "usbncmum", "usb8023", "usb80236"):
        return guid


def tether_interfaces():
    for index, interface in ipv4_interfaces():
        # Windows can assign a link-local address while Android starts DHCP.
        if interface.ip.is_link_local:
            continue
        guid = tether_adapter(index)
        if guid:
            yield guid, interface


def tether_targets(guid, interface):
    """Android runs DHCP on the cable. Send a unicast beacon as well as a broadcast."""
    targets = {str(interface.network.broadcast_address)}
    dhcp = registry_text(rf"\Services\Tcpip\Parameters\Interfaces\{guid}", "DhcpServer")
    try:
        peer = ipaddress.IPv4Address(dhcp)
    except ValueError:
        return targets
    if peer in interface.network and peer != interface.ip:
        targets.add(str(peer))
    return targets


def refresh_rate(monitor=None):
    """What the captured display runs at. Encoding faster than that only repeats frames."""
    if monitor is not None and monitor.refresh >= 10:
        return monitor.refresh
    user32 = ctypes.windll.user32
    user32.GetDC.restype = ctypes.c_void_p
    dc = ctypes.c_void_p(user32.GetDC(None))
    try:
        hz = ctypes.windll.gdi32.GetDeviceCaps(dc, 116)  # VREFRESH
        return hz if hz >= 10 else 60
    finally:
        user32.ReleaseDC(None, dc)


def extend_target(selector):
    """The virtual display the extended desktop is drawn on, or None if there is none."""
    if selector and selector.lower() not in ("auto", "extend"):
        chosen = display.find(selector)
        if chosen is not None and chosen.virtual and not chosen.primary:
            return chosen
        return None
    return next(iter(display.extendable()), None)


def automatic(selector):
    return not selector or selector.lower() in ("auto", "extend")


def extend_ready(selector):
    """True if the device can extend: a virtual display is on, or ExtendX can turn one on."""
    return extend_target(selector) is not None or (automatic(selector) and display.standby())


def extend_hint():
    """Say why extending is unavailable, naming a dormant driver when one is installed."""
    dormant = [d for d in display.displays(attached_only=False) if d.virtual and not d.attached]
    ours = [d for d in dormant if d.dedicated]
    if ours:
        return (f"{ours[0].driver} is installed but has no monitor on. Click Set Up in the "
                "ExtendX window, or run ExtendX.cmd --setup-display, to turn one on. "
                "Mirroring works meanwhile.")
    if dormant:
        return (f"Extending needs a virtual display that is on. {dormant[0].driver} is installed "
                "but all of its monitors are off. Turn one on in its control app and reconnect, "
                'or see "Extend on Windows" in the README. Mirroring works either way.')
    how = ("Click Set Up in the ExtendX window" if protocol.EVENTS
           else "Run ExtendX.cmd --setup-display")
    return ("Extending needs a virtual display driver, which Windows does not include. "
            f"{how} to install one, or see \"Extend on Windows\" in the README. "
            "Mirroring works without one.")


def driver_state(target, standby=False):
    """How far extending is from working: on, off (installed, no monitor) or missing."""
    if target or standby:
        return "on"
    if any(d.dedicated and not d.attached for d in display.displays(attached_only=False)):
        return "off"
    return "missing"


def mirror_target(selector):
    """The display to mirror. Anything but a monitor name means the primary one."""
    if selector and selector.lower() not in ("auto", "extend"):
        return display.find(selector)
    return display.primary()


def picture_size(source, width, height):
    """Fit the mirrored display into the device's box without upscaling or cropping."""
    sw, sh = source
    if min(sw, sh, width, height) < 2:
        raise ValueError("Invalid display size")
    # The app can ask for a portrait box when its startup preference is Extend.
    if (sw > sh) != (width > height):
        width, height = height, width
    factor = min(1.0, width / sw, height / sh, 2560 / max(sw, sh))
    return tuple(max(2, int(side * factor) // 2 * 2) for side in source)


def desktop_input(source, fps, draw_mouse=True, origin=(0, 0)):
    # gdigrab's origin is the primary display, so a monitor placed above or to the left
    # of it has negative coordinates. Explicit dimensions keep adjacent monitors out of
    # the picture.
    w, h = source
    x, y = origin
    return ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", str(int(draw_mouse)),
            "-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}", "-i", "desktop"]


def encoder_command(exe, source, size, fps, capture, encoder, usb=False, draw_mouse=True,
                    origin=(0, 0), output_idx=0):
    w, h = size
    scale = f"scale={w}:{h}:flags=bicubic"
    # Keep the first few repeats after motion so x264 can refine the last image.
    # Occasional duplicates after that let the capture watchdog detect a stall.
    software = f"{scale},format=yuv420p,mpdecimate=hi=0:lo=0:frac=0:keep=3:max={fps // 4}"
    command = [exe, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error"]
    if capture == "d3d11":
        # Desktop Duplication works with integrated graphics too. Only NVENC at
        # native size can consume the captured texture without a CPU-side copy.
        graph = (f"ddagrab=output_idx={output_idx}:framerate={fps}:"
                 f"draw_mouse={int(draw_mouse)}:dup_frames=1")
        if encoder == "x264":
            graph += f",hwdownload,format=bgra,{software}"
        elif size != source:
            graph += f",hwdownload,format=bgra,{scale},format=nv12"
        command += ["-filter_complex", graph + "[screen]", "-map", "[screen]"]
    else:
        command += desktop_input(source, fps, draw_mouse, origin)
        if encoder == "x264":
            command += ["-vf", software]
        elif size != source:
            command += ["-vf", scale, "-pix_fmt", "yuv420p"]

    # Allow finer text detail and more headroom for motion on the wired link.
    kbps = min(20000, 12000 * max(60, fps) // 60)
    quality = "19"
    if usb:
        kbps = min(64000, 40000 * max(60, fps) // 60)
        quality = "15"
    if encoder == "x264":
        # VBV replenishes per encoded frame with zerolatency. Forcing IDRs by
        # wall time after decimation drains it and progressively blurs a still
        # screen. Count actual pictures and allow a detailed full-screen IDR.
        buffer_kbits = kbps // (4 if usb else 5)
        command += ["-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
                    "-crf", quality, "-maxrate", f"{kbps}k", "-bufsize", f"{buffer_kbits}k",
                    "-x264-params", "repeat-headers=1:scenecut=0"]
    else:
        command += ["-c:v", "h264_nvenc", "-preset", "p2", "-tune", "ull",
                    "-zerolatency", "1", "-delay", "0", "-rc-lookahead", "0",
                    "-rc", "vbr", "-cq", quality, "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k",
                    "-bufsize", f"{kbps // 5}k"]
    # Read packet sizes before muxing. A delimiter-based reader would wait for
    # frame N+1 before handing frame N to Android, even when the link is idle.
    return command + ["-an", "-fps_mode", "passthrough", "-profile:v", "high", "-bf", "0",
                      "-g", str(fps), "-stats_mux_pre", "pipe:2",
                      "-stats_mux_pre_fmt", "EX {size} {key}", "-flush_packets", "1",
                      "-f", "h264", "pipe:1"]


def access_units(video, metadata):
    """One Annex B picture per FFmpeg packet, including all slices and parameter sets."""
    for line in metadata:
        if not line.startswith(b"EX "):
            continue  # FFmpeg diagnostics also go to stderr.
        _, length, flag = line.split()
        length = int(length)
        if not 0 < length <= 16 << 20 or flag not in (b"K", b"N"):
            raise ValueError("Invalid H.264 packet metadata")
        frame = video.read(length)
        if len(frame) != length:
            raise ValueError("Truncated H.264 frame")
        yield flag == b"K", frame


class Mouse:
    """One Android contact controls the left button. Ignore additional fingers."""

    def __init__(self, rect):
        # Desktop coordinates, so taps land on the right monitor in a multi-screen setup.
        self.left, self.top, self.width, self.height = rect
        self.slot = None

    def touch(self, action, slot, x, y):
        if action == TOUCH_DOWN:
            if self.slot is not None:
                return
        elif slot != self.slot or action not in (TOUCH_MOVE, TOUCH_UP):
            return
        if math.isfinite(x) and math.isfinite(y):
            px = self.left + round(max(0, min(x, 1)) * (self.width - 1))
            py = self.top + round(max(0, min(y, 1)) * (self.height - 1))
            positioned = ctypes.windll.user32.SetCursorPos(px, py)
            if action == TOUCH_DOWN and positioned:
                self.slot = slot
                ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
        if action == TOUCH_UP:
            self.release()

    def release(self):
        if self.slot is not None:
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
            self.slot = None


class WindowsSession(StreamSession):
    def __init__(self, sock, addr, args, usb=False):
        super().__init__(sock, addr, args)
        self.usb = usb
        self.codec = "h264"
        self.process = None
        self.reader = None
        self.mouse = None
        self.cursor = None
        self.source = None
        self.monitor = None        # the display being captured
        self.mirror = True         # extending draws on a virtual display instead
        self.want = (0, 0)         # the device's own panel, which extending matches
        self.restore = None        # (display, mode) to put back when the device leaves
        self.turned_on = None      # the virtual display ExtendX turned on, to turn off again
        self.output_idx = None     # this display's DXGI output, if Duplication can reach it
        self.panel_hint = False    # said once if the display cannot match the device exactly
        self.settled = time.monotonic()
        self.capture_size = None
        self.capture_ready = threading.Event()
        self.backend = None
        self.requested_fps = 60
        self.captured = 0
        self.stats_start = None
        self.last_key = 0

    def _approve_pairing(self, name):
        access = "view and control" if self.args.allow_input else "view"
        what = "mirror this screen" if self.mirror else "add a screen"
        if protocol.EVENTS:
            # The app shows the question and answers with approve or deny.
            _approval.clear()
            event("approve_request", name=name, address=self.addr[0], access=access,
                  mode=self.mode_name())
            log(f'Waiting for approval to let "{name}" ({self.addr[0]}) {access} and {what}')
            if not _approval.wait(120) or not _approved:
                raise RuntimeError("Pairing declined or timed out on the computer.")
            return
        import msvcrt

        if not sys.stdin.isatty():
            raise RuntimeError("Open ExtendX in a terminal to approve a new device.")
        while msvcrt.kbhit():
            msvcrt.getwch()
        log(f'Allow "{name}" ({self.addr[0]}) to {access} and {what}? Press Y or N.')
        deadline = time.monotonic() + 60
        while self.alive and time.monotonic() < deadline:
            if msvcrt.kbhit():
                key = msvcrt.getwch().lower()
                if key == "y":
                    return
                if key in ("n", "\x1b"):
                    break
            time.sleep(0.05)
        raise RuntimeError("Pairing declined or timed out on the computer.")

    def _request_keyframe(self):
        # Each IDR carries the parameter sets a decoder needs to resume.
        self.need_key = True

    def _read_video(self, proc, size):
        try:
            for key, frame in access_units(proc.stdout, proc.stderr):
                if not self.alive or self.process is not proc:
                    return
                self.captured += 1
                # Python 3.12 monotonic() on Windows can repeat for 15.6 ms.
                self._deliver(key, time.perf_counter_ns() // 1000, frame, size)
                if key and not self.need_key:
                    self.last_key = time.monotonic()
                    self.capture_ready.set()
        except (OSError, ValueError) as exc:
            if self.alive and self.process is proc:
                log("Capture error:", exc)
        finally:
            if self.process is proc and self.alive:
                self.capture_ready.set()
                if self.header_sent and self.first_frame.is_set():
                    log("Screen capture stopped. Reconnect from the unlocked desktop.")
                    self.close()

    def _stop_capture(self):
        proc, self.process = self.process, None
        if proc is not None:
            proc.kill()
            proc.wait()
            self.reader.join()
            proc.stdout.close()
            proc.stderr.close()

    def _backends(self):
        # ddagrab counts outputs within DXGI adapter 0 and ignores a request for another
        # adapter, so Duplication can only reach a display that adapter 0 owns. Anything
        # else, such as a virtual display on an adapter of its own, falls back to GDI.
        duplication = self.args.capture == "auto" and self.output_idx is not None
        captures = ("d3d11", "gdi") if duplication else ("gdi",)
        encoders = ("nvenc", "x264") if self.args.encoder == "auto" else (self.args.encoder,)
        choices = [(capture, encoder) for encoder in encoders for capture in captures]
        if self.backend in choices:
            return choices[choices.index(self.backend):]
        return choices

    def _rate(self):
        return max(10, min(self.requested_fps, self.args.fps, refresh_rate(self.monitor)))

    def mode_name(self):
        return "mirror" if self.mirror else "extend"

    def _origin(self):
        return (self.monitor.x, self.monitor.y) if self.monitor else (0, 0)

    def _claim_extend(self, target, mode):
        """Size a virtual display to the device's panel and remember how to put it back."""
        width, height, hz = mode
        if self.restore is None and target.width >= 2:
            self.restore = target.name, (target.width, target.height, target.refresh)
        state = target
        if (target.width, target.height) != (width, height):
            state = display.set_mode(target, width, height, hz)
            if state is None:
                log(f"Windows refused {width}x{height} on {target.name[4:]}.")
                return False
        self.monitor = state
        # Extending never scales: the display already is the size the device asked for.
        self.source = self.size = state.size
        if not self.panel_hint and self.want not in (state.size, state.size[::-1]):
            self.panel_hint = True
            # The driver reads a fixed list of sizes, so the device's own size has to
            # be in it. Adding it is the difference between native and near enough.
            log(f"{target.driver} offers no {self.want[0]}x{self.want[1]} mode, so your device "
                f"scales {state.width}x{state.height}. " +
                ("Click Set Up Again in the ExtendX window to add it." if protocol.EVENTS else
                 f"To add it, stop the host and run: "
                 f"ExtendX.cmd --setup-display --panel {self.want[0]}x{self.want[1]}"))
        return True

    def _turn_on(self):
        """Turn on the virtual display for this device. It goes off again when it leaves."""
        target = display.turn_on()
        if target is not None:
            self.turned_on = target.name
            self.settled = time.monotonic()
            log(f"Turned on {target.label()} for extending.")
        return target

    def _release_extend(self):
        """Put the virtual display back the way the user had it."""
        claim, self.restore = self.restore, None
        turned_on, self.turned_on = self.turned_on, None
        if turned_on:
            # It was off before this device came, so windows go back to the real screen.
            current = display.find(turned_on)
            if current is not None and display.turn_off(current):
                log(f"Turned {current.label()} off again.")
            return
        if claim is None:
            return
        name, (width, height, hz) = claim
        current = display.find(name)
        if current is not None and current.size != (width, height):
            display.set_mode(current, width, height, hz)

    def _select_source(self, want):
        """Choose the display to capture and the stream size for the current mode.

        Falls back to mirroring, with a reason, when extending is not possible.
        """
        self.want = want
        width, height = want
        if not self.mirror:
            target = extend_target(self.args.display)
            if target is None and automatic(self.args.display):
                target = self._turn_on()
            mode = display.best_mode(target.name, width, height, self._rate()) if target else None
            if mode is None:
                self.mirror = True
                log(extend_hint() if target is None else
                    f"{target.label()} offers no usable resolution. Mirroring instead.")
            elif self._claim_extend(target, mode):
                self.output_idx = self._duplication_output(self.monitor)
                self.settled = time.monotonic()
                return
            else:
                self.mirror = True
        self._release_extend()
        monitor = mirror_target(self.args.display)
        if monitor is None:
            raise RuntimeError(f"No display matches --display {self.args.display}.")
        self.monitor = monitor
        self.source = monitor.size
        self.size = picture_size(self.source, width, height)
        self.output_idx = self._duplication_output(monitor)
        self.settled = time.monotonic()

    @staticmethod
    def _duplication_output(monitor):
        """The display's output index on DXGI adapter 0, or None if it is not there.

        ddagrab only reaches adapter 0. An indirect (IddCx) virtual display is drawn by
        the real graphics card, so it usually shows up as one of that card's outputs and
        is captured as fast as a real screen; GDI is slower and tears.
        """
        found = display.dxgi_outputs().get(monitor.name)
        return found[1] if found and found[0] == 0 else None

    def _start_capture(self, size):
        self._stop_capture()
        # The reader has stopped, so only pictures from the old encoder remain.
        # Make room for the new IDR even if the sender is waiting for an ACK.
        while True:
            try:
                self.out_q.get_nowait()
            except queue.Empty:
                break
        self.capture_size = size
        self.fps = self._rate()
        # Give a late ACK up to one frame (at most 8 ms) to free a queue slot.
        # Dropping even one predicted frame costs the rest of its GOP.
        self.enqueue_timeout = min(0.008, 1 / self.fps)
        for capture, encoder in self._backends():
            if not self.alive:
                raise ConnectionError("Device disconnected")
            self.need_key = True
            self.capture_ready.clear()
            self.first_frame.clear()
            self.last_sample = time.monotonic()
            cmd = encoder_command(self.args.ffmpeg, self.source, size, self.fps, capture, encoder,
                                  self.usb, self.cursor is None, self._origin(),
                                  self.output_idx or 0)
            self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
            self.reader = threading.Thread(target=self._read_video, args=(self.process, size), daemon=True)
            self.reader.start()
            if self.capture_ready.wait(4) and self.first_frame.is_set():
                self.backend = capture, encoder
                method = "Desktop Duplication" if capture == "d3d11" else "GDI"
                codec = "CPU x264" if encoder == "x264" else "NVENC"
                link = "USB tethering" if self.usb else "LAN"
                doing = "Mirroring" if self.mirror else "Extending onto"
                where = self.monitor.name[4:] if self.monitor else "the desktop"
                log(f"{doing} {where} at {size[0]}x{size[1]}, up to {self.fps} fps "
                    f"({method} + {codec}, {link})")
                exact = self.mirror or self.want in ((0, 0), size, size[::-1])
                event("streaming", mode=self.mode_name(), width=size[0], height=size[1],
                      fps=self.fps, capture=method, encoder=codec, link=link, display=where,
                      exact=exact, panel=f"{self.want[0]}x{self.want[1]}")
                self.stats_start = time.monotonic(), self.captured, self.stats["sent"]
                return
            self._stop_capture()
            log(f"Capture unavailable ({capture} + {encoder})")
        raise RuntimeError("Could not start screen capture. Unlock the PC and check your graphics driver.")

    def report_stats(self):
        start, captured, sent = self.stats_start
        now = time.monotonic()
        elapsed = now - start
        if elapsed < 3:
            return
        frames, delivered = self.captured, self.stats["sent"]
        self.stats_start = now, frames, delivered
        samples = self.rtt.copy()
        self.rtt.clear()
        ack = f"{sum(samples) / len(samples):.0f} ms" if samples else "n/a"
        log(f"Encoded {(frames - captured) / elapsed:.1f} fps, sent {(delivered - sent) / elapsed:.1f} fps, "
            f"average frame ACK {ack}")

    def _inputs(self, rest):
        for typ, action, slot, x, y in self._messages(rest):
            if typ == MSG_TOUCH and self.mouse:
                self.mouse.touch(action, slot, x, y)
            elif typ in (MSG_PING, MSG_KEYFRAME):
                if typ == MSG_KEYFRAME:
                    self._request_keyframe()
                # A still desktop might be many seconds from the next IDR.
                # Restart on the control thread if recovery is still pending.
                if self.need_key and time.monotonic() - self.last_key >= 1:
                    self._start_capture(self.capture_size)
            elif typ == MSG_MODE:
                # x: 0 extend, 1 mirror. One-window mode needs GNOME and is not offered.
                if x < 1.5 and (x >= 0.5) != self.mirror:
                    self.mirror = x >= 0.5
                    log(f"Switching to {self.mode_name()} mode")
                    self._switch(self.want)
            elif typ == MSG_RESIZE and 200 <= x <= 16384 and 200 <= y <= 16384:
                if self.mirror:
                    size = picture_size(self.source, int(x), int(y))
                    if size != self.capture_size:
                        self._start_capture(size)
                elif (int(x), int(y)) != self.want:
                    # Extending answers a resize by resizing the display itself, so the
                    # device gets real pixels instead of a scaled picture.
                    self._switch((int(x), int(y)))
            elif typ == MSG_FPS and math.isfinite(x):
                self.requested_fps = int(x)
                if self._rate() != self.fps:
                    self._start_capture(self.capture_size)

    def _switch(self, want):
        """Change mode or size on a live connection. The device learns the new size
        from the next frame, so only the capture has to restart."""
        before = self.size, self.monitor
        self._select_source(want)
        if self.mouse:
            self.mouse = Mouse(self.monitor.rect)
        if (self.size, self.monitor) != before or self.size != self.capture_size:
            self._start_capture(self.size)

    def run(self):
        try:
            hello, rest = self._read_hello()
            if "h264" not in hello.get("codecs", ["h264"]):
                raise ValueError("Windows mirroring requires an H.264 decoder.")
            # The device says which mode it wants; extending needs a virtual display.
            # Settle this before pairing, so the approval prompt names what is shared.
            can_extend = bool(self.args.extend and extend_ready(self.args.display))
            self.mirror = hello.get("mode", "extend") != "extend" or not can_extend
            rest = self._authenticate(hello, rest)
            self.acks = bool(hello.get("acks"))
            self.heartbeat = bool(hello.get("heartbeat"))
            self.sock.settimeout(HEARTBEAT_TIMEOUT if self.heartbeat else 15)
            self.requested_fps = int(hello.get("fps", 60))
            self._select_source((int(hello["width"]), int(hello["height"])))
            if self.args.allow_input:
                self.mouse = Mouse(self.monitor.rect)
            if hello.get("cursor") and Cursor.available():
                self.cursor = Cursor(self)
            self._start_capture(self.size)
            self._send_line({"v": 1, "codec": self.codec, "width": self.size[0], "height": self.size[1],
                             "mode": self.mode_name(),
                             "modes": ["extend", "mirror"] if can_extend else ["mirror"],
                             "touch": self.mouse is not None,
                             "keys": False, "audio": False, "rotate": False})
            self.header_sent = True
            panel = (int(hello["width"]), int(hello["height"]))
            event("connecting", name=hello.get("name", "device"), address=self.addr[0],
                  width=self.size[0], height=self.size[1], mode=self.mode_name(),
                  can_extend=can_extend, panel=f"{max(panel)}x{min(panel)}")
            self.last_rx = time.monotonic()
            threading.Thread(target=self._sender, daemon=True).start()
            if self.cursor:
                threading.Thread(target=self.cursor.run, daemon=True).start()
            self._inputs(rest)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, OverflowError) as exc:
            if self.alive:
                log("Session ended:", exc)
                event("error", message=str(exc))
                if not self.header_sent:
                    try:
                        self._send_line({"v": 1, "error": str(exc)})
                    except OSError:
                        pass
        finally:
            self.close()
            if self.mouse:
                self.mouse.release()
            self._stop_capture()
            self._release_extend()
            event("disconnected", address=self.addr[0])
            log(f"{self.addr[0]} disconnected")

    def close(self):
        self._close_transport()
        self.capture_ready.set()


def serve(args):
    if not args.usb:
        return serve_network(args)
    while True:
        tether = next(tether_interfaces(), None)
        if tether is None:
            log("Waiting for USB tethering. Connect the cable and enable USB tethering on Android.")
            while tether is None:
                time.sleep(1)
                tether = next(tether_interfaces(), None)
        try:
            serve_network(args, tether)
        except OSError:
            if tether in tether_interfaces():
                raise
        log("USB tethering disconnected or the address changed.")


def _commands(current):
    """--events: one command per line on stdin. EOF means the app went away, so stop."""
    for line in sys.stdin:
        command = line.strip()
        if command == "approve":
            answer_approval(True)
        elif command == "deny":
            answer_approval(False)
            pending = protocol._pairing_session
            if pending is not None:
                pending.close()
        elif command == "disconnect":
            session = current()
            if session is not None:
                session.close()
    os._exit(0)


def serve_network(args, tether=None):
    stop = threading.Event()
    session = worker = None
    bind_ip = str(tether[1].ip) if tether else ""
    targets = (lambda: tether_targets(*tether)) if tether else broadcast_addresses
    with socket.socket() as server:
        server.bind((bind_ip, args.port))
        server.listen(2)
        server.settimeout(0.5)
        discovery = threading.Thread(target=discovery_loop, args=(args.port, stop, targets, bind_ip), daemon=True)
        discovery.start()
        log(f"ExtendX on {computer_name()} (TCP {args.port}). Press Ctrl+C to stop.")
        if tether:
            log(f"USB tethering only. Connect by IP: {bind_ip}")
        else:
            for index, interface in ipv4_interfaces():
                label = "USB tethering" if tether_adapter(index) else "Network"
                log(f"  {label} - Connect by IP: {interface.ip}")
        for monitor in display.displays():
            log(f"  Display - {monitor.label()}")
        target = extend_target(args.display) if args.extend else None
        standby = bool(args.extend and not target and automatic(args.display)
                       and display.standby())
        if target:
            log(f"Can extend onto {target.label()}. Pick Extend or Mirror on the device.")
        elif standby:
            log("Can extend: the virtual display turns on when your device picks Extend, "
                "and off again when it leaves.")
        elif args.extend:
            log(extend_hint())
        log("Touch controls the mouse." if args.allow_input else "View only. Use --allow-input to enable touch.")
        event("ready", port=args.port, host=computer_name(), usb=bool(tether),
              addresses=[{"ip": str(interface.ip),
                          "usb": bool(tether) or bool(tether_adapter(index))}
                         for index, interface in ([(0, tether[1])] if tether
                                                  else ipv4_interfaces())],
              displays=[{"name": m.name, "short": m.name[4:], "label": m.label(), "width": m.width,
                         "height": m.height, "primary": m.primary, "virtual": m.virtual}
                        for m in display.displays()],
              extend=bool(target or standby),
              extend_onto=target.label() if target else
              ("a virtual display that turns on while you extend" if standby else ""),
              driver=driver_state(target, standby) if args.extend else "disabled",
              hint="" if target or standby else (extend_hint() if args.extend else ""))
        if protocol.EVENTS:
            threading.Thread(target=_commands, args=(lambda: session,), daemon=True).start()
        try:
            while True:
                if tether and tether not in tether_interfaces():
                    return  # Rebind after a cable reconnect, even if DHCP changes the IP.
                if session and session.header_sent and session.alive:
                    if args.stats:
                        session.report_stats()
                    # Give a mode change time to land before judging the display gone.
                    current = display.find(session.monitor.name) if session.monitor else None
                    changed = time.monotonic() - session.settled > 2 and (
                        current is None or current.size != session.source)
                    if changed or time.monotonic() - session.last_sample > 8:
                        log("The display changed or capture stalled. Reconnect to resume.")
                        session.close()
                try:
                    sock, addr = server.accept()
                except socket.timeout:
                    continue
                if tether and ipaddress.IPv4Address(addr[0]) not in tether[1].network:
                    sock.close()
                    continue
                if worker and worker.is_alive():
                    with sock:
                        try:
                            sock.sendall(b'{"v":1,"error":"Another device is connected to this PC."}\n')
                        except OSError:
                            pass
                    continue
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                local_ip = sock.getsockname()[0]
                usb = bool(tether) or any(local_ip == str(iface.ip) for _, iface in tether_interfaces())
                session = WindowsSession(sock, addr, args, usb)
                worker = threading.Thread(target=session.run)
                worker.start()
        finally:
            stop.set()
            if session:
                session.close()
                worker.join()
            discovery.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--name", default="", help="computer name shown on the device")
    parser.add_argument("--usb", action="store_true",
                        help="wait for Android USB tethering and use only the wired connection")
    parser.add_argument("--fps", type=int, default=120, help="maximum frame rate (10-144, default 120)")
    parser.add_argument("--encoder", choices=("x264", "auto", "nvenc"), default="x264",
                        help="CPU x264 by default. Auto tries NVIDIA first and falls back to x264")
    parser.add_argument("--capture", choices=("auto", "gdi"), default="auto",
                        help="prefer Desktop Duplication or force GDI compatibility mode")
    parser.add_argument("--stats", action="store_true", help="show encode and send rates and frame ACK times")
    parser.add_argument("--allow-input", action="store_true", help="map taps and drags to the mouse")
    parser.add_argument("--display", default="auto",
                        help="which display to use: auto, primary, DISPLAY2, 2, or part of its name")
    parser.add_argument("--no-extend", dest="extend", action="store_false",
                        help="mirror only, even when a virtual display is available")
    parser.add_argument("--setup-display", action="store_true",
                        help="install a virtual display driver so this host can extend, then exit")
    parser.add_argument("--events", action="store_true",
                        help="machine-readable status on stdout and commands on stdin (desktop app)")
    extendx_setup.add_arguments(parser.add_argument_group(
        "display setup", "only with --setup-display"))
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Run this host on Windows 10 or 11.")
    if not 1 <= args.port <= 65535 or not 10 <= args.fps <= 144:
        parser.error("Use a port from 1 to 65535 and a frame rate from 10 to 144.")
    # Capture and taps use physical pixels, including at 125% or 150% scaling.
    user32 = ctypes.windll.user32
    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    else:
        user32.SetProcessDPIAware()
    if args.setup_display:
        try:
            return extendx_setup.run(args)
        except extendx_setup.Refused as exc:
            sys.exit(f"ExtendX setup: {exc}")
    # Resolve --display now, while there is still a terminal to complain to.
    args.display = args.display.strip() or "auto"
    if args.display.lower() not in ("auto", "extend") and display.find(args.display) is None:
        known = ", ".join(d.name[4:] for d in display.displays()) or "none"
        parser.error(f"No display matches --display {args.display}. Attached: {known}.")
    protocol.EVENTS = args.events
    protocol.HOST_NAME = args.name.strip()[:64]
    try:
        args.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        serve(args)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as exc:
        sys.exit(f"ExtendX: {exc}")


if __name__ == "__main__":
    main()
