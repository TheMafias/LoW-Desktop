"""Windows desktop entry point. Run with the project's pythonw.exe."""
import ctypes
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
from game.version import VERSION

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ["LOCALAPPDATA"]) / "LoW"


def edge_executable():
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(key):
            base = Path(os.environ[key])
            if key=="LOCALAPPDATA":
                base = base / "Programs"
            path = base / "Microsoft/Edge/Application/msedge.exe"
            if path.is_file():
                return path
    raise RuntimeError("The desktop window could not load. Install Microsoft Edge or repair the game installation.")


def edge_window(app,url):
    # A dedicated profile keeps the game separate from normal browsing.
    args = [str(edge_executable()), "--user-data-dir="+str(DATA/"WindowProfile"),
            "--no-first-run", "--disable-background-mode", "--app="+url, "--window-size=1320,860"]
    # Edge can hand off startup to another process. Track this particular
    # window, including after navigation, rather than the bootstrap process.
    import secrets
    import time
    from ctypes import wintypes
    user = ctypes.windll.user32
    marker = "LoW-" + secrets.token_hex(8)
    app.config["WINDOW_MARKER"] = marker
    hwnd = None
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def locate(handle,_):
        nonlocal hwnd
        title = ctypes.create_unicode_buffer(512)
        user.GetWindowTextW(wintypes.HWND(handle),title,len(title))
        if marker in title.value and user.IsWindowVisible(wintypes.HWND(handle)):
            hwnd = wintypes.HWND(handle)
            return False
        return True
    process = subprocess.Popen(args)
    deadline = time.monotonic()+45
    while not hwnd:
        user.EnumWindows(locate,0)
        if time.monotonic()>deadline:
            raise RuntimeError("Microsoft Edge did not open the campaign menu. Check desktop.log.")
        time.sleep(.1)
    app.config.pop("WINDOW_MARKER",None)
    pid = user.GetWindowThreadProcessId(hwnd,None)
    def active():
        return pid and user.GetWindowThreadProcessId(hwnd,None)==pid
    def close_window():
        if active():
            user.PostMessageW(hwnd,0x0010,0,0)
    app.config["EXIT_GAME"] = lambda: threading.Timer(.15,close_window).start()
    logging.info("Campaign menu loaded in compatibility mode")
    while active():
        time.sleep(.25)
    process.poll()


def main():
    webview = None
    if "--compatibility" not in sys.argv:
        try:
            import webview
            import clr  # Load the native window bridge before consuming the launch ticket.
        except Exception:
            logging.exception("Native window unavailable. Trying Microsoft Edge app mode.")
            webview = None
    from werkzeug.serving import make_server
    from app import create_app
    from game.storage import db

    interface = create_app(DATA)
    games = interface[0].extensions["campaigns"]
    from game.campaigns import SAVE_ERRORS
    try:
        games.import_starters(ROOT / "starter-campaigns")
    except SAVE_ERRORS:
        logging.exception("Could not install starter campaign")
    try:
        show_game(webview, make_server, interface)
        games.checkpoint_on_exit()
    finally:
        db.close()


def show_game(webview, make_server, interface):
    app, launch_path = interface
    from game.next_week import NextWeek
    try:
        app.extensions["next_week"] = NextWeek()
    except Exception:
        logging.exception("Using foreground simulation")
    # Serial requests prevent edits and simulation steps from interleaving.
    server = make_server("127.0.0.1", 0, app, threaded=True)
    host = f"127.0.0.1:{server.server_port}"
    app.config["WINDOW_HOST"] = host
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = "http://" + host + launch_path
        if webview is None:
            logging.info("Starting local game in Edge app mode")
            return edge_window(app,url)
        window = webview.create_window(f"Lords of War v{VERSION} — Campaigns", url,
                                      width=1320, height=860, min_size=(890, 600))
        app.config["EXIT_GAME"] = lambda: threading.Timer(0.15, window.destroy).start()

        def report_ready():
            if window.evaluate_js("document.querySelector('main h1')?.textContent") == "Lords of War":
                logging.info("Campaign menu loaded")
        window.events.loaded += report_ready
        webview.start(gui="edgechromium", private_mode=True)
    finally:
        server.shutdown()
        server.server_close()
        if "next_week" in app.extensions:
            app.extensions["next_week"].close()
        logging.info("Desktop closed")


if __name__ == "__main__":
    os.chdir(ROOT)
    DATA.mkdir(parents=True, exist_ok=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    mutex = kernel.CreateMutexW(None, False, "Local\\LordsOfWarDesktop")
    if ctypes.get_last_error() == 183:
        ctypes.windll.user32.MessageBoxW(None, "Lords of War is already open.", "Lords of War", 64)
        sys.exit()
    logging.basicConfig(filename=DATA / "desktop.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    try:
        main()
    except Exception as exc:
        logging.exception("Desktop startup failed")
        ctypes.windll.user32.MessageBoxW(None, f"{exc}\nSee {DATA / 'desktop.log'}", "Lords of War", 16)
