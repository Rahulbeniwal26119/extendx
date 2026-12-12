"""Send Windows cursor shapes and positions using the Android cursor overlay."""
import ctypes as ct
from ctypes import wintypes as wt
import struct
import time

from extendx_protocol import FLAG_CURSOR, FLAG_SPRITE


class CursorInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("icon", wt.HICON), ("pos", wt.POINT)]


class IconInfo(ct.Structure):
    _fields_ = [("is_icon", wt.BOOL), ("x", wt.DWORD), ("y", wt.DWORD),
                ("mask", wt.HBITMAP), ("color", wt.HBITMAP)]


class Bitmap(ct.Structure):
    _fields_ = [("type", wt.LONG), ("width", wt.LONG), ("height", wt.LONG),
                ("stride", wt.LONG), ("planes", wt.WORD), ("depth", wt.WORD), ("bits", wt.LPVOID)]


def cursor_state():
    info = CursorInfo(ct.sizeof(CursorInfo))
    if ct.windll.user32.GetCursorInfo(ct.byref(info)):
        return info.icon if info.flags & 1 else None, info.pos.x, info.pos.y


def cursor_sprite(handle, scale):
    """Render to a top-down DIB, including older cursors with a monochrome mask."""
    user, gdi = ct.windll.user32, ct.windll.gdi32
    info = IconInfo()
    icon = wt.HICON(handle)
    if not user.GetIconInfo(icon, ct.byref(info)):
        return None
    try:
        bitmap = Bitmap()
        if not gdi.GetObjectW(wt.HBITMAP(info.color or info.mask), ct.sizeof(bitmap), ct.byref(bitmap)):
            return None
        # A monochrome cursor stores AND and XOR masks vertically in one bitmap.
        w = min(512, max(1, round(bitmap.width * scale)))
        h = min(512, max(1, round(bitmap.height * scale / (1 if info.color else 2))))
    finally:
        for obj in (info.color, info.mask):
            if obj:
                gdi.DeleteObject(wt.HBITMAP(obj))

    gdi.CreateCompatibleDC.restype = wt.HDC
    gdi.CreateDIBSection.restype = wt.HBITMAP
    gdi.SelectObject.restype = wt.HGDIOBJ
    dc = wt.HDC(gdi.CreateCompatibleDC(None))
    if not dc:
        return None
    bits = wt.LPVOID()
    header = struct.pack("<IiiHH24x", 40, w, -h, 1, 32)
    dib = wt.HBITMAP(gdi.CreateDIBSection(dc, header, 0, ct.byref(bits), None, 0))
    try:
        if not dib:
            return None
        old = wt.HGDIOBJ(gdi.SelectObject(dc, dib))
        if not old:
            return None
        try:
            # Drawing against black and white reveals coverage for both alpha
            # and masked cursors. Android expects premultiplied RGBA bytes.
            images = []
            for background in (0, 255):
                ct.memset(bits, background, w * h * 4)
                if not user.DrawIconEx(dc, 0, 0, icon, w, h, 0, None, 3):  # DI_NORMAL
                    return None
                gdi.GdiFlush()
                images.append(ct.string_at(bits, w * h * 4))
        finally:
            gdi.SelectObject(dc, old)
    finally:
        if dib:
            gdi.DeleteObject(dib)
        gdi.DeleteDC(dc)

    black, white = images
    rgba = bytearray(w * h * 4)
    rgba[0::4], rgba[1::4], rgba[2::4] = black[2::4], black[1::4], black[0::4]
    rgba[3::4] = bytes(min(255, 255 + b - a) for b, a in zip(black[::4], white[::4]))
    if scale < 1 and not any(rgba[3::4]):
        # Windows can drop every stroke of a 1-pixel I-beam while shrinking it.
        return cursor_sprite(handle, 1)
    return struct.pack(">iiii", round(info.x * scale), round(info.y * scale), w, h) + rgba


class Cursor:
    def __init__(self, session):
        self.session = session
        self.position = self.shape = None

    @staticmethod
    def available():
        user = ct.windll.user32
        user.LoadCursorW.restype = wt.HICON
        arrow = user.LoadCursorW(None, 32512)  # IDC_ARROW
        return bool(arrow and cursor_state() and cursor_sprite(arrow, 1))

    def update(self, state, size):
        handle, x, y = state or (None, 0, 0)
        # Windows reports the cursor in desktop coordinates; the picture starts at the
        # captured display's corner, which is not 0,0 for an extended or second screen.
        ox, oy = self.session._origin()
        x, y = x - ox, y - oy
        sw, sh = self.session.source
        w, h = size
        visible = bool(handle) and 0 <= x < sw and 0 <= y < sh
        if visible and self.shape != (handle, size):
            sprite = cursor_sprite(handle, w / sw)
            if sprite:
                self.session._send_unacked(sprite, FLAG_SPRITE)
                self.shape = (handle, size)
        pos = (x * w // sw, y * h // sh, True) if visible else (0, 0, False)
        if pos != self.position:
            self.session._send_unacked(struct.pack(">iiB", *pos), FLAG_CURSOR)
            self.position = pos

    def run(self):
        session = self.session
        while session.alive:
            self.update(cursor_state(), session.size)
            time.sleep(1 / min(120, max(60, session.fps)))
