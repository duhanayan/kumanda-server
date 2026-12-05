"""Kumanda — tepsi / menü çubuğu, tek örnek ve açılışta başlatma (platformdan bağımsız kısım).

- Pencere kapatılınca (Windows'ta küçültülünce de) uygulama kapanmaz, tepside (macOS'te menü
  çubuğunda) çalışmaya devam eder. Oturumdaki ilk gizlemede bir bildirim bunu söyler.
- Tek örnek: çalışan Kumanda, veri klasörüne `desktop-instance.json` (port + rastgele belirteç)
  yazar ve 127.0.0.1'de küçük bir soket dinler. İkinci açılış bu sokete "show" gönderip sessizce
  çıkar; çalışan pencere öne gelir. Dosya bayatsa (çökme) bağlantı kurulamaz, yok sayılır.
- Açılışta başlatma: ilk açılışta açık, kullanıcının seçimi `desktop.json`'da saklanır.
  Windows: HKCU\\...\\Run "Kumanda"; macOS: ~/Library/LaunchAgents/com.kumanda.server.plist.
  Yalnız paketlenmiş uygulamada (sys.frozen); kaynaktan çalışırken "kullanılamaz" der.

Platforma özgü arayüz: kumanda_tray_win.py (pystray), kumanda_tray_mac.py (PyObjC).
Bu dosya yalnız Python'un yerleşik kütüphanelerini kullanır.
"""

import hmac
import json
import os
import plistlib
import posixpath
import secrets
import socket
import sys
import threading

SETTINGS_NAME = "desktop.json"
INSTANCE_NAME = "desktop-instance.json"
BACKGROUND_FLAG = "--background"
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WIN_RUN_VALUE = "Kumanda"
MAC_AGENT_LABEL = "com.kumanda.server"


# ---------------------------------------------------------------------------
# Metinler (masaüstü sayfasının dili web tarafında; burada işletim sistemi dili: TR / EN)
# ---------------------------------------------------------------------------
TEXTS = {
    "tr": {
        "open": "Kumanda'yı aç",
        "autostart": "Bilgisayar açılınca başlat",
        "quit": "Çıkış",
        "hidden_win": "Kumanda arka planda çalışıyor — simgesi tepside. Tamamen kapatmak için "
                      "simgeye sağ tıklayıp Çıkış'ı seçin.",
        "hidden_mac": "Kumanda arka planda çalışıyor — simgesi menü çubuğunda. Tamamen kapatmak için "
                      "simgeden Çıkış'ı seçin.",
    },
    "en": {
        "open": "Open Kumanda",
        "autostart": "Start when the computer starts",
        "quit": "Quit",
        "hidden_win": "Kumanda is still running in the background — it's in the system tray. "
                      "Right-click the icon and choose Quit to exit.",
        "hidden_mac": "Kumanda is still running in the background — it's in the menu bar. "
                      "Choose Quit from its icon to exit.",
    },
}


def pick_language(codes):
    """Dil kodlarından ("tr_TR", "tr-TR", "en-US"…) ilkini TR/EN'e indirger."""
    for code in codes:
        if code:
            return "tr" if str(code).lower().replace("-", "_").split("_")[0] == "tr" else "en"
    return "en"


def os_language():
    """İşletim sisteminin arayüz dili: "tr" veya "en"."""
    codes = []
    try:
        if sys.platform.startswith("win"):
            import ctypes
            import locale
            langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            codes.append(locale.windows_locale.get(langid))
        elif sys.platform == "darwin":
            from Foundation import NSLocale
            codes.extend(str(x) for x in NSLocale.preferredLanguages()[:1])
    except Exception:  # noqa: BLE001 - dil bulunamazsa ortam değişkenlerine düş
        pass
    if not codes:
        import locale
        codes.append(os.environ.get("LC_ALL") or os.environ.get("LANG") or (locale.getlocale()[0] or ""))
    return pick_language(codes)


def texts(lang=None):
    return TEXTS.get(lang or os_language(), TEXTS["en"])


# ---------------------------------------------------------------------------
# Ayarlar (desktop.json)
# ---------------------------------------------------------------------------
class DesktopSettings:
    """Masaüstü ayarları. Dosya yoksa ilk açılıştır; açılışta başlatma varsayılan olarak açık."""

    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, SETTINGS_NAME)
        self.first_run = not os.path.exists(self.path)
        self.data = {}
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data = loaded
        except (OSError, ValueError):
            pass

    @property
    def autostart(self):
        return bool(self.data.get("autostart", True))

    @autostart.setter
    def autostart(self, value):
        self.data["autostart"] = bool(value)
        self.save()

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Açılışta başlatma
# ---------------------------------------------------------------------------
def windows_run_command(exe):
    """HKCU\\...\\Run değeri: tırnaklı exe yolu + --background."""
    return f'"{exe}" {BACKGROUND_FLAG}'


def mac_agent_path(home):
    # macOS-only path: always POSIX separators, even when computed (or tested) on Windows.
    return posixpath.join(home, "Library", "LaunchAgents", MAC_AGENT_LABEL + ".plist")


def mac_agent_plist(exe):
    """LaunchAgent içeriği: oturum açılınca .app'in çalıştırılabilir dosyası --background ile başlar."""
    return {
        "Label": MAC_AGENT_LABEL,
        "ProgramArguments": [exe, BACKGROUND_FLAG],
        "RunAtLoad": True,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
    }


def app_executable(exe=None):
    """Açılışta çalıştırılacak dosya. macOS'te sys.executable zaten Kumanda.app/Contents/MacOS/Kumanda."""
    return exe or sys.executable


class _WinRegistry:
    """HKCU Run anahtarı (yalnız Windows'ta içe aktarılır). Testler sahtesini verir."""

    def get(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
                return winreg.QueryValueEx(k, WIN_RUN_VALUE)[0]
        except OSError:
            return None

    def set(self, value):
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
            winreg.SetValueEx(k, WIN_RUN_VALUE, 0, winreg.REG_SZ, value)

    def delete(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, WIN_RUN_VALUE)
        except OSError:
            pass


class Autostart:
    """Oturum açılınca başlatma kaydı. Kaynaktan çalışırken (frozen değil) kullanılamaz: hiçbir şey yazmaz."""

    def __init__(self, platform=None, frozen=None, exe=None, home=None, registry=None):
        self.platform = platform or sys.platform
        self.frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        self.exe = app_executable(exe)
        self.home = home or os.path.expanduser("~")
        self._registry = registry

    @property
    def available(self):
        return self.frozen and (self.platform.startswith("win") or self.platform == "darwin")

    def registry(self):
        if self._registry is None:
            self._registry = _WinRegistry()
        return self._registry

    def expected(self):
        if self.platform.startswith("win"):
            return windows_run_command(self.exe)
        return mac_agent_plist(self.exe)

    def current(self):
        """Kayıtlı değer (Windows: komut metni, macOS: plist sözlüğü) ya da None."""
        if self.platform.startswith("win"):
            return self.registry().get()
        try:
            with open(mac_agent_path(self.home), "rb") as f:
                return plistlib.load(f)
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None

    def is_enabled(self):
        return self.available and self.current() is not None

    def set(self, enabled):
        """Kaydı ekler/kaldırır. Uygulama taşındıysa yol güncellenir. Başarılıysa True."""
        if not self.available:
            return False
        try:
            if enabled:
                if self.current() == self.expected():
                    return True
                if self.platform.startswith("win"):
                    self.registry().set(self.expected())
                else:
                    path = mac_agent_path(self.home)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".tmp"
                    with open(tmp, "wb") as f:
                        plistlib.dump(self.expected(), f)
                    os.replace(tmp, path)
            else:
                if self.platform.startswith("win"):
                    self.registry().delete()
                else:
                    try:
                        os.remove(mac_agent_path(self.home))
                    except FileNotFoundError:
                        pass
            return True
        except OSError:
            return False


def apply_autostart(settings, autostart):
    """Açılışta: kayıt kullanıcının seçimine uysun. İlk açılışta seçim (açık) dosyaya yazılır."""
    if settings.first_run:
        settings.data.setdefault("autostart", True)
        settings.save()
    if autostart.available:
        autostart.set(settings.autostart)


# ---------------------------------------------------------------------------
# Tek örnek
# ---------------------------------------------------------------------------
class InstanceServer:
    """Çalışan Kumanda: 127.0.0.1'de rastgele portta "show" isteklerini dinler."""

    def __init__(self, data_dir, on_show):
        self.path = os.path.join(data_dir, INSTANCE_NAME)
        self.on_show = on_show
        self.token = secrets.token_urlsafe(16)
        self.sock = None

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, name="kumanda-instance", daemon=True).start()
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "port": port, "token": self.token}, f)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except OSError:
            pass
        return port

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return  # soket kapandı
            try:
                with conn:
                    conn.settimeout(2)
                    data = b""
                    while b"\n" not in data and len(data) < 256:
                        chunk = conn.recv(256)
                        if not chunk:
                            break
                        data += chunk
                    token, _, cmd = data.decode("utf-8", "replace").strip().partition(" ")
                    if hmac.compare_digest(token, self.token) and cmd == "show":
                        conn.sendall(b"ok\n")
                        try:
                            self.on_show()
                        except Exception:  # noqa: BLE001 - pencere gösterilemezse dinlemeye devam
                            pass
                    else:
                        conn.sendall(b"no\n")
            except OSError:
                pass

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        try:
            with open(self.path, encoding="utf-8") as f:
                mine = json.load(f).get("token") == self.token
            if mine:
                os.remove(self.path)
        except (OSError, ValueError, AttributeError):
            pass


def signal_running(data_dir, timeout=2.0):
    """Başka bir Kumanda çalışıyorsa penceresini öne getirmesini ister. Getirdiyse True."""
    try:
        with open(os.path.join(data_dir, INSTANCE_NAME), encoding="utf-8") as f:
            info = json.load(f)
        port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(f"{token} show\n".encode())
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Denetleyici: pencere + tepsi arayüzü
# ---------------------------------------------------------------------------
class HideNotifier:
    """Gizleme bildirimi oturum başına yalnız bir kez (her kapatmada çıkması rahatsız eder)."""

    def __init__(self, notify):
        self.notify = notify
        self.shown = False

    def on_hide(self):
        if self.shown:
            return False
        self.shown = True
        try:
            self.notify()
        except Exception:  # noqa: BLE001 - bildirim en iyi çaba
            pass
        return True


class TrayController:
    """Arayüzden bağımsız davranış. `backend` şunları sağlar:
    show_window(), hide_window(), notify(title, text), quit_app(), refresh_menu()."""

    def __init__(self, backend, settings, autostart, lang=None):
        self.backend = backend
        self.settings = settings
        self.autostart = autostart
        self.text = texts(lang)
        self.quitting = False
        self.visible = True
        self.notifier = HideNotifier(self._notify_hidden)

    def _notify_hidden(self):
        key = "hidden_mac" if sys.platform == "darwin" else "hidden_win"
        self.backend.notify("Kumanda", self.text[key])

    def show(self):
        self.visible = True
        self.backend.show_window()

    def hide(self):
        if self.quitting:
            return
        self.visible = False
        self.backend.hide_window()
        self.notifier.on_hide()

    def quit(self):
        self.quitting = True
        self.backend.quit_app()

    def autostart_available(self):
        return self.autostart.available

    def autostart_enabled(self):
        return self.autostart.available and self.settings.autostart

    def toggle_autostart(self):
        if not self.autostart.available:
            return False
        want = not self.settings.autostart
        if self.autostart.set(want):
            self.settings.autostart = want
        try:
            self.backend.refresh_menu()
        except Exception:  # noqa: BLE001
            pass
        return self.settings.autostart
