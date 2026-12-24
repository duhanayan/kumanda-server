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


def window_form(window):
    """The WinForms form behind a pywebview window, or None."""
    try:
        from webview.platforms import winforms
        return winforms.BrowserView.instances.get(window.uid)
    except Exception:  # noqa: BLE001 - not the WinForms backend, or it is not loaded
        return None


def post_to_window(form, work):
    """Runs `work` on the window's thread without waiting for it. BeginInvoke is a method call, so pythonnet lets go
    of Python's lock while it runs; it only queues the work and returns."""
    from System import Action
    form.BeginInvoke(Action(work))


def bring_forward(form):
    """Runs on the window's thread: show, undo a minimize, and come to the front. Windows does not let a background
    app bring itself forward; being "topmost" for a moment gets the window in front of the others."""
    try:
        from System.Windows.Forms import FormWindowState
        form.Show()
        if form.WindowState == FormWindowState.Minimized:
            form.WindowState = FormWindowState.Normal
        form.Activate()
        form.TopMost = True
        form.TopMost = False
    except Exception:  # noqa: BLE001 - the window is closing: nothing to bring forward
        pass


class WinTray:
    def __init__(self, window):
        self.window = window
        self.controller = None
        self.icon = None

    # --- TrayController arka ucu ---
    def show_window(self):
        """Shows the window and brings it in front of the others. Called from the tray thread and from the thread
        that answers a second start, never from the window's own thread.

        Everything is handed to the window's thread in one piece and this thread does not wait for it. Changing the
        window from here froze the whole app for a minute or more (seen on 1.7.3): assigning to the window's `on_top`
        sets a property of the form, which pythonnet does while holding Python's lock, and Windows makes it wait for
        the window's thread; if the window's thread was just then waiting for Python (the page had called
        `pywebview.api`), neither could go on, and with the lock held every other thread stopped too.
        """
        form = window_form(self.window)
        if form is None:  # no form (the window is not up yet, or another backend): pywebview's own calls, which wait
            self.window.show()
            self.window.restore()
            return
        post_to_window(form, lambda: bring_forward(form))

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
