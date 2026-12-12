"""Build packaging/windows/extendx.ico from the Linux app's SVG logo.

Windows picks an exact size for each place it shows an icon, scaled for the display:
20 or 40 pixels in Start, 24 or 48 on the taskbar, and so on. A missing size is
stretched from a neighbour and looks soft, so every common size is drawn from the SVG.
Small sizes are stored as 32-bit bitmaps, because parts of the shell do not read PNG
below 256 pixels; 256 is stored as PNG, which keeps the file small.

Run on Windows with Microsoft Edge installed (it draws the SVG):
    python packaging/windows/make_icon.py
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SVG = os.path.join(ROOT, "packaging", "linux", "extendx.svg")
ICO = os.path.join(ROOT, "packaging", "windows", "extendx.ico")
SIZES = (16, 20, 24, 32, 40, 48, 64, 72, 96, 128, 256)
EDGE = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")


def render(size, work):
    """Draw the SVG at exactly size x size with a transparent background."""
    edge = next((path for path in EDGE if os.path.isfile(path)), None)
    if edge is None:
        sys.exit("Install Microsoft Edge, which this uses to draw the SVG.")
    page = os.path.join(work, f"{size}.html")
    with open(page, "w", encoding="utf-8") as handle:
        handle.write(f'<!DOCTYPE html><body style="margin:0;background:transparent">'
                     f'<img src="logo.svg" width="{size}" height="{size}" '
                     f'style="display:block"></body>')
    out = os.path.join(work, f"{size}.png")
    subprocess.run([edge, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1", "--default-background-color=00000000",
                    f"--user-data-dir={os.path.join(work, 'profile')}",
                    f"--window-size={size},{size}", f"--screenshot={out}",
                    "file:///" + page.replace("\\", "/")],
                   capture_output=True, timeout=120, check=False)
    if not os.path.isfile(out):
        sys.exit(f"Edge did not draw the {size}px icon.")
    with open(out, "rb") as handle:
        return handle.read()


def rgba(png):
    """Decode an 8-bit RGBA, non-interlaced PNG, which is what Edge writes."""
    pos, data, width = 8, b"", 0
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos:pos + 8])
        chunk = png[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            if (depth, colour, interlace) != (8, 6, 0):
                sys.exit("Expected an 8-bit RGBA PNG from Edge.")
        elif kind == b"IDAT":
            data += chunk
        pos += 12 + length
    raw, stride, rows, prior = zlib.decompress(data), width * 4, [], bytearray(width * 4)
    for y in range(height):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            left = line[x - 4] if x >= 4 else 0
            up, corner = prior[x], prior[x - 4] if x >= 4 else 0
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + (left + up) // 2) & 255
            elif kind == 4:
                p = left + up - corner
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - corner)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        rows.append(bytes(line))
        prior = line
    return width, height, rows


def bitmap(png):
    """A 32-bit BGRA icon bitmap: rows bottom-up, then an all-clear AND mask."""
    width, height, rows = rgba(png)
    pixels = b"".join(bytes(row[i + 2:i + 3] + row[i + 1:i + 2] + row[i:i + 1] + row[i + 3:i + 4])
                      for row in reversed(rows) for i in range(0, len(row), 4))
    mask = b"\0" * (((width + 31) // 32) * 4 * height)
    header = struct.pack("<IiiHHIIiiII", 40, width, height * 2, 1, 32, 0,
                         len(pixels) + len(mask), 0, 0, 0, 0)
    return header + pixels + mask


def main():
    work = tempfile.mkdtemp(prefix="extendx-icon-")
    try:
        shutil.copyfile(SVG, os.path.join(work, "logo.svg"))
        images = []
        for size in SIZES:
            png = render(size, work)
            images.append(png if size >= 256 else bitmap(png))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    offset = 6 + 16 * len(SIZES)
    entries = b""
    for size, image in zip(SIZES, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    with open(ICO, "wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(SIZES)) + entries + b"".join(images))
    print(f"Wrote {ICO}: {', '.join(map(str, SIZES))} px")


if __name__ == "__main__":
    main()
