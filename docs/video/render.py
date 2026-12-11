# Animates the slides (slow zoom + crossfade) and encodes an H.264 MP4 with GStreamer.
import glob, os, subprocess, sys
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1]
W, H, FPS = 1920, 1080, 30
FADE = 0.6                      # seconds of crossfade between slides
ZOOM = 0.035                    # zoom gained over one slide

files = sorted(glob.glob(os.path.join(HERE, "build", "*.png")))
durations = {"00": 3.8, "09": 4.2}          # title and outro; steps get 4.6 s
slides = []
start = 0.0
for f in files:
    d = durations.get(os.path.basename(f)[:2], 4.6)
    slides.append((Image.open(f).convert("RGB"), start, d))
    start += d - FADE
total = slides[-1][1] + slides[-1][2]
nframes = int(total * FPS)

def frame(img, t, d):
    z = 1 + ZOOM * min(max(t / d, 0), 1)
    sw, sh = img.size
    cw, ch = sw / z, sh / z
    x, y = (sw - cw) / 2, (sh - ch) / 2
    return img.resize((W, H), Image.BILINEAR, box=(x, y, x + cw, y + ch))

gst = subprocess.Popen([
    "gst-launch-1.0", "-q", "fdsrc", "fd=0", "!",
    "rawvideoparse", f"width={W}", f"height={H}", "format=rgb", f"framerate={FPS}/1", "!",
    "videoconvert", "!", "video/x-raw,format=I420", "!",
    "x264enc", "pass=qual", "quantizer=24", "speed-preset=slow", "key-int-max=60", "!",
    "video/x-h264,profile=high", "!", "h264parse", "!",
    "mp4mux", "faststart=true", "!", "filesink", f"location={OUT}",
], stdin=subprocess.PIPE)

for n in range(nframes):
    t = n / FPS
    active = [(img, t - s, d) for img, s, d in slides if s <= t < s + d]
    out = frame(*active[0])
    if len(active) > 1:
        img2, t2, d2 = active[1]
        alpha = min(max(t2 / FADE, 0), 1)
        out = Image.blend(out, frame(img2, t2, d2), alpha)
    if t < 0.5:                                   # fade in from black
        out = Image.blend(Image.new("RGB", (W, H)), out, t / 0.5)
    if total - t < 0.6:                           # fade out to black
        out = Image.blend(Image.new("RGB", (W, H)), out, max(total - t, 0) / 0.6)
    gst.stdin.write(out.tobytes())
gst.stdin.close()
sys.exit(gst.wait())
