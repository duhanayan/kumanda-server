"""League Remote - Windows tray icon (pystray + Pillow).

The window's X and minimize buttons hide the window; left click on the icon brings it back,
right-click menu: Open / Quit.
pystray's win32 backend runs its own message loop on the thread it runs on; pywebview stays on the
main thread.
"""

import os
import sys
import threading

import pystray
from PIL import Image

import kumanda_paths

SM_SHUTTINGDOWN = 0x2000


def icon_path():
    here = kumanda_paths.resource_dir(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "assets", "icon", "kumanda.ico")


def load_icon():
    path = icon_path()
    if os.path.exists(path):
        return Image.open(path)
    return Image.new("RGBA", (64, 64), (242, 217, 140, 255))  # plain color if there is no icon


class _Icon(pystray.Icon):
    """pystray saves the image again as an .ico with PNG frames, which some Windows paths draw with inverted colors
    (notification header). Load our own .ico (BMP frames, scripts/ico.py) for the tray handle instead."""

    def _assert_icon_handle(self):
        if getattr(self, "_icon_handle", None):
            return
        try:
            from pystray._util import win32
            path = icon_path()
            if os.path.exists(path):
                handle = win32.LoadImage(None, path, win32.IMAGE_ICON, 0, 0,
                                         win32.LR_DEFAULTSIZE | win32.LR_LOADFROMFILE)
                if handle:
                    self._icon_handle = handle
                    return
        except Exception:  # noqa: BLE001 - fall back to pystray's own handling
            pass
        super()._assert_icon_handle()


def session_ending():
    """True if Windows is logging off/restarting: then do not block closing."""
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetSystemMetrics(SM_SHUTTINGDOWN))
    except Exception:  # noqa: BLE001
        return False


class WinTray:
    def __init__(self, window):
        self.window = window
        self.controller = None
        self.icon = None

    # --- TrayController arka ucu ---
    def show_window(self):
        self.window.show()
        self.window.restore()  # restore if it was hidden while minimized
        # Windows blocks a background app from bringing itself forward; briefly making it "topmost"
        # brings the window in front of the others.
        try:
            self.window.on_top = True
            self.window.on_top = False
        except Exception:  # noqa: BLE001
            pass

    def hide_window(self):
        self.window.hide()

    def notify(self, title, text):
        if self.icon is not None:
            self.icon.notify(text, title)

    def quit_app(self):
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.window.destroy()  # webview.start() returns, main shuts the server down
        except Exception:  # noqa: BLE001 - the window never started (browser fallback): nothing else would end the app
            os._exit(0)

    # --- setup ---
    def install(self, controller):
        self.controller = controller
        c, t = controller, controller.text

        def on_closing():
            if c.quitting or session_ending():
                return True
            # Hide off the UI thread (the closing event runs on the UI thread)
            threading.Thread(target=c.hide, daemon=True).start()
            return False

        self.window.events.closing += on_closing
        self.window.events.minimized += lambda: c.hide()

        menu = pystray.Menu(
            pystray.MenuItem(t["open"], lambda icon, item: c.show(), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t["quit"], lambda icon, item: c.quit()),
        )
        self.icon = _Icon("League Remote", load_icon(), "League Remote", menu)
        threading.Thread(target=self.icon.run, name="kumanda-tray", daemon=True).start()


def self_test_info():
    return {"backend": "pystray", "pystray": getattr(pystray, "__version__", "?"),
            "icon": os.path.exists(icon_path()), "platform": sys.platform,
            "image": load_icon().size}
