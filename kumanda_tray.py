"""League Remote - tray / menu bar, single instance and launch at login (platform-independent part).

- Closing the window (also minimizing on Windows) does not quit the app; it keeps running in the tray
  (menu bar on macOS). A notification says so on the first hide of the session.
- Single instance: the running app writes `desktop-instance.json` (port + random token) to the data
  folder and listens on a small socket on 127.0.0.1. A second launch sends "show" to it and exits
  quietly; the running window comes forward. A stale file (crash) fails to connect and is ignored.
- Launch at login: on by default at first run; the user's choice is stored in `desktop.json`.
  Windows: HKCU\\...\\Run "League Remote"; macOS: ~/Library/LaunchAgents/com.leagueremote.desktop.plist.
  The entries of versions before 1.7.3 (Run "Kumanda", com.kumanda.server.plist) are removed at every start, so
  Windows / macOS never try to start the old, moved or deleted exe at login.
  Only in the packaged app (sys.frozen); from source it reports "unavailable".

Platform-specific UI: kumanda_tray_win.py (pystray), kumanda_tray_mac.py (PyObjC).
This file uses only the Python standard library.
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
WIN_RUN_VALUE = "League Remote"
MAC_AGENT_LABEL = "com.leagueremote.desktop"
LEGACY_WIN_RUN_VALUE = "Kumanda"
LEGACY_MAC_AGENT_LABEL = "com.kumanda.server"


# ---------------------------------------------------------------------------
# Texts (the desktop page language lives on the web side; here the OS language: TR / EN)
# ---------------------------------------------------------------------------
TEXTS = {
    "tr": {
        "open": "League Remote'u aç",
        "quit": "Çıkış",
        "hidden_win": "League Remote sistem tepsisinde.",
        "hidden_mac": "League Remote menü çubuğunda.",
    },
    "en": {
        "open": "Open League Remote",
        "quit": "Quit",
        "hidden_win": "League Remote is in the system tray.",
        "hidden_mac": "League Remote is in the menu bar.",
    },
}


def pick_language(codes):
    """Reduces the first of the language codes ("tr_TR", "tr-TR", "en-US"…) to TR/EN."""
    for code in codes:
        if code:
            return "tr" if str(code).lower().replace("-", "_").split("_")[0] == "tr" else "en"
    return "en"


def os_language():
    """The OS UI language: "tr" or "en"."""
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
    except Exception:  # noqa: BLE001 - fall back to environment variables if no language found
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
    """Desktop settings. No file means first run; launch at login is on by default."""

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
# Launch at login
# ---------------------------------------------------------------------------
def windows_run_command(exe):
    """HKCU\\...\\Run value: quoted exe path + --background."""
    return f'"{exe}" {BACKGROUND_FLAG}'


def mac_agent_path(home, label=MAC_AGENT_LABEL):
    # macOS-only path: always POSIX separators, even when computed (or tested) on Windows.
    return posixpath.join(home, "Library", "LaunchAgents", label + ".plist")


def mac_agent_plist(exe):
    """LaunchAgent content: at login the .app's executable starts with --background."""
    return {
        "Label": MAC_AGENT_LABEL,
        "ProgramArguments": [exe, BACKGROUND_FLAG],
        "RunAtLoad": True,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
    }


def app_executable(exe=None):
    """The file to run at login. On macOS sys.executable is already League Remote.app/Contents/MacOS/League Remote."""
    return exe or sys.executable


class _WinRegistry:
    """HKCU Run key (imported on Windows only). Tests pass a fake."""

    def get(self, name=WIN_RUN_VALUE):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
                return winreg.QueryValueEx(k, name)[0]
        except OSError:
            return None

    def set(self, value, name=WIN_RUN_VALUE):
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)

    def delete(self, name=WIN_RUN_VALUE):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except OSError:
            pass


class Autostart:
    """Launch-at-login entry. Unavailable from source (not frozen): writes nothing."""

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
        """The stored value (Windows: command text, macOS: plist dict) or None."""
        if self.platform.startswith("win"):
            return self.registry().get()
        try:
            with open(mac_agent_path(self.home), "rb") as f:
                return plistlib.load(f)
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None

    def is_enabled(self):
        return self.available and self.current() is not None

    def remove_legacy(self):
        """Removes the start-at-login entry of versions before 1.7.3 (it starts Kumanda.exe / the old agent label).
        True if one was there."""
        if not self.available:
            return False
        try:
            if self.platform.startswith("win"):
                if self.registry().get(LEGACY_WIN_RUN_VALUE) is None:
                    return False
                self.registry().delete(LEGACY_WIN_RUN_VALUE)
                return True
            os.remove(mac_agent_path(self.home, LEGACY_MAC_AGENT_LABEL))
            return True
        except OSError:
            return False

    def set(self, enabled):
        """Adds/removes the entry. Updates the path if the app moved. True on success."""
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
    """At startup: make the entry match the user's choice. On first run the choice (on) is saved.
    The pre-1.7.3 entry goes in any case; the user's choice (desktop.json) carries over to the new entry."""
    if settings.first_run:
        settings.data.setdefault("autostart", True)
        settings.save()
    if autostart.available:
        autostart.remove_legacy()
        autostart.set(settings.autostart)


# ---------------------------------------------------------------------------
# Single instance
# ---------------------------------------------------------------------------
class InstanceServer:
    """The running app: listens for "show" requests on a random port on 127.0.0.1."""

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
                return  # socket closed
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
                        except Exception:  # noqa: BLE001 - keep listening if the window cannot be shown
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
    """If another copy of the app is running, asks it to bring its window forward. True if it did."""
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
# Controller: window + tray UI
# ---------------------------------------------------------------------------
class HideNotifier:
    """The hide notification shows only once per session (on every close it would be annoying)."""

    def __init__(self, notify):
        self.notify = notify
        self.shown = False

    def on_hide(self):
        if self.shown:
            return False
        self.shown = True
        try:
            self.notify()
        except Exception:  # noqa: BLE001 - notification is best effort
            pass
        return True


class TrayController:
    """UI-independent behavior. `backend` provides:
    show_window(), hide_window(), notify(title, text), quit_app()."""

    def __init__(self, backend, lang=None):
        self.backend = backend
        self.text = texts(lang)
        self.quitting = False
        self.visible = True
        self.notifier = HideNotifier(self._notify_hidden)

    def _notify_hidden(self):
        key = "hidden_mac" if sys.platform == "darwin" else "hidden_win"
        self.backend.notify("League Remote", self.text[key])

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
