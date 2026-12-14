"""Build the Windows release: dist/ExtendX-Setup-<version>.exe.

Stages a self-contained copy of ExtendX in dist/windows/ExtendX (Python's embeddable
runtime, the two packages the host needs, the host and its window), checks that it
starts, then compiles packaging/windows/extendx.iss with Inno Setup.

    python packaging/windows/build.py              # stage and build the installer
    python packaging/windows/build.py --stage-only # stage and check, no installer

The runtime is a pinned python.org download, checked against its SHA-256. The packages
come from pip as Windows wheels; --packages-from copies them from an existing runtime
instead, for a machine without pip.
Use --iscc PATH to select a portable compiler or a custom Inno Setup installation.
"""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIST = os.path.join(ROOT, "dist")
STAGE = os.path.join(DIST, "windows", "ExtendX")
RUNTIME = {
    "url": "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip",
    "sha256": "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3",
}
# What the host imports, and what those import. Copied as installed, licences included.
PACKAGES = ("cryptography", "cffi", "pycparser", "imageio_ffmpeg", "_cffi_backend")
ISCC = (r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe", r"C:\Program Files\Inno Setup 6\ISCC.exe")


def step(text):
    print(f"== {text}", flush=True)


def runtime(into, cache):
    """Unpack the pinned embeddable Python, downloading it once."""
    archive = os.path.join(cache, os.path.basename(RUNTIME["url"]))
    if not os.path.isfile(archive):
        step(f"Downloading {RUNTIME['url']}")
        os.makedirs(cache, exist_ok=True)
        with urllib.request.urlopen(RUNTIME["url"], timeout=120) as response, \
                open(archive + ".part", "wb") as out:
            shutil.copyfileobj(response, out)
        os.replace(archive + ".part", archive)
    with open(archive, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    if digest != RUNTIME["sha256"]:
        os.remove(archive)
        sys.exit(f"{archive} does not match the pinned SHA-256; it was removed. Run again.")
    with zipfile.ZipFile(archive) as package:
        package.extractall(into)
    # The window and host import each other from host\, next to the runtime.
    with open(os.path.join(into, "python312._pth"), "w", encoding="ascii") as handle:
        handle.write("python312.zip\n.\n..\\host\n")


def packages(into, source):
    requirements = os.path.join(ROOT, "host", "requirements-windows.txt")
    if source:
        step(f"Copying packages from {source}")
        for name in os.listdir(source):
            base = name.split("-")[0].split(".")[0]
            if base in PACKAGES or name.startswith(("_cffi_backend",)):
                path = os.path.join(source, name)
                target = os.path.join(into, name)
                if os.path.isdir(path):
                    shutil.copytree(path, target, ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    shutil.copy2(path, target)
        return
    step("Installing packages for Windows x64, Python 3.12")
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-compile", "--target", into, "--only-binary=:all:",
                    "--platform", "win_amd64", "--python-version", "3.12",
                    "--implementation", "cp", "-r", requirements], check=True)


def app(into):
    host = os.path.join(into, "host")
    os.makedirs(host)
    for name in os.listdir(os.path.join(ROOT, "host")):
        if name.endswith(".py") and not name.startswith("test_") and name != "extendx_app.py" \
                and name != "extendx_host.py" and name != "extendx_mac.py":
            shutil.copy2(os.path.join(ROOT, "host", name), host)
    shutil.copytree(os.path.join(ROOT, "host", "ui"), os.path.join(host, "ui"))
    for part in (("packaging", "windows", "extendx.ico"), ("packaging", "linux", "extendx.svg")):
        os.makedirs(os.path.join(into, *part[:-1]), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, *part), os.path.join(into, *part))
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(into, "LICENSE.txt"))


def check(into):
    """The staged copy imports everything and finds its FFmpeg, with nothing from here."""
    step("Checking the staged copy")
    python = os.path.join(into, "runtime", "python.exe")
    probe = ("import extendx_ui, extendx_windows, extendx_setup, cryptography, imageio_ffmpeg, os;"
             "assert os.path.isfile(imageio_ffmpeg.get_ffmpeg_exe());"
             "assert os.path.isfile(extendx_ui.PAGE) and os.path.isfile(extendx_ui.WINDOWS_ICON);"
             "print('ok', imageio_ffmpeg.get_ffmpeg_exe())")
    result = subprocess.run([python, "-I", "-B", "-c", probe], cwd=into, capture_output=True,
                            text=True, env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                                            "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", "")})
    if result.returncode or not result.stdout.startswith("ok"):
        sys.exit(f"The staged copy does not start:\n{result.stdout}{result.stderr}")
    print(result.stdout.strip())
    for name in ("python.exe", "pythonw.exe"):
        if not os.path.isfile(os.path.join(into, "runtime", name)):
            sys.exit(f"{name} is missing from the runtime.")


def installer(version, compiler=None):
    found = compiler or shutil.which("ISCC") or next((path for path in ISCC if os.path.isfile(path)), None)
    if found and not os.path.isfile(found):
        sys.exit(f"Inno Setup compiler not found: {found}")
    if not found:
        sys.exit("Inno Setup 6 is not installed (https://jrsoftware.org/isinfo.php). "
                 "Install it, or pass --stage-only.")
    found = os.path.abspath(found)
    step("Compiling the installer")
    subprocess.run([found, "/Qp", f"/DVersion={version}", f"/DSource={STAGE}", f"/O{DIST}",
                    os.path.join(ROOT, "packaging", "windows", "extendx.iss")], check=True)
    out = os.path.join(DIST, f"ExtendX-Setup-{version}.exe")
    print(f"Built {out} ({os.path.getsize(out) // 1024} KiB)")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stage-only", action="store_true", help="stage and check; no installer")
    parser.add_argument("--packages-from", metavar="DIR",
                        help="copy packages from this runtime instead of using pip")
    parser.add_argument("--iscc", metavar="EXE",
                        help="path to ISCC.exe, including a portable Inno Setup compiler")
    args = parser.parse_args()
    with open(os.path.join(ROOT, "packaging", "windows", "VERSION"), encoding="ascii") as handle:
        version = handle.read().strip()
    shutil.rmtree(STAGE, ignore_errors=True)
    os.makedirs(STAGE)
    step(f"Staging ExtendX {version} in {STAGE}")
    runtime(os.path.join(STAGE, "runtime"), os.path.join(DIST, "windows", "cache"))
    packages(os.path.join(STAGE, "runtime"), args.packages_from)
    app(STAGE)
    check(STAGE)
    if not args.stage_only:
        installer(version, args.iscc)


if __name__ == "__main__":
    main()
