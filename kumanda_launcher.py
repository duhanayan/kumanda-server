"""Launching the League client from the phone (`POST /api/client/launch`).

While the client is closed, starts the Riot Client with the League product:

- Windows: `RiotClientServices.exe --launch-product=league_of_legends --launch-patchline=live`. The path comes from
  `C:\\ProgramData\\Riot Games\\RiotClientInstalls.json`, the League uninstall entry in the registry
  (`Riot Game league_of_legends.live` → `UninstallString`) and the default install folders, in that order.
- macOS: `/Users/Shared/Riot Games/RiotClientInstalls.json` or the default
  `/Users/Shared/Riot Games/Riot Client.app`; its `Contents/MacOS/RiotClientServices` with the same arguments.

If the Riot Client is already open (on macOS it starts in the background at login), a new process ignores the
arguments and only brings the window forward. So the Riot Client's local API is tried first (port and password from
the lockfile, `POST /product-launcher/v1/products/league_of_legends/patchlines/live`); without the API the process is
started and the same API call is retried for a while once the Riot Client is up.

Result: `already_running` (client open), `launching` (started, or started a moment ago),
`not_found` (Riot Client not found or platform unsupported). The client can take up to a minute to open (LCU
appearing); pressing again during that time does not start it a second time (LAUNCH_COOLDOWN).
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
LAUNCH_COOLDOWN = 90  # s: pressing again within this time starts no new process, returns "launching"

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
RIOT_API_AUTH = "/rso-auth/v1/authorization"  # 200 if signed in
FOLLOW_UP_SECONDS = 300  # keeps trying to open League via the API this long, until the Riot Client is up and signed in
FOLLOW_UP_EVERY = 2
# The follow-up checks often right after the launch (the Riot Client opens within seconds), then less often while it
# waits for the player to sign in: (seconds since the launch, wait between checks).
FOLLOW_UP_BACKOFF = ((30, FOLLOW_UP_EVERY), (90, 5), (FOLLOW_UP_SECONDS, 10))
STAGE_WINDOW = 600  # s: the stage is reported this long after a launch
STAGE_CACHE = 2  # s: the stage query (Riot Client API) runs no more often than this

# Launch stages (`/api/state` → `launch.stage`, while the client is not connected).
STAGE_RIOT_CLIENT = "riot_client"  # Riot Client opening
STAGE_SIGN_IN = "sign_in"  # Riot Client open, waiting for sign-in
STAGE_LEAGUE = "league"  # League opening (including updates)

# Windows: no console, the process lives independently of League Remote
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
    """RiotClientInstalls.json → its paths (rc_live, rc_default, rc_beta in that order, then the rest)."""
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
    """RiotClientServices.exe from the League uninstall entry in the registry (HKCU, then HKLM)."""
    try:
        import winreg  # noqa: PLC0415 (Windows only)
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
    """Riot Client paths to try (Windows: .exe, macOS: .app), in priority order."""
    p = _platform(plat)
    if p == "win":
        return _installs_json_paths(WIN_INSTALLS_JSON) + list(registry()) + WIN_DEFAULTS
    if p == "mac":
        return _installs_json_paths(MAC_INSTALLS_JSON) + [MAC_DEFAULT_APP]
    return []


def _executable(path, plat=None):
    """The executable for a candidate path: for an .app, the RiotClientServices inside."""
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
    """Starts the Riot Client with the League product, independent of League Remote."""
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "close_fds": True, "cwd": os.path.dirname(exe) or None}
    if _platform(plat) == "win":
        kwargs["creationflags"] = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([exe, *LAUNCH_ARGS], **kwargs)  # noqa: S603 (fixed arguments)


def riot_lockfile(plat=None):
    """Path of the lockfile holding the Riot Client's local API info."""
    p = _platform(plat)
    if p == "mac":
        return os.path.expanduser("~/Library/Application Support/Riot Games/Riot Client/Config/lockfile")
    if p == "win":
        base = os.environ.get("LOCALAPPDATA")
        return os.path.join(base, "Riot Games", "Riot Client", "Config", "lockfile") if base else None
    return None


def read_lockfile(path):
    """lockfile → (port, password) or None. Format: `name:pid:port:password:protocol`."""
    try:
        with open(path, encoding="utf-8") as f:
            parts = f.read().strip().split(":")
    except (OSError, TypeError, UnicodeDecodeError):
        return None
    if len(parts) < 4 or not parts[2].isdigit() or not parts[3]:
        return None
    return int(parts[2]), parts[3]


def _riot_request(method, path, plat=None, lockfile=None, opener=None):
    """Request to the Riot Client's local API: the HTTP status code, or None if the Riot Client is closed (no lockfile,
    cannot connect)."""
    creds = read_lockfile(lockfile or riot_lockfile(plat))
    if not creds:
        return None
    port, password = creds
    token = base64.b64encode(f"riot:{password}".encode()).decode()
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", data=b"" if method == "POST" else None,
                                 method=method, headers={"Authorization": f"Basic {token}"})
    ctx = ssl._create_unverified_context()  # noqa: S323 - the Riot Client uses a self-signed certificate locally
    try:
        open_ = opener or (lambda r: urllib.request.urlopen(r, timeout=5, context=ctx))  # noqa: S310
        with open_(req) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, ValueError):
        return None


def riot_signed_in(plat=None, lockfile=None, opener=None):
    """Whether the Riot Client is signed in: True / False; None if it is closed (API not responding)."""
    code = _riot_request("GET", RIOT_API_AUTH, plat, lockfile, opener)
    return None if code is None else code == 200


def riot_api_launch(plat=None, lockfile=None, opener=None):
    """Tells the open Riot Client to launch League. True on success; False if the Riot Client is closed or the
    request is rejected."""
    code = _riot_request("POST", RIOT_API_LAUNCH, plat, lockfile, opener)
    return code is not None and 200 <= code < 300


def _start_thread(fn):
    threading.Thread(target=fn, name="league-launch", daemon=True).start()


class Launcher:
    """`is_running()`: whether the League client (LCU) is open. Tests replace the other dependencies."""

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
        """`already_running` | `launching` | `not_found`. Raises OSError if the process cannot be started."""
        if self.is_running():
            self._launched_at = None
            self._stage_at = None
            return ALREADY_RUNNING
        with self._lock:
            now = self.clock()
            if self._launched_at is not None and now - self._launched_at < LAUNCH_COOLDOWN:
                return LAUNCHING
            signed_in = self.signed_in()
            # Riot Client open and signed in: a new process with arguments only brings the window forward; use the API.
            if signed_in and self.api_launch():
                self._started(now, STAGE_LEAGUE)
                self.log("  launching the League client (Riot Client API)")
                return LAUNCHING
            if signed_in is None:
                exe = self.find()
                if not exe:
                    return NOT_FOUND
                self.spawn(exe)
                self.log(f"  launching the League client: {exe}")
                stage = STAGE_RIOT_CLIENT
            else:
                self.log("  League client: waiting for sign-in in the Riot Client")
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
        """If the Riot Client just opened or awaits sign-in: launches League via the API once signed in.

        Checks every 2 s at first, then every 5 and 10 s (FOLLOW_UP_BACKOFF). The League process scan (is_running) runs
        only once the Riot Client is signed in: League cannot run before that, and the scan is the costly part."""
        waited = 0
        while waited < FOLLOW_UP_SECONDS:
            step = next(every for until, every in FOLLOW_UP_BACKOFF if waited < until)
            self.sleep(step)
            waited += step
            if not self.signed_in():
                continue
            if self.is_running():
                return
            if self.api_launch():
                self._stage = STAGE_LEAGUE
                self.log("  launching the League client (via the API after the Riot Client opened)")
                return

    def stage(self):
        """After a launch from the phone, the stage until the client connects (`riot_client` | `sign_in` | `league`);
        None if there was no launch or it is too old. Called when the client is known to be disconnected."""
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
        """The client connected: stage reporting ends."""
        self._stage_at = None
