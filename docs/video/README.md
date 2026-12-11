# Setup video

`extendx-setup.mp4` on the website is a 40-second walkthrough built from the screenshots in
`docs/screenshots`: download, install, plug in, PIN, extend or mirror, and the pen.

Remake it after the apps' look changes:

```bash
python3 docs/video/slides.py                      # slides -> docs/video/build/*.png
python3 docs/video/render.py /tmp/extendx-setup.mp4
```

Needs Google Chrome (headless), Python 3 with Pillow, and GStreamer with `x264enc`
(`gstreamer1.0-plugins-ugly`). The slide text lives in `slides.py`; durations, zoom and
fades in `render.py`. `site-hero.png` is a capture of the product page's top section.
