"""Desktop window for SEO Command Center.

The dashboard in its own window (Windows' built-in WebView2 engine through pywebview): no
browser tab, no terminal. The local API runs inside the same process, listens only on
127.0.0.1 and closes with the window.

    pythonw -m scc.app           your sites
    pythonw -m scc.app --demo    the practice sandbox
"""

from __future__ import annotations

import argparse
import math
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import zlib
from pathlib import Path

APP_NAME = "SEO Command Center"
ICON = Path(__file__).parent / "assets" / "app.ico"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(*, demo: bool = False, debug: bool = False) -> None:
    import uvicorn
    import webview

    from .api import create_app

    sandbox = None
    if demo:
        from . import demo as demo_mod

        sandbox = demo_mod.start()  # sets SCC_DATA_DIR to the sandbox
    port = _free_port()
    token = secrets.token_urlsafe(32)
    server = uvicorn.Server(uvicorn.Config(create_app(token), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="scc-api", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the local dashboard server did not start")
        time.sleep(0.05)
    if not demo:  # Night Watch: if the PC was off at 3 am, run the missed nightly job in the background
        from . import watch
        try:
            watch.catch_up_in_background()
        except Exception:  # never stop the window opening
            pass
    try:
        title = APP_NAME + (" (practice)" if demo else "")
        webview.settings["ALLOW_DOWNLOADS"] = True  # fallback; the dashboard saves through save_download below
        window = webview.create_window(title, f"http://127.0.0.1:{port}/#token={token}", width=1280, height=900,
                                       min_size=(720, 560), text_select=True)
        # Downloads get a Save dialog that shows the file's real type (PDF, HTML, ZIP), not only "All files".
        from .downloads import Saver, window_asker

        saver = Saver(port, token, ask_path=lambda *a: None)
        saver.ask_path = window_asker(window, saver.downloads_dir)
        window.expose(saver.save_download)
        webview.start(debug=debug, icon=str(ICON) if ICON.exists() else None)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if sandbox is not None:
            sandbox.stop()


# --------------------------------------------------------------------------- icon (no image library needed)

def _icon_png(size: int) -> bytes:
    """A green rounded square with a white tick, anti-aliased by 4x4 supersampling."""
    green, white = (31, 95, 74), (255, 255, 255)
    radius = size * 0.22
    a, b, c = (0.26 * size, 0.53 * size), (0.43 * size, 0.70 * size), (0.75 * size, 0.33 * size)
    thick = max(1.2, size * 0.085)

    def seg_dist(px, py, p, q):
        vx, vy = q[0] - p[0], q[1] - p[1]
        t = max(0.0, min(1.0, ((px - p[0]) * vx + (py - p[1]) * vy) / (vx * vx + vy * vy)))
        return math.hypot(px - p[0] - t * vx, py - p[1] - t * vy)

    def inside_square(px, py):
        cx = min(max(px, radius), size - radius)
        cy = min(max(py, radius), size - radius)
        return math.hypot(px - cx, py - cy) <= radius

    rows = []
    n = 4
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            cover = tick = 0
            for sy in range(n):
                for sx in range(n):
                    px, py = x + (sx + 0.5) / n, y + (sy + 0.5) / n
                    if inside_square(px, py):
                        cover += 1
                        if min(seg_dist(px, py, a, b), seg_dist(px, py, b, c)) <= thick:
                            tick += 1
            if cover == 0:
                row += bytes(4)
                continue
            w = tick / cover
            rgb = [round(green[i] * (1 - w) + white[i] * w) for i in range(3)]
            row += bytes(rgb + [round(255 * cover / (n * n))])
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def write_icon(path: Path = ICON) -> Path:
    sizes = (16, 24, 32, 48, 64, 256)
    images = [_icon_png(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for s, img in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + b"".join(images))
    return path


# --------------------------------------------------------------------------- shortcuts

def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def shortcut_targets() -> list[tuple[Path, str]]:
    """(shortcut file, arguments) for the Start menu and the desktop."""
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    desktop = Path(os.environ.get("USERPROFILE", Path.home())) / "Desktop"
    return [(programs / f"{APP_NAME}.lnk", "-m scc.app"),
            (programs / f"{APP_NAME} (practice).lnk", "-m scc.app --demo"),
            (desktop / f"{APP_NAME}.lnk", "-m scc.app")]


def install_shortcuts() -> list[Path]:
    if os.name != "nt":
        raise RuntimeError("shortcuts are only made on Windows")
    icon = write_icon()
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        raise RuntimeError(f"{pythonw} not found")
    engine_dir = Path(__file__).resolve().parent.parent
    made = []
    for lnk, args in shortcut_targets():
        lnk.parent.mkdir(parents=True, exist_ok=True)
        script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(str(lnk))}); "
                  f"$s.TargetPath = {_ps_quote(str(pythonw))}; $s.Arguments = {_ps_quote(args)}; "
                  f"$s.WorkingDirectory = {_ps_quote(str(engine_dir))}; "
                  f"$s.IconLocation = {_ps_quote(str(icon) + ',0')}; "
                  f"$s.Description = {_ps_quote(APP_NAME + ': SEO dashboard and approval queue')}; $s.Save()")
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True)
        if proc.returncode != 0 or not lnk.exists():
            raise RuntimeError(f"could not create {lnk}: {proc.stderr.strip()[:300]}")
        made.append(lnk)
    return made


def remove_shortcuts() -> list[Path]:
    gone = []
    for lnk, _ in shortcut_targets():
        if lnk.exists():
            lnk.unlink()
            gone.append(lnk)
    return gone


def main() -> None:
    parser = argparse.ArgumentParser(prog="scc.app", description=f"{APP_NAME} desktop window")
    parser.add_argument("--demo", action="store_true", help="open the practice sandbox")
    parser.add_argument("--debug", action="store_true", help="enable the browser developer tools")
    args = parser.parse_args()
    try:
        run(demo=args.demo, debug=args.debug)
    except Exception:
        # Started from a shortcut there is no console: leave the reason where the owner can find it.
        from .config import data_dir

        log = data_dir() / "app-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, f"{APP_NAME} could not start.\n\nDetails: {log}", APP_NAME, 0x10)
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
