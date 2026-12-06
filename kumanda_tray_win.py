"""Kumanda — Windows tepsi simgesi (pystray + Pillow).

Pencerenin X'i ve küçültme düğmesi pencereyi gizler; simgeye sol tık pencereyi geri getirir,
sağ tık menüsü: Kumanda'yı aç / Bilgisayar açılınca başlat / Çıkış.
pystray'in win32 arka ucu kendi ileti döngüsünü çalıştığı iş parçacığında kurar; pywebview ana
iş parçacığında kalır.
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
    return Image.new("RGBA", (64, 64), (242, 217, 140, 255))  # simge yoksa düz renk


def session_ending():
    """Windows oturumu kapanıyor/yeniden başlıyorsa True: o zaman kapatmayı engelleme."""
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
        self.window.restore()  # küçültülmüş gizlendiyse normale döndür
        # Windows arka plandaki uygulamanın kendini öne almasını engeller; kısa süre "üstte" yapmak
        # pencereyi diğerlerinin önüne getirir.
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

    def refresh_menu(self):
        if self.icon is not None:
            self.icon.update_menu()

    def quit_app(self):
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:  # noqa: BLE001
                pass
        self.window.destroy()  # webview.start() döner, main sunucuyu kapatır

    # --- kurulum ---
    def install(self, controller):
        self.controller = controller
        c, t = controller, controller.text

        def on_closing():
            if c.quitting or session_ending():
                return True
            # Gizlemeyi UI iş parçacığının dışında yap (closing olayı UI iş parçacığında çalışır)
            threading.Thread(target=c.hide, daemon=True).start()
            return False

        self.window.events.closing += on_closing
        self.window.events.minimized += lambda: c.hide()

        menu = pystray.Menu(
            pystray.MenuItem(t["open"], lambda icon, item: c.show(), default=True),
            pystray.MenuItem(t["autostart"], lambda icon, item: c.toggle_autostart(),
                             checked=lambda item: c.autostart_enabled(),
                             enabled=lambda item: c.autostart_available()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t["quit"], lambda icon, item: c.quit()),
        )
        self.icon = pystray.Icon("Kumanda", load_icon(), "Kumanda", menu)
        threading.Thread(target=self.icon.run, name="kumanda-tray", daemon=True).start()


def self_test_info():
    return {"backend": "pystray", "pystray": getattr(pystray, "__version__", "?"),
            "icon": os.path.exists(icon_path()), "platform": sys.platform,
            "image": load_icon().size}
