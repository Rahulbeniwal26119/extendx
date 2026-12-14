"""The device's files in the computer's file manager, while it is connected.

The device answers file requests over the encrypted session it already has with the host
(USB cable or network), so this works alongside the display. Here those requests become a
small WebDAV server on 127.0.0.1, which GNOME Files opens through gvfs (dav://).

Wire format, inside the session:
  host -> device: a frame with FLAG_FILE; payload = u32 id, u32 json length, JSON request,
                  then raw data (the bytes of a write).
  device -> host: MSG_FILE as ">BBBII" (type, 0, 0, id, length), then length bytes:
                  u32 json length, JSON answer, raw data (the bytes of a read).
  device -> host: MSG_FILES (INPUT_FMT), x = 1 when the person shares files, 0 when not.

Requests: {"op": "stat"|"list"|"read"|"write"|"mkdir"|"delete"|"move"|"copy"|"space", "path", ...}
Answers: {"ok": true, ...} or {"error": "notfound"|"exists"|"denied"|"notdir"|"isdir"|"io"|"off"}
An entry is {"n": name, "d": is a folder, "s": size, "m": modified (ms since 1970)}.

Only this computer can reach the server: it listens on 127.0.0.1, and every path starts with
a random token minted per connection, so other local users can't guess the address.
"""
import email.utils
import html
import http.server
import json
import posixpath
import secrets
import shutil
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from xml.etree import ElementTree as ET

CHUNK = 256 * 1024      # bytes per read or write request: short enough not to hold up video
WINDOW = 8              # requests in flight while copying: each one waits on the device's
                        # storage, which is slow to answer (see FileServer.kt)
TIMEOUT = 30.0

DAV = "DAV:"
ET.register_namespace("D", DAV)


class FileError(Exception):
    STATUS = {"notfound": 404, "exists": 412, "denied": 403, "notdir": 409, "isdir": 405,
              "off": 503, "gone": 503, "timeout": 504}

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code

    @property
    def status(self):
        return self.STATUS.get(self.code, 500)


class Pending:
    def __init__(self):
        self.done = threading.Event()
        self.meta = None
        self.data = b""

    def result(self, timeout=TIMEOUT):
        if not self.done.wait(timeout):
            raise FileError("timeout", "the device took too long to answer")
        if self.meta is None:
            raise FileError("gone", "the device disconnected")
        err = self.meta.get("error")
        if err:
            raise FileError(err, self.meta.get("message", ""))
        return self.meta, self.data


class FileBridge:
    """Requests to the device's files and their answers. [send] puts one request frame on
    the session; the session hands answers to on_reply()."""

    def __init__(self, send):
        self.send = send
        self.lock = threading.Lock()
        self.pending = {}
        self.next_id = 1
        self.alive = True

    def request(self, op, data=b"", **args):
        p = Pending()
        with self.lock:
            if not self.alive:
                raise FileError("gone")
            rid = self.next_id
            self.next_id = self.next_id % 0xFFFFFFFF + 1
            self.pending[rid] = p
        body = json.dumps({"op": op, **args}).encode()
        try:
            self.send(struct.pack(">II", rid, len(body)) + body + data)
        except OSError:
            self._drop(rid)
            raise FileError("gone") from None
        return rid, p

    def call(self, op, data=b"", timeout=TIMEOUT, **args):
        rid, p = self.request(op, data, **args)
        try:
            return p.result(timeout)
        finally:
            self._drop(rid)

    def _drop(self, rid):
        with self.lock:
            self.pending.pop(rid, None)

    def on_reply(self, rid, body):
        with self.lock:
            p = self.pending.pop(rid, None)
        if p is None or len(body) < 4:
            return
        n = struct.unpack_from(">I", body)[0]
        try:
            meta = json.loads(body[4:4 + n])
        except ValueError:
            meta = {"error": "io", "message": "unreadable answer"}
        p.meta = meta if isinstance(meta, dict) else {"error": "io"}
        p.data = body[4 + n:]
        p.done.set()

    def close(self):
        with self.lock:
            self.alive = False
            pending, self.pending = self.pending, {}
        for p in pending.values():
            p.done.set()       # meta stays None: "the device disconnected"


def clean_path(path):
    """A URL path below the token -> a device path like "/DCIM/Camera", or None if it
    tries to leave the shared storage."""
    parts = []
    for part in urllib.parse.unquote(path).split("/"):
        if part in ("", "."):
            continue
        if part == ".." or "\0" in part:
            return None
        parts.append(part)
    return "/" + "/".join(parts)


def _http_date(ms):
    return email.utils.formatdate(ms / 1000, usegmt=True)


def _iso_date(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


class DavHandler(http.server.BaseHTTPRequestHandler):
    """WebDAV class 1: enough for GNOME Files to browse, open, copy, rename and delete."""
    protocol_version = "HTTP/1.1"
    server_version = "ExtendX"
    sys_version = ""
    bridge = None          # FileBridge (set per server)
    token = ""
    label = "Device"

    def log_message(self, fmt, *a):
        pass

    # --- helpers
    def _device_path(self, raw=None):
        url = urllib.parse.urlsplit(raw if raw is not None else self.path)
        prefix = f"/{self.token}"
        if url.path != prefix and not url.path.startswith(prefix + "/"):
            return None
        return clean_path(url.path[len(prefix):])

    def _href(self, path, is_dir):
        href = f"/{self.token}" + urllib.parse.quote(path)
        return href if not is_dir or href.endswith("/") else href + "/"

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        if status != 204 and status != 304:
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _fail(self, e):
        self._send(e.status, (str(e) + "\n").encode())

    def _drain(self):
        """Read and discard a request body we don't use (keeps the connection usable)."""
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:
            got = self.rfile.read(min(n, 65536))
            if not got:
                break
            n -= len(got)

    def _body_chunks(self):
        """The request body in pieces, plain or chunked."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            buf = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    break
                data = self.rfile.read(size)
                self.rfile.readline()
                buf += data
                while len(buf) >= CHUNK:
                    yield buf[:CHUNK]
                    buf = buf[CHUNK:]
            if buf:
                yield buf
            return
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:
            data = self.rfile.read(min(n, CHUNK))
            if not data:
                raise FileError("io", "upload ended early")
            n -= len(data)
            yield data

    def _stat(self, path):
        meta, _ = self.bridge.call("stat", path=path)
        return meta["entry"]

    def _target(self):
        dest = self.headers.get("Destination")
        if not dest:
            return None
        return self._device_path(dest)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except FileError as e:
            try:
                self._fail(e)
            except OSError:
                self.close_connection = True
        except (ValueError, KeyError, TypeError):
            try:
                self._send(400, b"bad request\n")
            except OSError:
                pass
            self.close_connection = True

    # --- methods
    def do_OPTIONS(self):
        self._send(200, headers=(("DAV", "1"), ("MS-Author-Via", "DAV"), (
            "Allow", "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, MKCOL, MOVE, COPY")))

    def do_PROPFIND(self):
        path = self._device_path()
        self._drain()
        if path is None:
            return self._send(404)
        depth = self.headers.get("Depth", "1")
        entry = self._stat(path)
        items = [(path, entry)]
        if entry["d"] and depth != "0":
            meta, _ = self.bridge.call("list", path=path)
            for e in sorted(meta["entries"], key=lambda e: (not e["d"], e["n"].lower())):
                items.append((posixpath.join(path, e["n"]), e))
        space = None
        if path == "/":
            try:
                space = self.bridge.call("space", path="/")[0]
            except FileError:
                pass
        ms = ET.Element(f"{{{DAV}}}multistatus")
        for p, e in items:
            resp = ET.SubElement(ms, f"{{{DAV}}}response")
            ET.SubElement(resp, f"{{{DAV}}}href").text = self._href(p, e["d"])
            ps = ET.SubElement(resp, f"{{{DAV}}}propstat")
            prop = ET.SubElement(ps, f"{{{DAV}}}prop")
            name = self.label if p == "/" else e["n"]
            ET.SubElement(prop, f"{{{DAV}}}displayname").text = name
            rt = ET.SubElement(prop, f"{{{DAV}}}resourcetype")
            if e["d"]:
                ET.SubElement(rt, f"{{{DAV}}}collection")
            else:
                ET.SubElement(prop, f"{{{DAV}}}getcontentlength").text = str(e["s"])
                ET.SubElement(prop, f"{{{DAV}}}getcontenttype").text = "application/octet-stream"
            ET.SubElement(prop, f"{{{DAV}}}getlastmodified").text = _http_date(e["m"])
            ET.SubElement(prop, f"{{{DAV}}}creationdate").text = _iso_date(e["m"])
            ET.SubElement(prop, f"{{{DAV}}}getetag").text = f'"{e["s"]:x}-{e["m"]:x}"'
            if space is not None and p == "/":
                ET.SubElement(prop, f"{{{DAV}}}quota-available-bytes").text = str(space["free"])
                ET.SubElement(prop, f"{{{DAV}}}quota-used-bytes").text = str(space["total"] - space["free"])
            ET.SubElement(ps, f"{{{DAV}}}status").text = "HTTP/1.1 200 OK"
        body = b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ms)
        self._send(207, body, 'application/xml; charset="utf-8"')

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self._device_path()
        if path is None:
            return self._send(404)
        entry = self._stat(path)
        if entry["d"]:
            return self._listing(path)
        size = entry["s"]
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes=") and "," not in rng and size > 0:
            a, _, b = rng[6:].strip().partition("-")
            if a:
                start, end = int(a), min(int(b), size - 1) if b else size - 1
            elif b:
                start, end = max(0, size - int(b)), size - 1
            if start > end or start >= size:
                return self._send(416, headers=(("Content-Range", f"bytes */{size}"),))
            status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Last-Modified", _http_date(entry["m"]))
        self.send_header("ETag", f'"{entry["s"]:x}-{entry["m"]:x}"')
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD" or length == 0:
            return
        # Keep a few reads in flight: one at a time waits a round trip for every chunk.
        inflight = []
        offset, stop = start, end + 1
        try:
            while offset < stop or inflight:
                while offset < stop and len(inflight) < WINDOW:
                    n = min(CHUNK, stop - offset)
                    inflight.append(self.bridge.request("read", path=path, offset=offset, length=n))
                    offset += n
                rid, p = inflight.pop(0)
                try:
                    _, data = p.result()
                finally:
                    self.bridge._drop(rid)
                if not data:
                    raise FileError("io", "the file got shorter while reading")
                self.wfile.write(data)
        except (FileError, OSError):
            # Headers are out: the only way to report it now is to cut the connection.
            self.close_connection = True
        finally:
            for rid, _ in inflight:
                self.bridge._drop(rid)

    def _listing(self, path):
        meta, _ = self.bridge.call("list", path=path)
        rows = [f'<li><a href="{html.escape(self._href(posixpath.join(path, e["n"]), e["d"]))}">'
                f'{html.escape(e["n"])}{"/" if e["d"] else ""}</a></li>'
                for e in sorted(meta["entries"], key=lambda e: (not e["d"], e["n"].lower()))]
        body = (f"<!DOCTYPE html><meta charset=utf-8><title>{html.escape(self.label)}</title>"
                f"<h1>{html.escape(self.label)} {html.escape(path)}</h1><ul>{''.join(rows)}</ul>").encode()
        self._send(200, body, "text/html; charset=utf-8")

    def do_PUT(self):
        path = self._device_path()
        if path is None or path == "/":
            self._drain()
            return self._send(403)
        existed = True
        try:
            if self._stat(path)["d"]:
                self._drain()
                return self._send(405)
        except FileError as e:
            if e.code != "notfound":
                raise
            existed = False
        # Write next to it, then swap it in: an interrupted copy never leaves half a file
        # under the real name.
        part = posixpath.join(posixpath.dirname(path), f".{posixpath.basename(path)}.extendx-part")
        offset = 0
        inflight = []
        try:
            self.bridge.call("write", path=part, offset=0, truncate=True)
            # Pieces go out back to back; each answer only says it was written.
            for data in self._body_chunks():
                if len(inflight) >= WINDOW:
                    self._finish(inflight.pop(0))
                inflight.append(self.bridge.request("write", data, path=part, offset=offset))
                offset += len(data)
            while inflight:
                self._finish(inflight.pop(0))
            self.bridge.call("move", path=part, to=path, overwrite=True)
        except (FileError, OSError):
            for rid, _ in inflight:
                self.bridge._drop(rid)
            try:
                self.bridge.call("delete", path=part, timeout=5)
            except FileError:
                pass
            raise
        self._send(204 if existed else 201)

    def _finish(self, pending):
        rid, p = pending
        try:
            p.result()
        finally:
            self.bridge._drop(rid)

    def do_DELETE(self):
        path = self._device_path()
        self._drain()
        if path is None or path == "/":
            return self._send(403)
        self.bridge.call("delete", path=path, timeout=120)
        self._send(204)

    def do_MKCOL(self):
        path = self._device_path()
        if int(self.headers.get("Content-Length") or 0):
            self._drain()
            return self._send(415)
        if path is None or path == "/":
            return self._send(405)
        try:
            self.bridge.call("mkdir", path=path)
        except FileError as e:
            if e.code == "exists":
                return self._send(405)
            if e.code == "notfound":
                return self._send(409)
            raise
        self._send(201)

    def _move_or_copy(self, op):
        path, dest = self._device_path(), self._target()
        self._drain()
        if path is None or dest is None or path == "/" or dest == "/":
            return self._send(403)
        if dest == path or dest.startswith(path.rstrip("/") + "/"):
            return self._send(403)
        overwrite = (self.headers.get("Overwrite") or "T").upper() != "F"
        try:
            self._stat(dest)
            existed = True
        except FileError as e:
            if e.code != "notfound":
                raise
            existed = False
        if existed and not overwrite:
            return self._send(412)
        try:
            self.bridge.call(op, path=path, to=dest, overwrite=overwrite, timeout=600)
        except FileError as e:
            if e.code == "notfound" and existed is False:
                # The source is missing, or the destination's folder is.
                try:
                    self._stat(path)
                except FileError:
                    raise e from None
                return self._send(409)
            raise
        self._send(204 if existed else 201)

    def do_MOVE(self):
        self._move_or_copy("move")

    def do_COPY(self):
        self._move_or_copy("copy")

    def do_PROPPATCH(self):
        # GNOME Files may try to keep a copied file's date. Say no politely, per property.
        path = self._device_path()
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        if path is None:
            return self._send(404)
        names = []
        try:
            for el in ET.fromstring(body).iter(f"{{{DAV}}}prop"):
                names += [child.tag for child in el]
        except ET.ParseError:
            return self._send(400)
        ms = ET.Element(f"{{{DAV}}}multistatus")
        resp = ET.SubElement(ms, f"{{{DAV}}}response")
        ET.SubElement(resp, f"{{{DAV}}}href").text = self._href(path, False)
        ps = ET.SubElement(resp, f"{{{DAV}}}propstat")
        prop = ET.SubElement(ps, f"{{{DAV}}}prop")
        for tag in names:
            ET.SubElement(prop, tag)
        ET.SubElement(ps, f"{{{DAV}}}status").text = "HTTP/1.1 403 Forbidden"
        self._send(207, b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ms),
                   'application/xml; charset="utf-8"')


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):   # a file manager hanging up is normal
            super().handle_error(request, client_address)


class DeviceFiles:
    """One connected device's files: a WebDAV server while it shares them, opened in GNOME
    Files. start() and stop() may be called again as the person turns sharing on and off."""

    def __init__(self, send, name, log=print, on_change=None):
        self.bridge = FileBridge(send)
        self.name = name or "Device"
        self.log = log
        self.on_change = on_change or (lambda url: None)
        self.server = None
        self.url = None
        self.lock = threading.Lock()

    def on_reply(self, rid, body):
        self.bridge.on_reply(rid, body)

    def start(self):
        with self.lock:
            if self.server is not None:
                return
            token = secrets.token_urlsafe(18)
            handler = type("Handler", (DavHandler,), {"bridge": self.bridge, "token": token,
                                                      "label": self.name})
            self.server = _Server(("127.0.0.1", 0), handler)
            port = self.server.server_address[1]
            threading.Thread(target=self.server.serve_forever, daemon=True,
                             name="extendx-files").start()
            self.url = f"dav://127.0.0.1:{port}/{token}/"
            url = self.url
        self.log(f"  {self.name}'s files: {url}")
        threading.Thread(target=self._mount, args=(url,), daemon=True).start()
        self.on_change(url)

    def _mount(self, url):
        if not shutil.which("gio"):
            return
        try:
            r = subprocess.run(["gio", "mount", url], capture_output=True, text=True, timeout=20,
                               stdin=subprocess.DEVNULL)
            if r.returncode != 0 and "already mounted" not in r.stderr:
                self.log(f"! couldn't open {self.name}'s files in GNOME Files: {r.stderr.strip()}")
        except (OSError, subprocess.SubprocessError) as e:
            self.log(f"! couldn't open {self.name}'s files in GNOME Files: {e}")

    def stop(self, closing=False):
        if closing:
            # The device is gone: answer everything still waiting at once, so the file
            # manager lets go quickly instead of waiting out each request.
            self.bridge.close()
        with self.lock:
            server, url = self.server, self.url
            self.server = self.url = None
        if server is None:
            return
        if shutil.which("gio"):
            # Unmount first, while the server still answers: gvfs then lets go cleanly.
            try:
                subprocess.run(["gio", "mount", "-u", url], capture_output=True, timeout=10,
                               stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                pass
        server.shutdown()
        server.server_close()
        self.log(f"  {self.name}'s files closed")
        self.on_change(None)
