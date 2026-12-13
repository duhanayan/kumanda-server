"""League istemcisini telefondan başlatma (`POST /api/client/launch`).

İstemci kapalıyken Riot Client'ı League ürünüyle başlatır:

- Windows: `RiotClientServices.exe --launch-product=league_of_legends --launch-patchline=live`. Yol sırasıyla
  `C:\\ProgramData\\Riot Games\\RiotClientInstalls.json`, kayıt defterindeki League kaldırma kaydı
  (`Riot Game league_of_legends.live` → `UninstallString`) ve varsayılan kurulum klasörlerinden bulunur.
- macOS: `/Users/Shared/Riot Games/RiotClientInstalls.json` ya da varsayılan
  `/Users/Shared/Riot Games/Riot Client.app`; içindeki `Contents/MacOS/RiotClientServices` aynı argümanlarla.

Sonuç: `already_running` (istemci açık), `launching` (başlatıldı ya da az önce başlatılmıştı),
`not_found` (Riot Client bulunamadı ya da platform desteklenmiyor). İstemcinin açılması (LCU'nun gelmesi)
bir dakikayı bulabilir; bu sürede tekrar basılırsa ikinci kez başlatılmaz (LAUNCH_COOLDOWN).
"""

import json
import os
import posixpath
import subprocess
import sys
import threading
import time

LAUNCH_ARGS = ["--launch-product=league_of_legends", "--launch-patchline=live"]
LAUNCH_COOLDOWN = 90  # sn: bu sürede yeniden basılırsa yeni süreç açılmaz, "launching" döner

WIN_INSTALLS_JSON = r"C:\ProgramData\Riot Games\RiotClientInstalls.json"
WIN_DEFAULTS = [
    r"C:\Riot Games\Riot Client\RiotClientServices.exe",
    r"C:\Program Files\Riot Games\Riot Client\RiotClientServices.exe",
    r"C:\Program Files (x86)\Riot Games\Riot Client\RiotClientServices.exe",
]
WIN_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Riot Game league_of_legends.live"

MAC_INSTALLS_JSON = "/Users/Shared/Riot Games/RiotClientInstalls.json"
MAC_DEFAULT_APP = "/Users/Shared/Riot Games/Riot Client.app"
# macOS paths always use "/", also when this code (or its tests) runs on Windows.
MAC_BINARY = posixpath.join("Contents", "MacOS", "RiotClientServices")

# Windows: konsol açılmasın, süreç Kumanda'dan bağımsız yaşasın
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

ALREADY_RUNNING, LAUNCHING, NOT_FOUND = "already_running", "launching", "not_found"


def _platform(plat=None):
    plat = plat or sys.platform
    if plat.startswith("win"):
        return "win"
    if plat == "darwin":
        return "mac"
    return None


def _installs_json_paths(path):
    """RiotClientInstalls.json → içindeki yollar (rc_live, rc_default, rc_beta sırasıyla, sonra diğerleri)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    keys = ["rc_live", "rc_default", "rc_beta"] + sorted(k for k in data if k not in ("rc_live", "rc_default", "rc_beta"))
    return [data[k] for k in keys if isinstance(data.get(k), str) and data[k].strip()]


def _uninstall_string_exe(value):
    """`"C:\\...\\RiotClientServices.exe" --uninstall-product=...` → exe yolu."""
    value = (value or "").strip()
    if value.startswith('"'):
        end = value.find('"', 1)
        return value[1:end] if end > 0 else ""
    low = value.lower()
    i = low.find(".exe")
    return value[: i + 4] if i >= 0 else ""


def _registry_exe():
    """Kayıt defterindeki League kaldırma kaydından RiotClientServices.exe (HKCU, sonra HKLM)."""
    try:
        import winreg  # noqa: PLC0415 (yalnızca Windows)
    except ImportError:
        return []
    found = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, WIN_UNINSTALL_KEY) as k:
                value, _ = winreg.QueryValueEx(k, "UninstallString")
        except OSError:
            continue
        exe = _uninstall_string_exe(str(value))
        if exe:
            found.append(exe)
    return found


def candidates(plat=None, registry=_registry_exe):
    """Denenecek Riot Client yolları (Windows: .exe, macOS: .app), öncelik sırasıyla."""
    p = _platform(plat)
    if p == "win":
        return _installs_json_paths(WIN_INSTALLS_JSON) + list(registry()) + WIN_DEFAULTS
    if p == "mac":
        return _installs_json_paths(MAC_INSTALLS_JSON) + [MAC_DEFAULT_APP]
    return []


def _executable(path, plat=None):
    """Aday yoldan çalıştırılacak dosya: .app ise içindeki RiotClientServices."""
    if _platform(plat) == "mac" and path.rstrip("/").endswith(".app"):
        return posixpath.join(path, MAC_BINARY)
    return path


def find_riot_client(plat=None, exists=os.path.isfile, registry=_registry_exe):
    """Kurulu RiotClientServices'in yolu; bulunamazsa None."""
    for path in candidates(plat, registry):
        exe = _executable(os.path.normpath(path) if _platform(plat) == "win" else path, plat)
        if exe and exists(exe):
            return exe
    return None


def _spawn(exe, plat=None):
    """Riot Client'ı League ürünüyle, Kumanda'dan bağımsız başlatır."""
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "close_fds": True, "cwd": os.path.dirname(exe) or None}
    if _platform(plat) == "win":
        kwargs["creationflags"] = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([exe, *LAUNCH_ARGS], **kwargs)  # noqa: S603 (sabit argümanlar)


class Launcher:
    """`is_running()`: League istemcisi (LCU) açık mı. Diğer bağımlılıklar testte değiştirilir."""

    def __init__(self, is_running, find=find_riot_client, spawn=_spawn, clock=time.monotonic, log=print):
        self.is_running = is_running
        self.find = find
        self.spawn = spawn
        self.clock = clock
        self.log = log
        self._lock = threading.Lock()
        self._launched_at = None

    def launch(self):
        """`already_running` | `launching` | `not_found`. Süreç başlatılamazsa OSError yükselir."""
        if self.is_running():
            self._launched_at = None
            return ALREADY_RUNNING
        with self._lock:
            now = self.clock()
            if self._launched_at is not None and now - self._launched_at < LAUNCH_COOLDOWN:
                return LAUNCHING
            exe = self.find()
            if not exe:
                return NOT_FOUND
            self.spawn(exe)
            self._launched_at = now
            self.log(f"  League istemcisi başlatılıyor: {exe}")
            return LAUNCHING
