# Renders each slide of the ExtendX setup video as a 3840x2160 PNG with headless Chrome.
# Screenshots come from docs/screenshots; slides are written to docs/video/build/.
import os, subprocess, html

HERE = os.path.dirname(os.path.abspath(__file__))
IMG = "file://" + os.path.join(HERE, "..", "screenshots")
BUILD = os.path.join(HERE, "build")

CSS = """
* { box-sizing: border-box; margin: 0; }
html, body { width: 1920px; height: 1080px; overflow: hidden; }
body { font-family: 'Ubuntu Sans', 'Noto Sans', sans-serif; color: #e8f1f2;
  background: radial-gradient(1200px 800px at 85% 10%, rgba(20,184,166,.22), transparent 70%), #0b1114; }
.wrap { position: absolute; inset: 0; display: grid; grid-template-columns: 620px minmax(0, 1fr); gap: 72px;
  align-items: center; padding: 96px 110px; }
.step { font-family: 'JetBrains Mono', monospace; font-weight: 700; font-size: 24px; letter-spacing: .2em;
  text-transform: uppercase; color: #5eead4; }
h1 { margin-top: 22px; font-size: 76px; line-height: 1.02; font-weight: 800; letter-spacing: -.02em; color: #fff; }
p { margin-top: 28px; font-size: 32px; line-height: 1.45; color: #b6c8cc; }
.vis { display: flex; gap: 36px; align-items: center; justify-content: center; height: 100%; }
.vis img { display: block; max-height: 860px; max-width: 100%; border-radius: 22px;
  box-shadow: 0 40px 120px rgba(0,0,0,.55); border: 1px solid rgba(255,255,255,.08); }
.browser { width: 100%; border-radius: 22px; overflow: hidden; background: #1a2428;
  box-shadow: 0 40px 120px rgba(0,0,0,.55); border: 1px solid rgba(255,255,255,.08); }
.browser .bar { display: flex; align-items: center; gap: 12px; padding: 18px 22px; background: #121b1f; }
.browser .dot { width: 14px; height: 14px; border-radius: 50%; background: #34444a; }
.browser .url { margin-left: 18px; flex: 1; border-radius: 999px; background: #0b1114; padding: 10px 22px;
  font-size: 22px; color: #9fb4b9; }
.browser img { border-radius: 0; box-shadow: none; border: 0; width: 100%; max-height: none; }
.card { border-radius: 22px; background: #121b1f; border: 1px solid rgba(255,255,255,.08); padding: 40px 44px;
  box-shadow: 0 40px 120px rgba(0,0,0,.45); width: 100%; }
.card h3 { font-size: 30px; color: #5eead4; font-family: 'JetBrains Mono', monospace; letter-spacing: .12em;
  text-transform: uppercase; font-size: 22px; }
.card .big { margin-top: 18px; font-size: 36px; color: #fff; font-weight: 700; line-height: 1.35; }
.term { margin-top: 22px; border-radius: 14px; background: #05090b; padding: 26px 30px;
  font-family: 'JetBrains Mono', monospace; font-size: 27px; color: #d1fae5; }
.term b { color: #5eead4; font-weight: 400; }
.col { display: grid; gap: 36px; width: 100%; }
.center { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center;
  justify-content: center; text-align: center; padding: 0 160px; }
.center h1 { font-size: 112px; }
.center p { font-size: 38px; max-width: 1300px; }
.pills { display: flex; gap: 20px; margin-top: 46px; justify-content: center; }
.pill { border-radius: 999px; border: 2px solid rgba(94,234,212,.35); background: rgba(20,184,166,.12);
  color: #99f6e4; padding: 14px 30px; font-size: 30px; font-weight: 700; }
.url-big { margin-top: 54px; font-family: 'JetBrains Mono', monospace; font-size: 44px; color: #5eead4; }
.hero { margin-top: 56px; max-height: 470px !important; }
.modes { display: grid; grid-template-columns: 1fr 1fr; gap: 32px; width: 100%; }
.mode { padding: 40px 24px !important; }
.mode { border-radius: 22px; background: #121b1f; border: 1px solid rgba(255,255,255,.08); padding: 40px;
  text-align: center; }
.mode .lbl { font-size: 40px; font-weight: 800; color: #fff; }
.mode .sub { margin-top: 10px; font-size: 26px; color: #9fb4b9; }
.screens { display: flex; align-items: flex-end; justify-content: center; gap: 20px; height: 170px; margin-bottom: 34px; }
.laptop { width: 210px; height: 136px; border-radius: 12px; border: 6px solid #3a4b51; overflow: hidden; }
.tablet { width: 150px; height: 104px; border-radius: 16px; border: 8px solid #3a4b51; overflow: hidden; }
.pa { width: 100%; height: 100%; background: linear-gradient(135deg, #0f766e, #22d3ee); }
.pb { width: 100%; height: 100%; background: linear-gradient(135deg, #7c3aed, #f472b6); }
"""

def page(body):
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}</body></html>"

def step(n, title, text, vis):
    return page(f"""<div class="wrap"><div><div class="step">Step {n} of 6</div><h1>{title}</h1>
    <p>{text}</p></div><div class="vis">{vis}</div></div>""")

def side(kicker, title, text, vis):
    return page(f"""<div class="wrap"><div><div class="step">{kicker}</div><h1>{title}</h1>
    <p>{text}</p></div><div class="vis">{vis}</div></div>""")

slides = [
    ("00-title", page(f"""<div class="center"><div class="step">Free and open source</div>
      <h1>ExtendX</h1><p>Your Android tablet as a second screen for Linux. Here's the whole setup.</p>
      <img class="hero" src="{IMG}/hero.png" style="border-radius:22px;box-shadow:0 40px 120px rgba(0,0,0,.55)"></div>""")),
    ("01-download", step(1, "Download both apps",
      "On extendx.takovibe.com, download the Android app and the Linux package. Free, no account.",
      f"""<div class="browser"><div class="bar"><span class="dot"></span><span class="dot"></span><span class="dot"></span>
      <span class="url">extendx.takovibe.com</span></div><img src="file://{HERE}/site-hero.png"></div>""")),
    ("02-install", step(2, "Install them",
      "One command on the computer, one tap on the tablet.",
      """<div class="col"><div class="card"><h3>On Linux</h3>
      <div class="term"><b>$</b> sudo apt install ./extendx_*_amd64.deb</div></div>
      <div class="card"><h3>On Android</h3><div class="big">Open the downloaded APK and tap Install.</div></div></div>""")),
    ("03-plug", step(3, "Plug in the USB cable",
      "Your computer asks once whether to allow the tablet. Click Allow. No USB debugging needed.",
      f"""<img src="{IMG}/desktop-usb-prompt.png">""")),
    ("04-connect", step(4, "Connect from the tablet",
      "ExtendX opens on the tablet and connects over the cable. On Wi-Fi, tap your computer instead.",
      f"""<img src="{IMG}/android-start.png" >""")),
    ("05-pin", step(5, "Type the PIN once",
      "Enter the six digits shown on the computer. After that it reconnects by itself.",
      f"""<img src="{IMG}/desktop-pin.png" style="max-height:760px"><img src="{IMG}/android-pin.png" style="max-height:760px">""")),
    ("06-done", step(6, "Your second screen is ready",
      "Arrange it in Settings → Displays and drag windows across. Touch works too.",
      f"""<img src="{IMG}/android-display.jpg" >""")),
    ("07-modes", side("Any time", "Extend or mirror",
      "Pick a mode on the tablet's start screen, or switch from the ⚙ menu while connected.",
      """<div class="modes"><div class="mode"><div class="screens"><div class="laptop"><div class="pa"></div></div>
      <div class="tablet"><div class="pb"></div></div></div><div class="lbl">Extend</div>
      <div class="sub">A separate screen</div></div>
      <div class="mode"><div class="screens"><div class="laptop"><div class="pa"></div></div>
      <div class="tablet"><div class="pa"></div></div></div><div class="lbl">Mirror</div>
      <div class="sub">The same picture</div></div></div>""")),
    ("08-pen", side("Bonus", "Write and draw with a pen",
      "Real pressure and tilt, eraser and palm rejection. Here in Xournal++.",
      f"""<img src="{IMG}/android-pen-xournalpp.jpg" >""")),
    ("09-outro", page("""<div class="center"><div class="step">ExtendX</div>
      <h1>Free. Seamless. Sharp.</h1>
      <div class="pills"><span class="pill">No account</span><span class="pill">No ads</span>
      <span class="pill">No subscription</span><span class="pill">Encrypted</span></div>
      <div class="url-big">extendx.takovibe.com</div></div>""")),
]

os.makedirs(BUILD, exist_ok=True)
for name, doc in slides:
    src = os.path.join(BUILD, name + ".html")
    out = os.path.join(BUILD, name + ".png")
    open(src, "w").write(doc)
    subprocess.run(["google-chrome", "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--allow-file-access-from-files", "--force-device-scale-factor=2",
                    "--window-size=1920,1080", f"--screenshot={out}", "file://" + src],
                   check=True, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    print(out)
