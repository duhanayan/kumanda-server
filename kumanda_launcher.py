"""League istemcisini telefondan başlatma (`POST /api/client/launch`).

İstemci kapalıyken Riot Client'ı League ürünüyle başlatır:

- Windows: `RiotClientServices.exe --launch-product=league_of_legends --launch-patchline=live`. Yol sırasıyla
  `C:\\ProgramData\\Riot Games\\RiotClientInstalls.json`, kayıt defterindeki League kaldırma kaydı
  (`Riot Game league_of_legends.live` → `UninstallString`) ve varsayılan kurulum klasörlerinden bulunur.
- macOS: `/Users/Shared/Riot Games/RiotClientInstalls.json` ya da varsayılan
  `/Users/Shared/Riot Games/Riot Client.app`; içindeki `Contents/MacOS/RiotClientServices` aynı argümanlarla.

Riot Client zaten açıksa (macOS'ta açılışta arka planda başlar) yeni süreç argümanları yok sayıp yalnız pencereyi
öne getirir. Bu yüzden önce Riot Client'ın yerel API'si denenir (lockfile'daki port ve parola ile
`POST /product-launcher/v1/products/league_of_legends/patchlines/live`); API yoksa süreç başlatılır ve Riot Client
ayağa kalkınca aynı API çağrısı bir süre yeniden denenir.

Sonuç: `already_running` (istemci açık), `launching` (başlatıldı ya da az önce başlatılmıştı),
`not_found` (Riot Client bulunamadı ya da platform desteklenmiyor). İstemcinin açılması (LCU'nun gelmesi)
bir dakikayı bulabilir; bu sürede tekrar basılırsa ikinci kez başlatılmaz (LAUNCH_COOLDOWN).
"""

import base64
import json
import os
import posixpath
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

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

RIOT_API_LAUNCH = "/product-launcher/v1/products/league_of_legends/patchlines/live"
RIOT_API_AUTH = "/rso-auth/v1/authorization"  # oturum açıksa 200
FOLLOW_UP_SECONDS = 300  # Riot Client açılıp oturum açılana kadar League'i API ile açmayı bu kadar dener
FOLLOW_UP_EVERY = 2
STAGE_WINDOW = 600  # sn: başlatmadan sonra aşama bu kadar süre bildirilir
STAGE_CACHE = 2  # sn: aşama sorgusu (Riot Client API) bu sıklıktan fazla yapılmaz

# Başlatma aşamaları (`/api/state` → `launch.stage`, istemci bağlı değilken).
STAGE_RIOT_CLIENT = "riot_client"  # Riot Client açılıyor
STAGE_SIGN_IN = "sign_in"  # Riot Client açık, oturum açılması bekleniyor
STAGE_LEAGUE = "league"  # League açılıyor (güncelleme dahil)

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


def riot_lockfile(plat=None):
    """Riot Client'ın yerel API bilgisini tutan lockfile'ın yolu."""
    p = _platform(plat)
    if p == "mac":
        return os.path.expanduser("~/Library/Application Support/Riot Games/Riot Client/Config/lockfile")
    if p == "win":
        base = os.environ.get("LOCALAPPDATA")
        return os.path.join(base, "Riot Games", "Riot Client", "Config", "lockfile") if base else None
    return None


def read_lockfile(path):
    """lockfile → (port, parola) ya da None. Biçim: `ad:pid:port:parola:protokol`."""
    try:
        with open(path, encoding="utf-8") as f:
            parts = f.read().strip().split(":")
    except (OSError, TypeError, UnicodeDecodeError):
        return None
    if len(parts) < 4 or not parts[2].isdigit() or not parts[3]:
        return None
    return int(parts[2]), parts[3]


def _riot_request(method, path, plat=None, lockfile=None, opener=None):
    """Riot Client'ın yerel API'sine istek: HTTP durum kodu, Riot Client kapalıysa (lockfile yok, bağlanılamıyor)
    None."""
    creds = read_lockfile(lockfile or riot_lockfile(plat))
    if not creds:
        return None
    port, password = creds
    token = base64.b64encode(f"riot:{password}".encode()).decode()
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", data=b"" if method == "POST" else None,
                                 method=method, headers={"Authorization": f"Basic {token}"})
    ctx = ssl._create_unverified_context()  # noqa: S323 - Riot Client yerelde kendinden imzalı sertifika kullanır
    try:
        open_ = opener or (lambda r: urllib.request.urlopen(r, timeout=5, context=ctx))  # noqa: S310
        with open_(req) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, ValueError):
        return None


def riot_signed_in(plat=None, lockfile=None, opener=None):
    """Riot Client'ta oturum açık mı: True / False; Riot Client kapalıysa (API yanıt vermiyor) None."""
    code = _riot_request("GET", RIOT_API_AUTH, plat, lockfile, opener)
    return None if code is None else code == 200


def riot_api_launch(plat=None, lockfile=None, opener=None):
    """Açık Riot Client'a League'i başlatmasını söyler. Başarılıysa True; Riot Client kapalıysa ya da istek
    reddedilirse False."""
    code = _riot_request("POST", RIOT_API_LAUNCH, plat, lockfile, opener)
    return code is not None and 200 <= code < 300


def _start_thread(fn):
    threading.Thread(target=fn, name="league-launch", daemon=True).start()


class Launcher:
    """`is_running()`: League istemcisi (LCU) açık mı. Diğer bağımlılıklar testte değiştirilir."""

    def __init__(self, is_running, find=find_riot_client, spawn=_spawn, clock=time.monotonic, log=print,
                 api_launch=riot_api_launch, signed_in=riot_signed_in, background=_start_thread, sleep=time.sleep):
        self.is_running = is_running
        self.find = find
        self.spawn = spawn
        self.clock = clock
        self.log = log
        self.api_launch = api_launch
        self.signed_in = signed_in
        self.background = background
        self.sleep = sleep
        self._lock = threading.Lock()
        self._launched_at = None
        self._stage_at = None
        self._stage = None
        self._stage_checked = None

    def launch(self):
        """`already_running` | `launching` | `not_found`. Süreç başlatılamazsa OSError yükselir."""
        if self.is_running():
            self._launched_at = None
            self._stage_at = None
            return ALREADY_RUNNING
        with self._lock:
            now = self.clock()
            if self._launched_at is not None and now - self._launched_at < LAUNCH_COOLDOWN:
                return LAUNCHING
            signed_in = self.signed_in()
            # Riot Client açık ve oturum açık: argümanlı yeni süreç yalnız pencereyi öne getirir; League'i API ile aç.
            if signed_in and self.api_launch():
                self._started(now, STAGE_LEAGUE)
                self.log("  League istemcisi başlatılıyor (Riot Client API)")
                return LAUNCHING
            if signed_in is None:
                exe = self.find()
                if not exe:
                    return NOT_FOUND
                self.spawn(exe)
                self.log(f"  League istemcisi başlatılıyor: {exe}")
                stage = STAGE_RIOT_CLIENT
            else:
                self.log("  League istemcisi: Riot Client'ta oturum açılması bekleniyor")
                stage = STAGE_SIGN_IN if not signed_in else STAGE_LEAGUE
            self._started(now, stage)
            self.background(self._follow_up)
            return LAUNCHING

    def _started(self, now, stage):
        self._launched_at = now
        self._stage_at = now
        self._stage = stage
        self._stage_checked = now

    def _follow_up(self):
        """Riot Client yeni açıldıysa ya da oturum bekliyorsa: oturum açılınca League'i API ile açar."""
        tries = max(1, FOLLOW_UP_SECONDS // FOLLOW_UP_EVERY)
        for _ in range(tries):
            self.sleep(FOLLOW_UP_EVERY)
            if self.is_running():
                return
            if self.signed_in() and self.api_launch():
                self._stage = STAGE_LEAGUE
                self.log("  League istemcisi başlatılıyor (Riot Client açıldıktan sonra API ile)")
                return

    def stage(self):
        """Telefondan başlatıldıktan sonra istemci bağlanana kadar aşama (`riot_client` | `sign_in` | `league`);
        başlatma yoksa ya da çok eskiyse None. İstemcinin bağlı olmadığı biliniyorken çağrılır."""
        at = self._stage_at
        if at is None:
            return None
        now = self.clock()
        if now - at > STAGE_WINDOW:
            self._stage_at = None
            return None
        if self._stage == STAGE_LEAGUE:
            return STAGE_LEAGUE
        if self._stage_checked is None or now - self._stage_checked >= STAGE_CACHE:
            self._stage_checked = now
            signed_in = self.signed_in()
            self._stage = STAGE_RIOT_CLIENT if signed_in is None else STAGE_SIGN_IN if not signed_in else STAGE_LEAGUE
        return self._stage

    def reset_stage(self):
        """İstemci bağlandı: aşama bildirimi biter."""
        self._stage_at = None
