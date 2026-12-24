#!/usr/bin/env python3
"""
League Remote - desktop app.

Starts the HTTP server (server.py) in the background and shows the pairing QR code, the connection
status and the "New key" button in a local window. Closing the window keeps the app running in the
tray (menu bar on macOS); to quit fully use Quit in the tray menu (⌘Q on macOS). A second launch
brings the running window forward.

    pip install -r requirements.txt
    python3 kumanda_desktop.py [--port 8765]

Pencere: pywebview (macOS'te WKWebView, Windows'ta WebView2).
"""

import argparse
import os
import sys
import threading
import time

__version__ = "1.7.3"
_T0 = time.monotonic()  # startup time (telemetry performance summary)
APP_NAME = "League Remote"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="League Remote desktop app")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")),
                    help="port to listen on (default: PORT env variable or 8765)")
    ap.add_argument("--debug", action="store_true", help="open developer tools in the window")
    ap.add_argument("--background", action="store_true",
                    help="start in the tray / menu bar without showing the window (launch at login)")
    ap.add_argument("--self-test", metavar="REPORT", help="check the package without a window, write the result as JSON")
    # macOS sometimes passes arguments like -psn_…; ignore unknown ones
    args, _ = ap.parse_known_args(argv)
    return args


def port_in_use_html(port):
    return f"""<!doctype html><meta charset="utf-8">
<body style="margin:0;background:#0B1220;color:#EDE3CC;font:15px/1.5 -apple-system,'Segoe UI',sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;text-align:center;padding:24px;box-sizing:border-box">
<div><h2 style="font-weight:400;color:#F2D98C;font-family:Georgia,serif">League Remote</h2>
<p>Port {port} kullanımda: League Remote zaten çalışıyor olabilir.<br>
Port {port} is already in use: League Remote may already be running.</p></div></body>"""



WINDOW_SIZE = (900, 660)
WINDOW_MIN_HEIGHT = 420
SCREEN_MARGIN = 80  # room for the taskbar / menu bar


def fitted_height(outer, content, inner, screen_height=None):
    """The outer window height that fits the content exactly (title bar included).

    [outer] current outer height, [inner] height the page sees, [content] the page's natural
    height. Capped at the screen height if it does not fit (the page scrolls). `None` if no change is needed.
    """
    if outer <= 0 or content <= 0 or inner <= 0:
        return None
    height = outer + (content - inner)
    if screen_height:
        height = min(height, screen_height - SCREEN_MARGIN)
    height = max(int(round(height)), WINDOW_MIN_HEIGHT)
    return None if abs(height - outer) < 2 else height


class WindowApi:
    """Native functions the page calls (`window.pywebview.api`)."""

    def __init__(self):
        self._window = None

    def attach(self, window):
        self._window = window

    def fit(self, content, inner):
        """Fits the window height to the page's natural height (the top edge stays in place)."""
        window = self._window
        if window is None:
            return False
        try:
            import webview
            from webview.window import FixPoint

            screens = webview.screens
            screen_height = screens[0].height if screens else None
            height = fitted_height(window.height, float(content), float(inner), screen_height)
            if height is not None:
                window.resize(window.width, height, FixPoint.NORTH | FixPoint.WEST)
            return True
        except Exception:  # noqa: BLE001 - if resizing fails, the window keeps its old size
            return False
SELF_TEST_PORT = 8796  # the self-test does not touch the user's port 8765


def lock_window(window):
    """Makes the window unable to go full screen.

    On Windows `resizable=False` already disables the maximize button. On macOS the green button and
    View > Enter Full Screen (⌃⌘F) still work; we turn off the window's full screen behavior and remove
    the menu item.
    """
    if sys.platform != "darwin":
        return
    try:
        import AppKit
        from PyObjCTools import AppHelper
    except ImportError:
        return

    def apply():
        ns = window.native
        if ns is None:
            return
        # NSWindowCollectionBehaviorFullScreenNone: never enter a full screen space.
        ns.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorFullScreenNone)
        zoom = ns.standardWindowButton_(AppKit.NSWindowZoomButton)
        if zoom is not None:
            zoom.setEnabled_(False)
        menu = AppKit.NSApp.mainMenu()
        for top in list(menu.itemArray()) if menu else []:
            sub = top.submenu()
            if sub is None:
                continue
            for item in list(sub.itemArray()):
                if item.action() == "toggleFullScreen:":
                    sub.removeItem_(item)
            if sub.numberOfItems() == 0:
                menu.removeItem_(top)

    AppHelper.callAfter(apply)


def self_test(report_path, port):
    """Checks the packaged app without opening a window (for the Windows/macOS builds in CI).

    Imports all modules and the window stack, starts the server and sends a few requests.
    The result is written as JSON; exit code 1 on failure."""
    import json
    import traceback
    import urllib.request

    report = {"version": __version__, "platform": sys.platform, "steps": {}}

    def step(name, fn):
        try:
            report["steps"][name] = {"ok": True, "info": fn()}
        except Exception:  # noqa: BLE001 - the full error goes into the report
            report["steps"][name] = {"ok": False, "error": traceback.format_exc()}

    def import_webview():
        import webview
        if sys.platform.startswith("win"):
            import clr  # noqa: F401  pythonnet (WebView2 bridge)
            from webview.platforms import edgechromium  # noqa: F401
        elif sys.platform == "darwin":
            from webview.platforms import cocoa  # noqa: F401
        return getattr(webview, "__version__", "?")

    step("webview", import_webview)
    step("server", lambda: __import__("server").__name__)
    step("push", lambda: __import__("kumanda_apns").deps_missing())
    step("qr", lambda: bool(__import__("kumanda_pairing").qr_svg("https://leagueremote.com/pair#v=1")))

    def names():
        import kumanda_paths
        import kumanda_rename
        import kumanda_update
        exe = sys.executable
        return {"exe": os.path.basename(exe), "legacy": kumanda_update.is_legacy_exe(exe),
                "dataDir": kumanda_paths.user_data_dir(),
                "asset": kumanda_update.asset_name(legacy=kumanda_update.is_legacy_exe(exe)),
                "renameModule": kumanda_rename.MARKER}

    step("names", names)

    def http():
        import server
        httpd = server.make_server(port)
        real = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{real}"
            req = urllib.request.Request(f"{base}/api/state", headers={"X-Key": server.ACCESS_KEY})
            with urllib.request.urlopen(req, timeout=15) as r:
                state = json.load(r)
            req = urllib.request.Request(f"{base}/desktop.html")
            with urllib.request.urlopen(req, timeout=5) as r:
                page = r.status
            return {"connected": state.get("connected"), "desktopPage": page, "hosts": server.lan_hosts()}
        finally:
            httpd.shutdown()
            httpd.server_close()

    step("http", http)

    def tray():
        import kumanda_tray
        cmd = kumanda_tray.Autostart(frozen=True).expected()
        if sys.platform.startswith("win"):
            import kumanda_tray_win as backend
        elif sys.platform == "darwin":
            import kumanda_tray_mac as backend
        else:
            return {"backend": None}
        extra = {"appNap": __import__("kumanda_awake").prevent_app_nap()} if sys.platform == "darwin" else {}
        return {**backend.self_test_info(), "autostart": cmd, "lang": kumanda_tray.os_language(), **extra}

    step("tray", tray)
    report["ok"] = all(v["ok"] for v in report["steps"].values())
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return 0 if report["ok"] else 1


def write_crash_log(detail=None):
    """Writes the error to the data folder on an unexpected crash (the windowed app has no console on Windows)."""
    import traceback
    try:
        server = sys.modules.get("server")
        if server is not None:
            folder = server.DATA_DIR  # the folder the server uses (honors KUMANDA_DATA_DIR)
        else:
            import kumanda_paths
            folder = os.environ.get("KUMANDA_DATA_DIR") or kumanda_paths.user_data_dir()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "crash.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"--- League Remote {__version__} ({sys.platform})\n{detail or traceback.format_exc()}\n")
        return path
    except Exception:  # noqa: BLE001
        return None


def show_message(text, error=False):
    """Native message box (works without the window stack). Windows: MessageBox, macOS: osascript.
    Blocks until the user closes it."""
    title = APP_NAME
    try:
        if sys.platform.startswith("win"):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
            return
        if sys.platform == "darwin":
            import subprocess
            esc = text.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(["osascript", "-e", f'display dialog "{esc}" with title "{title}" buttons {{"OK"}}'
                            + (" with icon stop" if error else "")], timeout=24 * 3600)
            return
    except Exception:  # noqa: BLE001 - skip quietly if the message cannot be shown
        pass
    print(text, file=sys.stderr)


def run_in_browser(port, reason):
    """The window failed to open (e.g. no WebView2): the server keeps running, the UI opens in the default browser.
    Closing the message box quits League Remote."""
    import webbrowser
    log = write_crash_log(reason)
    lines = (reason or "").strip().splitlines()
    __import__("kumanda_telemetry").event("webview", "WindowUnavailable", lines[-1] if lines else "", reason or "")
    webbrowser.open(f"http://127.0.0.1:{port}/desktop.html")
    show_message(
        "League Remote penceresi açılamadı; ekran tarayıcıda açıldı. League Remote çalışırken bu iletiyi açık bırakın, "
        "kapatınca League Remote da kapanır.\n\n"
        "The League Remote window couldn't open, so it opened in your browser. Keep this message open while using "
        "League Remote; closing it quits League Remote."
        + (f"\n\n{log}" if log else "")
    )

def clear_download_marks(root):
    """Windows: remove the "downloaded from the internet" mark (Zone.Identifier stream) from the bundle.

    Explorer copies that mark onto every file it extracts from a downloaded zip, and .NET Framework then
    refuses to load pythonnet's Python.Runtime.dll, so the window cannot open. Checks one file first,
    so an unmarked bundle costs a single lookup. Returns how many marks were removed."""
    probe = os.path.join(root, "pythonnet", "runtime", "Python.Runtime.dll")
    if not os.path.exists(probe + ":Zone.Identifier"):
        return 0
    removed = 0
    for folder, _, files in os.walk(root):
        for name in files:
            if name.endswith(":Zone.Identifier"):  # a plain file of that name (not Windows): skip it
                continue
            try:
                os.remove(os.path.join(folder, name) + ":Zone.Identifier")
                removed += 1
            except OSError:  # no mark, or a file in use
                pass
    return removed


def use_net_framework(platform=None, env=None):
    """Windows: load the window stack (pywebview, WinForms) on .NET Framework, whatever the environment says.

    When the window fails to load, pywebview sets PYTHONNET_RUNTIME=coreclr in its own process. An update installed
    from that process passes its environment on, so the new version started on .NET Core, which has no WinForms here:
    the window failed again with "Could not load System.Windows.Forms", although the update had fixed the first cause."""
    env = os.environ if env is None else env
    if (platform or sys.platform) == "win32":
        env["PYTHONNET_RUNTIME"] = "netfx"


def collect_freeze(data_dir):
    """Moves a freeze recorded by the previous run from hang.log into crash.log. `data_dir` must be the folder the
    watchdog writes to (server.DATA_DIR): with any other folder the record is never found. Never raises."""
    try:
        import kumanda_hang
        return kumanda_hang.collect(data_dir, __version__)
    except Exception:  # noqa: BLE001 - diagnostics never stop the app
        return None


def main(argv=None):
    args = parse_args(argv)
    use_net_framework()  # before anything imports pywebview
    if args.self_test:
        os.environ["KUMANDA_TELEMETRY"] = "off"  # the package check must not send reports
        if not os.environ.get("KUMANDA_DATA_DIR"):
            # A throwaway data folder: the check must never touch (or move, see kumanda_paths) the user's real one.
            import tempfile
            os.environ["KUMANDA_DATA_DIR"] = tempfile.mkdtemp(prefix="league-remote-self-test-")
        return self_test(args.self_test, SELF_TEST_PORT)
    os.environ["PORT"] = str(args.port)  # read when server.py is imported

    import kumanda_hang
    import kumanda_paths
    import kumanda_tray

    # The folder server.py is about to use (the same call; it is safe to make twice).
    data_dir = kumanda_paths.resolve_data_dir(os.path.dirname(os.path.abspath(__file__)))
    # Single instance, checked before anything in that folder is touched: hang.log belongs to the running copy.
    if kumanda_tray.signal_running(data_dir):
        return 0
    # A freeze recorded by the previous run goes into crash.log before server.py starts telemetry, which reports it.
    collect_freeze(data_dir)

    import server

    kumanda_hang.start(server.DATA_DIR)

    if sys.platform == "win32" and getattr(sys, "frozen", False):
        try:
            n = clear_download_marks(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
            if n:
                __import__("kumanda_log").write(f"download marks removed: {n} files")
        except Exception:  # noqa: BLE001 - best effort; the window code reports its own errors
            pass

    try:
        import webview  # pywebview
    except Exception:  # noqa: BLE001 - window stack failed to load (e.g. pythonnet/.NET)
        webview = None
        window_error = __import__("traceback").format_exc()

    # Single instance, once more: another copy may have finished starting while this one loaded the window code.
    if kumanda_tray.signal_running(server.DATA_DIR):
        return 0

    # An install from before 1.7.3 (Kumanda.exe / Kumanda.app) moves to the new name: quit now if the move started.
    rename = start_rename(server, argv)
    if rename == "restart":
        return 0
    # Windows: notifications show "League Remote" and its icon instead of the exe file name (before the tray icon).
    __import__("kumanda_winid").setup()

    try:
        httpd = server.make_server(args.port)
    except OSError:
        # The other copy may still be starting: keep trying to signal it for a short while.
        for _ in range(6):
            time.sleep(0.5)
            if kumanda_tray.signal_running(server.DATA_DIR):
                return 0
        if webview is None:
            show_message(f"Port {args.port}: League Remote zaten çalışıyor olabilir.\nLeague Remote may already be running.")
            return 1
        webview.create_window(APP_NAME, html=port_in_use_html(args.port), width=520, height=260)
        webview.start()
        return 1

    threading.Thread(target=httpd.serve_forever, name="kumanda-http", daemon=True).start()
    __import__("kumanda_telemetry").note_startup((time.monotonic() - _T0) * 1000)  # from launch to ready to serve
    server.start_discovery()  # let the phone app find the computer without a QR (Bonjour)
    # macOS: keep App Nap from suspending the server while it sits in the menu bar with a hidden window.
    __import__("kumanda_awake").prevent_app_nap()
    if sys.stdout:  # the windowed build usually has no stdout
        try:
            server.print_banner(qr=False)
        except Exception:  # noqa: BLE001 - informational output; failing to write must not stop the app
            pass

    if webview is None:
        run_in_browser(args.port, window_error)
        return shutdown(httpd)

    api = WindowApi()
    window = webview.create_window(
        APP_NAME,
        f"http://127.0.0.1:{args.port}/desktop.html",
        width=WINDOW_SIZE[0], height=WINDOW_SIZE[1],
        # Fixed-size window: no resizing and no full screen.
        resizable=False,
        fullscreen=False,
        hidden=args.background,
        background_color="#0B1220",
        text_select=True,
        js_api=api,
    )
    api.attach(window)
    window.events.shown += lambda: lock_window(window)
    instance = setup_tray(window, server.DATA_DIR, args.background)
    updater = start_updater(server, window)
    if rename == "pending":
        # Windows: the window's firewall banner asks for the approval; once given, move and restart.
        def allowed():
            if _rename is not None and _rename.approved():
                threading.Timer(0.8, lambda: (_quit_app or window.destroy)()).start()  # let the reply reach the page
        server.FIREWALL.on_rename_allowed = allowed
    # private_mode=False: keep the language choice (localStorage) across launches
    try:
        webview.start(private_mode=False, storage_path=os.path.join(server.DATA_DIR, "webview"), debug=args.debug)
    except Exception:  # noqa: BLE001 - e.g. no WebView2 runtime
        run_in_browser(args.port, __import__("traceback").format_exc())
    if instance is not None:
        instance.close()
    if updater is not None:
        updater.stop()
    return shutdown(httpd)


# Set by setup_tray: how to quit for real (the tray turns the window's X into "hide").
_quit_app = None
_rename = None  # kumanda_rename.Rename while a Windows move waits for the firewall approval


def start_rename(server, argv=None):
    """Packaged app only: move an install from the old name (see kumanda_rename). Returns "restart" (quit now),
    "pending" (Windows, waiting for the firewall approval) or None; finishes an earlier move in the background."""
    import kumanda_paths
    import kumanda_rename
    if not kumanda_paths.is_frozen():
        return None
    global _rename
    try:
        firewall = server.FIREWALL if server.FIREWALL.supported else None
        rename = kumanda_rename.Rename(server.DATA_DIR, list(sys.argv[1:] if argv is None else argv), __version__,
                                       firewall=firewall)
        result = rename.at_start()
        if result == "pending":
            _rename = rename
        if result is None:
            threading.Thread(target=kumanda_rename.finish, args=(server.DATA_DIR,), name="kumanda-rename",
                             daemon=True).start()
        return result
    except Exception:  # noqa: BLE001 - the move is optional; never block startup
        write_crash_log()
        return None
_window_hidden = None
_show_window = None


def start_updater(server, window):
    """Background update checks for the packaged app (see kumanda_update)."""
    import kumanda_paths
    import kumanda_update
    if not kumanda_update.enabled(kumanda_paths.is_frozen()):
        return None
    try:
        current = os.environ.get("KUMANDA_FAKE_VERSION") or __version__  # dev testing only
        updater = kumanda_update.Updater(
            current, server.DATA_DIR,
            phase_and_phone=server.update_gate,
            quit_app=_quit_app or window.destroy,
            window_hidden=_window_hidden or (lambda: False),
            # The phone asked for the update: bring the window up so the progress banner is seen.
            on_requested=_show_window or window.show,
        )
        server.updater = updater
        updater.start()
        return updater
    except Exception:  # noqa: BLE001 - updates are optional; never block startup
        write_crash_log()
        return None


def setup_tray(window, data_dir, background):
    """Tray / menu bar icon, launch at login and the single-instance listener.
    If the tray cannot be set up (e.g. pystray missing) the window works as before: closing it quits the app."""
    import kumanda_tray
    try:
        settings = kumanda_tray.DesktopSettings(data_dir)
        autostart = kumanda_tray.Autostart()
        if not os.environ.get("KUMANDA_NO_AUTOSTART"):  # test runs: leave this computer's login items alone
            kumanda_tray.apply_autostart(settings, autostart)
        if sys.platform.startswith("win"):
            import kumanda_tray_win
            backend = kumanda_tray_win.WinTray(window)
        elif sys.platform == "darwin":
            import kumanda_tray_mac
            backend = kumanda_tray_mac.MacTray(window)
        else:
            backend = None
        if backend is None:
            on_show = window.show
        else:
            controller = kumanda_tray.TrayController(backend)
            controller.visible = not background
            if sys.platform == "darwin":
                backend.install(controller, hidden=background)
            else:
                backend.install(controller)
            on_show = controller.show
            global _quit_app, _window_hidden, _show_window
            _quit_app = controller.quit
            _window_hidden = lambda: not controller.visible
            _show_window = controller.show
        # Show the approval window when a pairing request comes from a phone (open from tray, bring forward).
        sys.modules["server"].on_pair_request = on_show
        instance = kumanda_tray.InstanceServer(data_dir, on_show)
        instance.start()
        return instance
    except Exception:  # noqa: BLE001
        write_crash_log()
        sys.modules["server"].on_pair_request = window.show
        if background:
            window.show()  # without an icon a hidden window would be unreachable
        return None


def shutdown(httpd):
    """The window (or message) closed: stop the server and exit."""
    httpd.shutdown()
    httpd.server_close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        log = write_crash_log()
        show_message("League Remote başlatılamadı. / League Remote couldn't start.\n\n"
                     + (f"{log}" if log else "") , error=True)
        sys.exit(1)
