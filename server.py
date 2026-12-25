#!/usr/bin/env python3
"""
League Remote server.

This program:
  1. Finds the League client running on this computer (port + temporary password).
  2. Serves the JSON API the phone app talks to and the desktop window's page.
  3. Forwards commands from the phone to the client's local API.

Uses only Python's standard library (optional: segno for QR,
httpx[http2] + cryptography for iPhone notifications).
To run:
    python3 server.py [--port 8765]
Desktop app (window + QR): python3 kumanda_desktop.py
"""

import base64
import codecs
import contextvars
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import ssl
import subprocess
import threading
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import kumanda_apns as apns
import kumanda_awake as awake_mod
import kumanda_autopilot as autopilot
import kumanda_discovery as discovery
import kumanda_firewall as firewall_mod
import kumanda_launcher as launcher_mod
import kumanda_lcu_events as lcu_events
import kumanda_log as difflog
import kumanda_outcome as outcome
import kumanda_telemetry as telemetry
import kumanda_winproc as winproc
import kumanda_live_activity as live_activity
import kumanda_pairing as pairing
import kumanda_paths as paths
import kumanda_push as push_mod
import kumanda_push_events as push_events
import kumanda_queue_names as queue_names

# The Windows console (cp1252, cp1254 on Turkish Windows, etc.) cannot write some characters; so that print()
# does not crash the app, output is switched to UTF-8 and unwritable characters become "?". In the windowed build
# stdout is usually None; but when launched from a launcher/shortcut Windows may hand over a stream in the local
# encoding where reconfigure does not help: then the stream is replaced with a UTF-8 wrapper.
def utf8_stream(stream):
    """Returns [stream] as a stream that writes UTF-8 (errors=replace); unchanged if that is not possible."""
    if stream is None:
        return None
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass
    try:
        if codecs.lookup(stream.encoding or "ascii").name == "utf-8" and getattr(stream, "errors", "") == "replace":
            return stream
    except (LookupError, TypeError):
        pass
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        return stream
    try:
        stream.flush()
        return io.TextIOWrapper(buffer, encoding="utf-8", errors="replace", line_buffering=True)
    except (ValueError, OSError):
        return stream


sys.stdout = utf8_stream(sys.stdout)
sys.stderr = utf8_stream(sys.stderr)

HERE = os.path.dirname(os.path.abspath(__file__))
# Read-only UI files (the PyInstaller folder in the packaged app)
WEB_DIR = os.path.join(paths.resource_dir(HERE), "web")
# Writable data: the repo folder when run from source, the user folder when packaged
DATA_DIR = paths.resolve_data_dir(HERE)
KEY_FILE = os.path.join(DATA_DIR, paths.KEY_NAME)
# A developer's own computer: an empty file with this name in the data folder. Phones that connect to it leave
# themselves out of the usage statistics (state field `testComputer`).
TEST_COMPUTER_FILE = os.path.join(DATA_DIR, "test-computer")
PORT = int(os.environ.get("PORT", "8765"))

# Default lockfile locations (fallback when the process scan finds nothing)
LOCKFILE_FALLBACKS = [
    r"C:\Riot Games\League of Legends\lockfile",
    "/Applications/League of Legends.app/Contents/LoL/lockfile",
]

# Modes shown first in the queue list (the rest follow alphabetically)
QUEUE_ORDER = [420, 440, 400, 490, 480, 450, 1700, 900]


# ---------------------------------------------------------------------------
# Access key: the phone cannot send commands without it.
# ---------------------------------------------------------------------------
def load_access_key():
    return paths.load_or_create_key(KEY_FILE)


ACCESS_KEY = load_access_key()
_key_lock = threading.Lock()


def rotate_access_key():
    """Makes a new key; the old one is invalid at once (phones rescan the QR)."""
    global ACCESS_KEY
    with _key_lock:
        ACCESS_KEY = paths.rotate_key(KEY_FILE, ACCESS_KEY)
    with _phones_lock:
        _kicked.clear()  # everyone pairs again with the new key
    PUSH.devices.clear()  # phones paired with the old key get no more notifications
    print("  New access key created; phones must rescan the QR code.")
    return ACCESS_KEY


# ---------------------------------------------------------------------------
# Talking to the League client
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Finding the client (platform specific)
# ---------------------------------------------------------------------------
DISCOVER_RETRY_SECONDS = 3
_WIN_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console window in the windowed app
_client_exe_dirs = []  # client install folder on Windows (for the lockfile)


def client_command_lines():
    """Command line of the LeagueClientUx process (empty text if not found)."""
    try:
        if sys.platform.startswith("win"):
            ps = ("Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" | "
                  "ForEach-Object { $_.CommandLine; 'EXE=' + $_.ExecutablePath }")
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                                 capture_output=True, text=True, timeout=8, errors="replace",
                                 creationflags=_WIN_NO_WINDOW).stdout
            for line in out.splitlines():
                if line.startswith("EXE=") and len(line) > 4:
                    folder = os.path.dirname(line[4:].strip())
                    if folder and folder not in _client_exe_dirs:
                        _client_exe_dirs.insert(0, folder)
            return out
        return subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


def parse_client_args(text):
    """(port, password) from the command line output. On Windows the values may be quoted."""
    for line in (text or "").splitlines():
        # The Riot Client carries the same arguments; only the League client (LeagueClientUx) line counts.
        if "LeagueClientUx" not in line or "--app-port=" not in line:
            continue
        port = re.search(r"--app-port=\"?(\d+)", line)
        token = re.search(r"--remoting-auth-token=\"?([\w-]+)", line)
        if port and token:
            return int(port.group(1)), token.group(1)
    return None


def lockfile_candidates():
    """Possible lockfile locations: the found client's folder first, then the defaults."""
    return [os.path.join(d, "lockfile") for d in _client_exe_dirs] + LOCKFILE_FALLBACKS


def read_lockfile(path):
    """(pid, port, password) from a client lockfile (name:pid:port:password:protocol), or None.
    pid is None when that field is not a number (the port and password are still usable)."""
    try:
        with open(path) as f:
            parts = f.read().strip().split(":")
        if len(parts) < 4:
            return None
        pid = int(parts[1]) if parts[1].strip().isdigit() else None
        return pid, int(parts[2]), parts[3]
    except (OSError, ValueError):
        return None


# Windows: look at the process list with ctypes first (kumanda_winproc) instead of starting PowerShell. Tests patch it.
WINDOWS_FAST_SCAN = sys.platform.startswith("win")
_CLIENT_NOT_RUNNING = object()  # the process list was read and has no League client
_CLIENT_EXES = ("leagueclientux.exe", "leagueclient.exe")


def windows_fast_find():
    """Finds the client without PowerShell. Returns (port, password), _CLIENT_NOT_RUNNING, or None when unsure.

    1. A Toolhelp32 snapshot lists processes; with no LeagueClientUx.exe / LeagueClient.exe the client is closed.
    2. With one running, the lockfile next to its executable gives port and password. Its pid must belong to a
       running League process (LeagueClient.exe writes it; it is also LeagueClientUx.exe's parent), so a stale
       lockfile from a crash is not trusted.
    None means "fall back to the PowerShell command line read": any error, no lockfile, or a pid that does not match."""
    try:
        procs = winproc.list_processes()
        if not procs:
            return None
        league = [(pid, ppid, (name or "").lower()) for pid, ppid, name in procs
                  if (name or "").lower() in _CLIENT_EXES]
        if not league:
            return _CLIENT_NOT_RUNNING
        alive = {pid for pid, _, _ in league}
        alive.update(ppid for _, ppid, name in league if name == "leagueclientux.exe")
        dirs = []
        for pid, _, _ in sorted(league, key=lambda p: p[2] != "leagueclientux.exe"):  # Ux first
            exe = winproc.image_path(pid)
            folder = os.path.dirname(exe) if isinstance(exe, str) and exe else ""
            if folder and folder not in dirs:
                dirs.append(folder)
        for folder in reversed(dirs):
            if folder not in _client_exe_dirs:
                _client_exe_dirs.insert(0, folder)
        paths_seen = set()
        for path in [os.path.join(d, "lockfile") for d in dirs] + lockfile_candidates():
            if path in paths_seen:
                continue
            paths_seen.add(path)
            info = read_lockfile(path)
            if info and info[0] in alive and 0 < info[1] < 65536 and info[2]:
                return info[1], info[2]
        return None
    except Exception:  # noqa: BLE001
        return None


class LCUOffline(Exception):
    """The client is closed or was not found."""


class _NotSent(ConnectionError):
    """Connecting to the client failed: the request never left this computer, so even a command may be retried."""


def _json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


class Err(dict):
    """Error/info body made by this server: fallback `message` + language independent `code`
    (+ optional `params`). A separate class so it is not confused with the client's (LCU) bodies."""


def err(code, message, **params):
    body = Err(message=message, code=code)
    if params:
        body["params"] = params
    return body


class BadInput(ValueError):
    """A phone command has a missing or malformed field: answered 400 BAD_REQUEST. Any other error inside a
    command is a bug and goes to the 500 path (error.log, error report)."""


_REQUIRED = object()


def _int_arg(a, key, default=_REQUIRED):
    """Integer field of a phone command; BadInput if missing (and no default) or not a number."""
    v = a.get(key, default) if isinstance(a, dict) else default
    if v is _REQUIRED:
        raise BadInput(f"missing {key}")
    if isinstance(v, bool):
        raise BadInput(f"invalid {key}")
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        raise BadInput(f"invalid {key}") from None


def _str_arg(a, key, default=None):
    """Text field of a phone command (or [default] when missing); BadInput for another type (lists, objects)."""
    v = a.get(key, default) if isinstance(a, dict) else default
    if v is not None and not isinstance(v, str):
        raise BadInput(f"invalid {key}")
    return v


def _int_list_arg(a, key):
    """List of integers field of a phone command; BadInput if missing or malformed."""
    v = a.get(key) if isinstance(a, dict) else None
    if not isinstance(v, list):
        raise BadInput(f"invalid {key}")
    return [_int_arg({"x": x}, "x") for x in v]


# The process scan is costly while the client is closed (PowerShell on Windows when the cheap ctypes check is unsure):
# when nobody is looking (phone not polling, window hidden) background loops trigger it at this interval. While
# someone looks, DISCOVER_RETRY_SECONDS.
DISCOVER_IDLE_RETRY_SECONDS = 10
DEMAND_WINDOW = 8  # s: "someone is looking" if the phone or a visible window asked within this time
_demand_at = 0.0


def note_demand():
    """The phone or the visible desktop window just asked: notice a starting client quickly."""
    global _demand_at
    _demand_at = time.time()


def someone_looking(now=None):
    """Did the phone or the visible window ask within DEMAND_WINDOW?"""
    return 0 <= (now or time.time()) - _demand_at < DEMAND_WINDOW


# While the client is closed and nobody is looking, background loops that only need to notice the client starting
# check this rarely (each check can mean a process scan). Auto accept / auto mode keep a shorter wait: a match can be
# found soon after the client starts.
OFFLINE_IDLE_WAIT = 60.0      # s: keep awake, notification-only auto loop
OFFLINE_AUTO_WAIT = 30.0      # s: auto accept or auto mode on


# Several loops (phone polling, auto mode, analysis, window) ask for the same data; selected GET paths are cached
# for this many seconds. Every command (non-GET request) clears the cache: the phone sees its own change at once.
# Short ones merge repeats of the same moment; long ones are rarely changing data.
LCU_CACHE_TTL = {
    "/lol-gameflow/v1/gameflow-phase": 0.3,
    "/lol-gameflow/v1/session": 0.3,
    "/lol-champ-select/v1/session": 0.3,
    "/lol-lobby/v2/lobby": 0.3,
    "/lol-summoner/v1/current-summoner": 30,
    "/lol-leaver-buster/v1/ranked-restriction": 10,
    "/lol-leaver-buster/v1/notifications": 10,
    "/lol-player-behavior/v1/ban": 10,
}
# "Nothing there" answers that are cached like an answer. For a player without a penalty the client answers 404 on
# these two ("Restrictions not enabled", "Not found"), which is the normal case: as only 2xx answers were cached,
# both were read again on every state build outside a game (two of the three requests of such a build).
LCU_CACHE_404 = frozenset({
    "/lol-leaver-buster/v1/ranked-restriction",
    "/lol-player-behavior/v1/ban",
})
# With the client's event stream up, these are kept longer: an event for the resource (or one of LCU_INVALIDATE's
# prefixes) drops the entry at once, so the TTL is only a safety net for a missed event. Without the stream only
# LCU_CACHE_TTL applies (paths missing there are not cached at all), as before.
LCU_EVENT_TTL = {
    "/lol-summoner/v1/current-summoner": 300,
    "/lol-perks/v1/pages": 30,
    "/lol-champions/v1/owned-champions-minimal": 60,
    "/lol-chat/v1/conversations": 30,
    "/lol-lobby/v2/received-invitations": 30,
    "/lol-lobby/v2/lobby/matchmaking/search-state": 30,
}
# Cached path -> event uri prefixes that make it stale (default: events under the path itself).
LCU_INVALIDATE = {
    "/lol-perks/v1/pages": ("/lol-perks/",),
    "/lol-champions/v1/owned-champions-minimal": ("/lol-champions/", "/lol-inventory/"),
}
# The signed-in player's own name, icon and ids: no command of ours changes them, but the client can take 5 s to
# answer in champ select, and every state build waited for it (each command dropped the cached answer). A command now
# leaves it alone, and once an answer is known LCU.get does not wait for a newer one: it returns the last answer and
# reads the new one in the background.
LCU_KEEP_LAST = ("/lol-summoner/v1/current-summoner",)
LCU_POOL_MAX = 4        # number of idle connections kept
LCU_POOL_IDLE = 20      # s: connections idle longer than this are not reused


class LCU:
    def __init__(self):
        self.port = None
        self._discover_retry_at = 0
        self._discover_lock = threading.Lock()
        self._found = None  # (port, password, time): fresh result, so concurrent threads do not rescan
        self.auth = None
        self.token = None  # remoting password of the found client (the event stream logs in with it)
        # The client uses a self-signed certificate, so verification is off.
        # Safe because we only connect to 127.0.0.1.
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self._pool = []  # [(port, connection, idle since)]
        self._pool_lock = threading.Lock()
        self._get_cache = {}  # (path, raw) -> (time, status, body)
        self._get_lock = threading.Lock()
        self._last = {}  # LCU_KEEP_LAST path -> last good answer (body) of this client
        self._refreshing = set()  # LCU_KEEP_LAST paths being read in the background
        # Bumped whenever the cache is cleared: a read that started before a command does not store its (older) answer.
        self._cache_gen = 0
        self._client_id = None  # (port, password) of the last client connected to
        # Called (without arguments) when a different client process is found (new port or password): a client
        # restart, a patch or another account. Static data kept from the old client is dropped there.
        self.on_new_client = None
        # Called (without arguments) when a background read of a LCU_KEEP_LAST path brought a different answer.
        self.on_refreshed = None
        # Returns True while the client's event stream is up (events then invalidate cached reads: LCU_EVENT_TTL).
        self.live = lambda: False

    def discover(self, force=False):
        """Finds port and password of the running client. macOS/Linux: the `ps` command line. Windows: a ctypes
        process list and the client's lockfile first (windows_fast_find), the PowerShell command line read only
        when that is unsure.

        A failed search is cached for a few seconds so the process list is not scanned on every request while the
        client is closed. One scan at a time: a thread arriving during a scan does not start a second process; it
        waits and shares the result. force: skip the cached failure (a fresh scan unless one just finished)."""
        with self._discover_lock:
            now = time.time()
            if self._found and 0 <= now - self._found[2] < 1:
                return self._found[0], self._found[1]
            if now < self._discover_retry_at and not force:
                return None
            fast = windows_fast_find() if WINDOWS_FAST_SCAN else None
            if fast is _CLIENT_NOT_RUNNING:
                found = None
            elif fast:
                found = fast
            else:
                found = parse_client_args(client_command_lines())
                if not found:
                    for path in lockfile_candidates():
                        info = read_lockfile(path)  # name:pid:port:password:protocol
                        if info:
                            found = info[1], info[2]
                            break
            now = time.time()  # the scan can take seconds
            if found and not self._found:
                telemetry.count("lcu.found")
                telemetry.trail("conn", "lcu found")
            self._found = (found[0], found[1], now) if found else None
            watched = someone_looking(now)
            self._discover_retry_at = 0 if found else now + (
                DISCOVER_RETRY_SECONDS if watched else DISCOVER_IDLE_RETRY_SECONDS)
            return found

    def _forget(self):
        """Connection info is invalid (client closed / restarted): drop port, connections and cache."""
        if self.port is not None:
            telemetry.count("lcu.lost")
            telemetry.trail("conn", "lcu lost")
            telemetry.set_system("league", None)
        self.port = None
        self.token = None
        self._found = None
        with self._pool_lock:
            pool, self._pool = self._pool, []
        for _, conn, _ in pool:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        with self._get_lock:
            self._get_cache.clear()
            self._last.clear()  # the next client may be signed in to another account
            self._cache_gen += 1

    def _take(self, port):
        """A fresh pooled connection to this port (or None)."""
        now = time.monotonic()
        stale = []
        try:
            with self._pool_lock:
                while self._pool:
                    p, conn, at = self._pool.pop()
                    if p == port and now - at < LCU_POOL_IDLE:
                        return conn
                    stale.append(conn)
            return None
        finally:
            for conn in stale:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _give(self, port, conn):
        with self._pool_lock:
            if port == self.port and len(self._pool) < LCU_POOL_MAX:
                self._pool.append((port, conn, time.monotonic()))
                return
        conn.close()

    def _exchange(self, port, method, path, data, timeout):
        """One request: (status, body). GET reuses an idle connection (no new TLS handshake per request).
        Commands (non-GET) always use a new connection: if one broke on a stale connection and was retried,
        the same command could run twice."""
        headers = {"Authorization": self.auth, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        reuse = method == "GET"
        conn = self._take(port) if reuse else None
        pooled = conn is not None
        while True:
            if conn is None:
                conn = http.client.HTTPSConnection("127.0.0.1", port, context=self.ctx, timeout=timeout)
                try:
                    conn.connect()
                except (OSError, http.client.HTTPException) as e:
                    # A timeout while connecting means "unreachable", not "slow answer" (as it always did).
                    conn.close()
                    raise _NotSent(f"connect failed: {type(e).__name__}") from e
            try:
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, path, body=data, headers=headers)
                r = conn.getresponse()
                content = r.read()
            except TimeoutError:
                conn.close()
                raise
            except http.client.InvalidURL:
                conn.close()  # a bad path from the caller, not a broken connection
                raise
            except (OSError, http.client.HTTPException):
                conn.close()
                if pooled:
                    # The client closed the idle connection: retry the GET once on a new connection.
                    conn, pooled = None, False
                    continue
                raise
            except BaseException:
                conn.close()  # any other error: never leave a half-used connection open (or in the pool)
                raise
            if reuse and not r.will_close:
                self._give(port, conn)
            else:
                conn.close()
            return r.status, content

    def request(self, method, path, body=None, raw=False, timeout=5):
        """Sends a request to the client. Returns (status_code, data)."""
        ttl = self._ttl(path) if method == "GET" else None
        if ttl:
            with self._get_lock:
                hit = self._get_cache.get((path, raw))
            if hit and 0 <= time.monotonic() - hit[0] < ttl:
                return hit[1], (hit[2] if raw else _json(hit[2]))
        for attempt in range(2):
            if not self.port:
                found = self.discover()
                if not found:
                    raise LCUOffline()
                self.port, token = found
                self.token = token
                self.auth = "Basic " + base64.b64encode(f"riot:{token}".encode()).decode()
                if self._client_id != (self.port, token):
                    self._client_id = (self.port, token)
                    if self.on_new_client is not None:
                        self.on_new_client()
            port = self.port
            data = json.dumps(body).encode() if body is not None else None
            gen = self._cache_gen
            t0 = time.monotonic()
            try:
                status, content = self._exchange(port, method, path, data, timeout)
            except http.client.InvalidURL as e:
                raise ValueError(f"invalid client path: {e}") from None  # the client is fine; do not forget it
            except TimeoutError:
                # The client is up but slow (e.g. waiting for data from Riot's servers).
                _note_lcu(method, path, t0, 504, timeout=True)
                return 504, None
            except (OSError, http.client.HTTPException) as e:
                self._forget()
                # A read is always safe to repeat. A command only if it was never sent (the connection failed): once
                # it may have reached the client, sending it again could run it twice (two lobby joins, two invites).
                if attempt == 0 and (method == "GET" or isinstance(e, _NotSent)):
                    continue
                raise LCUOffline()
            if status == 401 and attempt == 0:
                # The client may have restarted: find the password again.
                self._forget()
                continue
            _note_lcu(method, path, t0, status)
            if method != "GET":
                self.clear_cache(keep=LCU_KEEP_LAST)  # the command changed state: the next read must be fresh
            elif ttl and (200 <= status < 300 or (status == 404 and path in LCU_CACHE_404)):
                with self._get_lock:
                    if gen == self._cache_gen:
                        self._get_cache[(path, raw)] = (time.monotonic(), status, content)
                    if path in LCU_KEEP_LAST and port == self.port and _json(content):
                        self._last[path] = content
            return status, (content if raw else _json(content))
        raise LCUOffline()

    def clear_cache(self, keep=()):
        """Drops cached reads, except those of the paths in `keep` (and any read still in flight will not store its
        answer)."""
        with self._get_lock:
            self._get_cache = {k: v for k, v in self._get_cache.items() if k[0] in keep}
            self._last = {k: v for k, v in self._last.items() if k in keep}
            self._cache_gen += 1

    def _ttl(self, path):
        if self.live():
            ttl = LCU_EVENT_TTL.get(path)
            if ttl:
                return ttl
        return LCU_CACHE_TTL.get(path)

    def invalidate(self, uri):
        """The client reported a change of [uri]: drop cached reads it affects (and do not store reads in flight)."""
        with self._get_lock:
            stale = [k for k in self._get_cache if uri.startswith(LCU_INVALIDATE.get(k[0], (k[0],)))]
            for k in stale:
                del self._get_cache[k]
            if stale or any(uri.startswith(LCU_INVALIDATE.get(p, (p,))) for p in (*LCU_CACHE_TTL, *LCU_EVENT_TTL)):
                self._cache_gen += 1

    def get(self, path, timeout=5):
        if path in LCU_KEEP_LAST:
            with self._get_lock:
                last = self._last.get(path)
            if last is not None:
                self._refresh_if_old(path)
                return _json(last)
        status, data = self.request("GET", path, timeout=timeout)
        return data if 200 <= status < 300 else None


    def _refresh_if_old(self, path):
        """Reads a LCU_KEEP_LAST path again in the background if its cached answer is gone or too old (one read at a
        time)."""
        ttl = self._ttl(path) or 0
        with self._get_lock:
            hit = self._get_cache.get((path, False))
            if path in self._refreshing or (hit and 0 <= time.monotonic() - hit[0] < ttl):
                return
            self._refreshing.add(path)
            before = self._last.get(path)

        def read():
            try:
                self.request("GET", path)
            except LCUOffline:
                pass  # the client closed: its answers were dropped
            finally:
                with self._get_lock:
                    self._refreshing.discard(path)
                    after = self._last.get(path)
            if after != before and self.on_refreshed is not None:
                self.on_refreshed()

        threading.Thread(target=read, name="lcu-refresh", daemon=True).start()


def _note_lcu(method, path, t0, status, timeout=False):
    """Telemetry: LCU request time (performance summary) and 5xx / timeout (error report, repeats counted)."""
    ms = (time.monotonic() - t0) * 1000
    telemetry.note_request("lcu", method, path, ms, ok=status < 500)
    if status >= 500:
        telemetry.event("lcu", "Timeout" if timeout else f"HTTP {status}", telemetry.route_name(method, path),
                        context={"phase": str(difflog.current_phase() or "-")[:40]})


def lcu_password():
    """For telemetry scrubbing: the LCU password (must never get into reports)."""
    try:
        return base64.b64decode(lcu.auth.split(" ", 1)[1]).decode().split(":", 1)[1] if lcu.auth else None
    except Exception:  # noqa: BLE001
        return None


lcu = LCU()

# Static data is fetched once and kept.
ICON_CACHE_BYTES = 48 * 1024 * 1024  # image cache limit (the app may run for days)


class ByteLRU:
    """Byte-limited image cache: over the limit, the least recently used entry is dropped."""

    def __init__(self, limit):
        self.limit = limit
        self._items = {}  # dict keeps insertion order: the first is the oldest
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            data = self._items.pop(key, None)
            if data is not None:
                self._items[key] = data  # move to newest
            return data

    def put(self, key, data):
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            if len(data) > self.limit:
                return
            self._items[key] = data
            self._bytes += len(data)
            while self._bytes > self.limit:
                oldest = next(iter(self._items))
                self._bytes -= len(self._items.pop(oldest))

    def clear(self):
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def __len__(self):
        return len(self._items)

    def __contains__(self, key):
        return key in self._items


# Static client data (champions, queues, spells, runes, locale, chat id): {key: value}. Only non-empty values are
# kept; it is dropped when another client process is found (restart, patch, other account). Images live in "icons".
_cache = {"champions": None, "queues": None, "icons": ByteLRU(ICON_CACHE_BYTES)}
_cache_lock = threading.Lock()  # guards the dicts below; never held during a client request
_static_locks = {}   # key -> Lock: one fetch per key at a time, other keys are not blocked
_static_misses = {}  # key -> (monotonic time, empty value): an empty read is retried after STATIC_MISS_TTL
_static_gen = [0]    # bumped on forget_static_data: a fetch that started before it does not store its result
STATIC_MISS_TTL = 5.0  # s: the client answers empty while it starts; ask again soon, not on every request


def static_data(key, fetch):
    """Cached `fetch()` result for [key]. The fetch runs outside the shared lock (a slow client read for one key
    does not stall the others) and once at a time per key. Empty results are not kept (only for STATIC_MISS_TTL)."""
    value = _cache.get(key)
    if value:
        return value
    with _cache_lock:
        lock = _static_locks.setdefault(key, threading.Lock())
    with lock:
        value = _cache.get(key)
        if value:
            return value
        miss = _static_misses.get(key)
        if miss and key not in _cache and 0 <= time.monotonic() - miss[0] < STATIC_MISS_TTL:
            return miss[1]
        gen = _static_gen[0]
        value = fetch()
        with _cache_lock:
            if gen == _static_gen[0]:
                if value:
                    _cache[key] = value
                    _static_misses.pop(key, None)
                else:
                    _static_misses[key] = (time.monotonic(), value)
        return value


def forget_static_data():
    """Another client process was found: champions, queues, spells, runes, locale and the chat id may differ."""
    with _cache_lock:
        _static_gen[0] += 1
        for key in [k for k in _cache if k != "icons"]:
            _cache.pop(key, None)
        _cache.update(champions=None, queues=None)
        _static_misses.clear()
    _qp_owned.update(at=0.0, ids=[])


lcu.on_new_client = forget_static_data


def champions():
    def fetch():
        data = lcu.get("/lol-game-data/assets/v1/champion-summary.json") or []
        # Suggestions the client uses in its own role filter (TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY)
        pos = lcu.get("/lol-perks/v1/recommended-champion-positions") or {}
        items = [{"id": c["id"], "name": c["name"],
                  "positions": (pos.get(str(c["id"])) or {}).get("recommendedPositions") or []}
                 for c in data if 0 < c.get("id", -1) < 10000]
        return sorted(items, key=lambda c: c["name"])
    return static_data("champions", fetch) or []


def game_version():
    """The connected League client's version, e.g. "15.24.712.1234". The phone refreshes its stored game images when
    it changes (a patch may redraw icons). A patch restarts the client, which clears this cache."""
    return static_data("game_version", lambda: str((lcu.get("/system/v1/builds") or {}).get("version") or ""))


# Mode groups: language independent code -> fallback name (web/app translate the code themselves)
GROUP_NAMES = {"ranked": "Ranked", "normal": "Normal", "aram": "ARAM", "arena": "Arena and events",
               "tft": "Teamfight Tactics", "bots": "Versus AI", "custom": "Custom and practice"}
GROUP_ORDER = ["ranked", "normal", "aram", "arena", "tft", "bots"]


def is_tft_mode(mode):
    """Is this a Teamfight Tactics mode (TFT, TFT_TURBO, TFT_DOUBLEUP...)?"""
    return str(mode or "").upper().startswith("TFT")

# Mode names made by this server (custom games): code -> fallback name
CUSTOM_NAMES = {
    "custom_sr": "Summoner's Rift, custom",
    "custom_draft": "Summoner's Rift, custom (draft)",
    "custom_all_random": "Summoner's Rift, custom (all random)",
    "custom_tournament": "Summoner's Rift, custom (tournament draft)",
    "custom_aram": "ARAM, custom",
    "custom_aram_draft": "ARAM, custom (draft)",
    "custom_aram_all_random": "ARAM, custom (all random)",
    "custom_aram_tournament": "ARAM, custom (tournament draft)",
    "custom_aram_mayhem": "ARAM: Mayhem, custom",
    "practice": "Practice Tool",
    "custom": "Custom game",
}
# Queue ids in the client's "Custom" category
CUSTOM_QUEUE_CODES = {
    3100: "custom_sr", 3110: "custom_draft", 3120: "custom_all_random", 3130: "custom_tournament",
    3140: "practice", 3200: "custom_aram", 3210: "custom_aram_draft", 3220: "custom_aram_all_random",
    3230: "custom_aram_tournament", 3270: "custom_aram_mayhem",
}

# Modes without matchmaking: custom game and practice. The client still wants
# a queue id (queueId) from the "Custom" category for them.
CUSTOM_PRESETS = {
    "sr": {"nameCode": "custom_sr", "queueId": 3100, "gameMode": "CLASSIC", "mapId": 11, "teamSize": 5},
    "aram": {"nameCode": "custom_aram", "queueId": 3200, "gameMode": "ARAM", "mapId": 12, "teamSize": 5},
    "practice": {"nameCode": "practice", "queueId": 3140, "gameMode": "PRACTICETOOL", "mapId": 11, "teamSize": 1},
}
for _p in CUSTOM_PRESETS.values():
    _p.update(name=CUSTOM_NAMES[_p["nameCode"]], group=GROUP_NAMES["custom"], groupCode="custom")

# Pick type in custom games. The client takes the type from the queue: each type has its own custom queue
# (/lol-game-queues: "SR Blind Pick Custom" 3100, "SR Draft Pick Custom" 3110, "SR All Random" 3120,
# "SR Tournament Draft" 3130). Changing only the mutator id does not work, the lobby was always
# Blind Pick. The mutator id is sent equal to the queue's gameTypeConfig id.
# The client does not change the type after the lobby exists; to change it the lobby is reopened with
# the same mode and bots (change_pick_type).
PICK_TYPES = {"blind": 19, "draft": 18, "allRandom": 21, "tournament": 6}
# Custom modes with a selectable pick type -> the type's queue (ARAM and Practice Tool have one type)
PICK_QUEUES = {"sr": {"blind": 3100, "draft": 3110, "allRandom": 3120, "tournament": 3130}}
for _k, _p in CUSTOM_PRESETS.items():
    _p["key"] = _k
    _p["pickTypes"] = list(PICK_QUEUES.get(_k, {}))

PICK_TYPE_BY_QUEUE = {qid: pick for picks in PICK_QUEUES.values() for pick, qid in picks.items()}
# Session gameTypeConfig id -> type (including older clients' ids 1/2/4)
PICK_TYPE_BY_ID = {**{v: k for k, v in PICK_TYPES.items()}, 1: "blind", 2: "draft", 4: "allRandom"}


def pick_type_of(gc, config_id=None):
    """Lobby pick type -> our code. Depending on the client version gameConfig.pickType
    (e.g. "DraftModeSinglePickStrategy") or customMutatorName (e.g. "GAME_CFG_DRAFT_STD") is set;
    if both are empty, the gameTypeConfig id of the game session ([config_id], equal to the mutator id)."""
    by_queue = PICK_TYPE_BY_QUEUE.get(gc.get("queueId"))
    if by_queue:
        return by_queue
    v = str(gc.get("pickType") or gc.get("customMutatorName") or "").lower()
    if not v:
        return PICK_TYPE_BY_ID.get(config_id)
    if "tournament" in v:
        return "tournament"
    if "draft" in v:
        return "draft"
    if "random" in v:
        return "allRandom"
    return "blind"


def custom_pick_type(gc):
    """Pick type of a custom lobby; from the game session if the lobby lacks it."""
    found = pick_type_of(gc)
    if found:
        return found
    q = ((lcu.get("/lol-gameflow/v1/session") or {}).get("gameData") or {}).get("queue") or {}
    return pick_type_of(gc, (q.get("gameTypeConfig") or {}).get("id"))


def custom_preset_of(gc):
    """Preset of a custom lobby ("sr", "aram", "practice") or None."""
    if not gc.get("isCustom"):
        return None
    mode, map_id = (gc.get("gameMode") or "").upper(), gc.get("mapId")
    return next((k for k, p in CUSTOM_PRESETS.items() if p["gameMode"] == mode and p["mapId"] == map_id), None)


def queue_group(q):
    """Group code of a mode: ranked | normal | aram | arena | tft | bots"""
    mode = (q.get("gameMode") or "").upper()
    qtype = (q.get("type") or "").upper()
    if is_tft_mode(mode):
        return "tft"  # ranked TFT goes in its own group too
    if "BOT" in qtype or q.get("category") == "VersusAi":
        return "bots"
    if q.get("isRanked"):
        return "ranked"
    if mode in ("ARAM", "KIWI"):
        return "aram"
    if mode in ("CLASSIC", "SWIFTPLAY"):
        return "normal"
    return "arena"


def queues():
    def fetch():
        data = lcu.get("/lol-game-queues/v1/queues") or []
        items = []
        for q in data:
            if q.get("queueAvailability") != "Available":
                continue
            if q.get("category") not in ("PvP", "VersusAi"):
                continue  # "Custom" queues are built separately from presets
            mode = (q.get("gameMode") or "").upper()
            qtype = (q.get("type") or "").upper()
            name = q.get("description") or q.get("name") or q.get("shortName")
            # Skip tutorial and Clash (needs registration) modes and unnamed ones (incl. TFT tutorial)
            if (not name or mode.startswith("TUTORIAL") or "TUTORIAL" in qtype or "CLASH" in qtype
                    or "Clash" in name):
                continue
            group = queue_group(q)
            # mapId/gameMode: the "arena" group also collects event modes (e.g. 18v18 "Arena 3x6" on
            # Summoner's Rift); the app picks map and subtitle from these. Old apps ignore them.
            items.append({"id": q["id"], "name": name, "group": GROUP_NAMES[group], "groupCode": group,
                          "mapId": q.get("mapId") if isinstance(q.get("mapId"), int) else None,
                          "gameMode": mode or None})

        def order(q):
            return (
                GROUP_ORDER.index(q["groupCode"]),
                QUEUE_ORDER.index(q["id"]) if q["id"] in QUEUE_ORDER else 99,
                q["name"],
            )

        return sorted(items, key=order)
    return static_data("queues", fetch) or []


# Language of the requesting phone (X-Kumanda-Lang header or ?lang=); mode names are given in it.
_request_lang = contextvars.ContextVar("request_lang", default=None)
QUEUE_NAMES = queue_names.QueueNames()


def localized_queue_names(wait=0.0):
    """Official mode names in the phone's language {id: name}; None if the phone uses the client's language
    or the names are not loaded yet (then the client's names are used)."""
    loc = queue_names.riot_locale(_request_lang.get())
    if not loc:
        return None
    try:
        client = queue_names.riot_locale(client_locale())
    except LCUOffline:
        client = None
    if loc == client:
        return None
    return QUEUE_NAMES.get(loc, wait=wait)


def mode_list():
    """All modes for the phone: matchmade queues + custom/practice."""
    customs = [{"custom": k, "name": v["name"], "nameCode": v["nameCode"], "group": v["group"],
                "groupCode": v["groupCode"], "pickTypes": v["pickTypes"]} for k, v in CUSTOM_PRESETS.items()]
    matchmade = queues()
    if not matchmade:
        # The client has not loaded its queues yet (just started, still signing in). Custom modes alone would look
        # like a complete list and the phone keeps it for the session; an empty list makes it ask again.
        return []
    names = localized_queue_names(wait=4) or {}
    return [dict(q, name=names.get(q["id"], q["name"])) for q in matchmade] + customs


def all_queue_names():
    """Names of all queues (custom included) in the client language: {id: name}"""
    def fetch():
        names = {}
        for q in lcu.get("/lol-game-queues/v1/queues") or []:
            n = q.get("description") or q.get("name") or q.get("shortName")
            if n and isinstance(q.get("id"), int):
                names[q["id"]] = n
        return names
    return static_data("queue_names", fetch)


def queue_label(queue_id):
    """Queue label: (name, code, params). Code is set only for names made by this server;
    None for names from the client (already in the client language)."""
    local = localized_queue_names() or {}
    for q in queues():
        if q["id"] == queue_id:
            return local.get(queue_id, q["name"]), None, None
    code = CUSTOM_QUEUE_CODES.get(queue_id)
    if code:
        return CUSTOM_NAMES[code], code, None
    name = all_queue_names().get(queue_id)
    if name:
        return local.get(queue_id, name), None, None
    return f"Mode {queue_id}", "queue_unknown", {"id": queue_id}


def queue_name(queue_id):
    return queue_label(queue_id)[0]


def custom_label(gc):
    """Name and code of a custom lobby: from the queue id, else the game mode."""
    code = CUSTOM_QUEUE_CODES.get(gc.get("queueId"))
    if not code:
        mode = (gc.get("gameMode") or "").upper()
        code = next((p["nameCode"] for p in CUSTOM_PRESETS.values() if p["gameMode"] == mode), "custom")
    return CUSTOM_NAMES[code], code


_names = {}
NAMES_MAX = 1000  # lookup caches keep at most this many entries (the oldest written go first)


def _remember(cache, key, value, cap=NAMES_MAX):
    """cache[key] = value, dropping the oldest entries above `cap` (a long session sees many players)."""
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > cap:
        try:
            del cache[next(iter(cache))]
        except (StopIteration, KeyError, RuntimeError):  # emptied or changed by another thread meanwhile
            break


def member_name(m):
    """Finds a lobby member's name. The lobby has no names, so we ask by puuid."""
    name = m.get("gameName") or m.get("summonerName")
    if name:
        return name
    puuid = m.get("puuid")
    if not puuid:
        return "?"
    if puuid not in _names:
        s = lcu.get(f"/lol-summoner/v2/summoners/puuid/{puuid}") or {}
        found = s.get("gameName") or s.get("displayName")
        if not found:
            return "?"  # Do not cache; try again later.
        _remember(_names, puuid, found)
        return found
    return _names.get(puuid) or "?"


# ---------------------------------------------------------------------------
# Summoner info cache (name, tag, profile icon)
# ---------------------------------------------------------------------------
SUMMONER_TTL = 15 * 60  # the profile icon can change; refresh now and then
_summoners = {}  # ("puuid", p) | ("id", sid) -> (time, {name, tag, icon, puuid, summonerId})
_summoner_misses = {}  # missing key -> time (so we do not ask again on every request)
SUMMONER_MISS_TTL = 60
SUMMONERS_MAX = 2000  # entries (one player is usually two: by puuid and by id)


def _summoner_info(s):
    return {"name": s.get("gameName") or s.get("displayName") or "", "tag": s.get("tagLine") or "",
            "icon": s.get("profileIconId") or 0, "puuid": s.get("puuid") or "",
            "summonerId": s.get("summonerId") or 0}


def _remember_summoner(s):
    info = _summoner_info(s)
    now = time.time()
    if info["puuid"]:
        _remember(_summoners, ("puuid", info["puuid"]), (now, info), SUMMONERS_MAX)
    if info["summonerId"]:
        _remember(_summoners, ("id", info["summonerId"]), (now, info), SUMMONERS_MAX)
    return info


def _missed(key):
    _remember(_summoner_misses, key, time.time(), SUMMONERS_MAX)


def _cached_summoner(key):
    hit = _summoners.get(key)
    if hit and time.time() - hit[0] < SUMMONER_TTL:
        return hit[1]
    return None


def _recently_missed(key):
    return time.time() - _summoner_misses.get(key, 0) < SUMMONER_MISS_TTL


def summoner_by_puuid(puuid, timeout=5):
    """Summoner info by puuid (cached). None if not found (not cached)."""
    if not puuid:
        return None
    key = ("puuid", puuid)
    info = _cached_summoner(key)
    if info is None and not _recently_missed(key):
        s = lcu.get(f"/lol-summoner/v2/summoners/puuid/{puuid}", timeout=timeout)
        if isinstance(s, dict) and s.get("puuid"):
            info = _remember_summoner(s)
        else:
            _missed(key)
    return info


def summoner_by_id(sid, timeout=5):
    """Summoner info by summonerId (cached)."""
    if not sid:
        return None
    key = ("id", sid)
    info = _cached_summoner(key)
    if info is None and not _recently_missed(key):
        s = lcu.get(f"/lol-summoner/v1/summoners/{sid}", timeout=timeout)
        if isinstance(s, dict) and (s.get("puuid") or s.get("summonerId")):
            info = _remember_summoner(s)
        else:
            _missed(key)
    return info


def summoners_by_ids(ids, timeout=5):
    """Bulk lookup for many summonerIds (one request per 50): {id: info}."""
    out, missing = {}, []
    for sid in dict.fromkeys(i for i in ids if i):
        info = _cached_summoner(("id", sid))
        if info is None:
            if not _recently_missed(("id", sid)):
                missing.append(sid)
        else:
            out[sid] = info
    for i in range(0, len(missing), 50):
        chunk = missing[i:i + 50]
        rows = lcu.get(f"/lol-summoner/v2/summoners?ids={quote(json.dumps(chunk), safe='')}", timeout=timeout)
        for s in rows if isinstance(rows, list) else []:
            if isinstance(s, dict) and s.get("summonerId"):
                out[s["summonerId"]] = _remember_summoner(s)
        for sid in chunk:
            if sid not in out:
                _missed(("id", sid))
    return out


def summoner_icon(puuid=None, sid=None, known=None):
    """Profile icon id (0 = unknown). `known`: puuid -> icon (e.g. the friend list)."""
    if known and puuid and known.get(puuid):
        return known[puuid]
    try:
        info = summoner_by_puuid(puuid) if puuid else None
        if info is None and sid:
            info = summoner_by_id(sid)
    except LCUOffline:
        raise
    except Exception:
        info = None
    return (info or {}).get("icon") or 0


def pid_puuid(pid):
    """Chat id (puuid@region.pvp.net) -> puuid."""
    return (pid or "").split("@", 1)[0]


# ---------------------------------------------------------------------------
# Summoner spells and runes
# ---------------------------------------------------------------------------
def current_map():
    """Mode and map of the current game (e.g. CLASSIC, 11)."""
    m = (lcu.get("/lol-gameflow/v1/session") or {}).get("map") or {}
    return m.get("gameMode") or "CLASSIC", m.get("id") or 11


def all_spells():
    return static_data("spells", lambda: lcu.get("/lol-game-data/assets/v1/summoner-spells.json") or [])


def spells_for_mode(mode):
    return [
        {"id": s["id"], "name": s["name"], "icon": s.get("iconPath", "")}
        for s in all_spells()
        if mode in (s.get("gameModes") or []) and s.get("name")
    ]


def perk_info():
    """Rune and rune tree names/icons: {id: {name, icon}}"""
    def fetch():
        info = {}
        for p in lcu.get("/lol-game-data/assets/v1/perks.json") or []:
            info[p["id"]] = {"name": p.get("name", ""), "icon": p.get("iconPath", "")}
        styles = (lcu.get("/lol-game-data/assets/v1/perkstyles.json") or {}).get("styles", [])
        for s in styles:
            info[s["id"]] = {"name": s.get("name", ""), "icon": s.get("iconPath", "")}
        return info
    return static_data("perks", fetch)


def my_champ_info():
    """Our own champion, role and spells in champ select."""
    s = champ_select_session() or {}
    me = s.get("localPlayerCellId")
    for p in s["myTeam"] if s else []:
        if p.get("cellId") == me:
            return {
                "championId": p.get("championId") or p.get("championPickIntent") or 0,
                "position": (p.get("assignedPosition") or "").upper(),
                "spell1": p.get("spell1Id") or 0,
                "spell2": p.get("spell2Id") or 0,
            }
    return None


def recommended_pages(champion_id, position, map_id):
    if not champion_id:
        return []
    pos = position.upper() if position else "NONE"
    recs = lcu.get(f"/lol-perks/v1/recommended-pages/champion/{champion_id}/position/{pos}/map/{map_id}")
    if not recs and pos != "NONE":
        recs = lcu.get(f"/lol-perks/v1/recommended-pages/champion/{champion_id}/position/NONE/map/{map_id}")
    return recs or []


def runes_state(champion_id=None, position=None):
    """Rune pages and recommendations. Without a champion, recommendations for our champ select champion
    (lobby and auto mode pass champion + role themselves; the map is Summoner's Rift)."""
    info = perk_info()
    icon = lambda pid: (info.get(pid) or {}).get("icon", "")
    name = lambda pid: (info.get(pid) or {}).get("name", "")

    pages = []
    for p in lcu.get("/lol-perks/v1/pages") or []:
        if not p.get("isValid", True):
            continue
        perks = p.get("selectedPerkIds") or []
        pages.append({
            "id": p["id"],
            "name": p.get("name", ""),
            "current": bool(p.get("current")),
            "isEditable": bool(p.get("isEditable")),
            "keystone": icon(perks[0]) if perks else "",
            "primary": icon(p.get("primaryStyleId")),
            "secondary": icon(p.get("subStyleId")),
            # Raw data for the editor
            "primaryStyleId": p.get("primaryStyleId"),
            "subStyleId": p.get("subStyleId"),
            "perkIds": perks,
        })
    inv = lcu.get("/lol-perks/v1/inventory") or {}

    if champion_id:
        me, map_id = {"championId": champion_id, "position": position}, 11
    else:
        me = my_champ_info() or {}
        _, map_id = current_map()
    recs = []
    for i, r in enumerate(recommended_pages(me.get("championId"), me.get("position"), map_id)):
        perks = [p.get("id") for p in r.get("perks", [])]
        if not perks:
            continue
        recs.append({
            "index": i,
            "keystone": {"name": name(perks[0]), "icon": icon(perks[0])},
            "descriptor": (r.get("keystone") or {}).get("recommendationDescriptor", ""),
            "primary": {"name": name(r.get("primaryPerkStyleId")), "icon": icon(r.get("primaryPerkStyleId"))},
            "secondary": {"name": name(r.get("secondaryPerkStyleId")), "icon": icon(r.get("secondaryPerkStyleId"))},
            "perks": [{"name": name(p), "icon": icon(p)} for p in perks],
            "spells": r.get("summonerSpellIds") or [],
            "primaryStyleId": r.get("primaryPerkStyleId"),
            "subStyleId": r.get("secondaryPerkStyleId"),
            "perkIds": perks,
        })
    return {"pages": pages, "canAdd": bool(inv.get("canAddCustomPage")), "recommended": recs}


def _plain(text):
    """Strips HTML tags from descriptions."""
    text = re.sub(r"<br\s*/?>", " ", text or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def rune_tree():
    """All trees for the rune editor: keystone, rows and stat shards."""
    return static_data("tree", _fetch_rune_tree)


def _fetch_rune_tree():
    perks = {p["id"]: p for p in lcu.get("/lol-perks/v1/perks") or []}
    styles = []
    for s in lcu.get("/lol-perks/v1/styles") or []:
        slots = []
        for sl in s.get("slots", []):
            slots.append({
                "type": sl.get("type"),
                "perks": [
                    {"id": pid, "name": perks.get(pid, {}).get("name", ""),
                     "icon": perks.get(pid, {}).get("iconPath", ""),
                     "desc": _plain(perks.get(pid, {}).get("shortDesc", ""))}
                    for pid in sl.get("perks", [])
                ],
            })
        styles.append({
            "id": s["id"], "name": s.get("name", ""), "icon": s.get("iconPath", ""),
            "allowedSubStyles": s.get("allowedSubStyles", []), "slots": slots,
        })
    return styles


def validate_page(primary, sub, ids):
    """Checks whether the rune selection follows the rules."""
    tree = {s["id"]: s for s in rune_tree()}
    p, s = tree.get(primary), tree.get(sub)
    if not p or not s or primary == sub or sub not in p["allowedSubStyles"] or len(ids) != 9:
        return False
    rows = lambda style, kind: [[x["id"] for x in sl["perks"]] for sl in style["slots"] if sl["type"] == kind]
    p_key = rows(p, "kKeyStone")
    p_rows = rows(p, "kMixedRegularSplashable")
    s_rows = rows(s, "kMixedRegularSplashable")
    shards = rows(p, "kStatMod")
    if not p_key or ids[0] not in p_key[0]:
        return False
    if any(ids[1 + i] not in row for i, row in enumerate(p_rows[:3])):
        return False
    sec_rows = [next((i for i, row in enumerate(s_rows) if pid in row), None) for pid in ids[4:6]]
    if None in sec_rows or sec_rows[0] == sec_rows[1]:
        return False
    return all(ids[6 + i] in row for i, row in enumerate(shards[:3]))


def save_page(a):
    """Saves the rune page built in the editor and makes it current."""
    primary, sub = _int_arg(a, "primaryStyleId"), _int_arg(a, "subStyleId")
    ids = _int_list_arg(a, "selectedPerkIds")
    if not validate_page(primary, sub, ids):
        return 400, err("RUNES_INVALID", "Rune selection is incomplete or invalid")
    # The name is the user's to choose in the editor. No name, or what phone apps up to 1.7.2 fill in by themselves
    # ("Kumanda: Annie"), means "none given": an existing page then keeps the name it has.
    name = str(a.get("name") or "").strip()[:40]
    if name.startswith(OLD_APP_DEFAULT):
        name = ""
    body = {"primaryStyleId": primary, "subStyleId": sub, "selectedPerkIds": ids, "current": True}

    target = a.get("pageId")
    if target == "new":
        if not (lcu.get("/lol-perks/v1/inventory") or {}).get("canAddCustomPage"):
            return 400, err("CANNOT_ADD_PAGE", "Cannot add a new page, save to an existing one")
        status, data = lcu.request("POST", "/lol-perks/v1/pages", {"name": name or new_page_name(ids), **body})
        page_id = data.get("id") if isinstance(data, dict) else None
    else:
        page_id = _int_arg(a, "pageId")
        page = next((p for p in lcu.get("/lol-perks/v1/pages") or [] if p["id"] == page_id), None)
        if not page or not page.get("isEditable"):
            return 400, err("PAGE_NOT_EDITABLE", "This page cannot be edited")
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{page_id}",
                                   {"name": name or page.get("name") or new_page_name(ids), **body, "id": page_id})
    if not 200 <= status < 300:
        return status, data
    if page_id is not None:
        status, data = lcu.request("PUT", "/lol-perks/v1/currentpage", page_id)
        if not 200 <= status < 300:
            return status, data  # saved, but the client did not make it the current page
    return 200, {"message": None}


# Rune page names (owner's decision, 2026-12-24): the app never changes the name of a page by itself. A page that is
# written to keeps the name it has, whatever that is; only a name the user typed in the rune editor changes it. A new
# page must have a name: it gets the kind of name the League client gives its own recommended pages ("Annie -
# Electrocute", or the keystone alone), never the app's name.
#
# Pages the app created before this rule are still found by the prefixes it used then, so the fallback path below
# reuses them instead of taking another page slot. A page it creates or is told to overwrite now is found again by
# id for as long as the app runs (_own_page).
EARLIER_OWN_PREFIXES = ("League Remote", "Kumanda")
# What phone apps up to 1.7.2 put into `name` by themselves ("Kumanda", "Kumanda: Annie"): not the user's choice.
OLD_APP_DEFAULT = "Kumanda"
_own_page = {"id": None}


def new_page_name(perks, champ=""):
    """Name for a page that does not exist yet, in the client's own style."""
    keystone = (perk_info().get(perks[0]) or {}).get("name", "") if perks else ""
    return " - ".join(x for x in (champ, keystone) if x) or "Runes"


def _apply_temporary(r, idx, champion_id, champ, perks):
    """Writes the recommendation to the client's temporary (recommended) page. (status, data, page_id)."""
    # The client's own naming: "Lissandra - Electrocute".
    keystone = (perk_info().get(perks[0]) or {}).get("name", "") if perks else ""
    body = {
        "name": " - ".join(x for x in (champ, keystone) if x) or "Recommended",
        "primaryStyleId": r["primaryPerkStyleId"],
        "subStyleId": r["secondaryPerkStyleId"],
        "selectedPerkIds": perks,
        "isTemporary": True,
        "isRecommendationOverride": False,
        "recommendationChampionId": champion_id,
        "recommendationIndex": idx,
        "runeRecommendationId": r.get("runeRecommendationId") or "",
        "current": True,
    }
    pages = lcu.get("/lol-perks/v1/pages") or []
    temp = next((p for p in pages if p.get("isTemporary") and p.get("isEditable", True)), None)
    if temp:
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{temp['id']}", {**temp, **body, "id": temp["id"]})
        return status, data, temp["id"]
    status, data = lcu.request("POST", "/lol-perks/v1/pages", body)
    return status, data, data.get("id") if isinstance(data, dict) else None


def _apply_to_custom_page(a, champ, r, perks):
    """Old path: the page we created earlier, a new page, or a page the user explicitly chose.
    We never overwrite another page without asking. (status, data, page_id); if status is None, data is the reply."""
    body = {
        "primaryStyleId": r["primaryPerkStyleId"],
        "subStyleId": r["secondaryPerkStyleId"],
        "selectedPerkIds": perks,
        "current": True,
    }
    pages = [p for p in lcu.get("/lol-perks/v1/pages") or [] if p.get("isEditable") and not p.get("isTemporary")]
    target = (next((p for p in pages if p["id"] == _own_page["id"]), None)
              or next((p for p in pages if p.get("name", "").startswith(EARLIER_OWN_PREFIXES)), None))
    if not target and a.get("overwritePageId") is not None:
        target = next((p for p in pages if p["id"] == _int_arg(a, "overwritePageId")), None)
        if not target:
            return None, (400, err("PAGE_NOT_EDITABLE", "This page cannot be edited")), None
    if target:
        name = target.get("name") or new_page_name(perks, champ)  # the page keeps its name
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{target['id']}",
                                   {"name": name, **body, "id": target["id"]})
        page_id = target["id"]
    elif (lcu.get("/lol-perks/v1/inventory") or {}).get("canAddCustomPage"):
        status, data = lcu.request("POST", "/lol-perks/v1/pages", {"name": new_page_name(perks, champ), **body})
        page_id = data.get("id") if isinstance(data, dict) else None
    else:
        return None, (409, err("NEED_OVERWRITE", "need_overwrite")), None
    if 200 <= status < 300 and page_id is not None:
        _own_page["id"] = page_id
    return status, data, page_id


def apply_recommended(a):
    me = my_champ_info()
    if not me or not me["championId"]:
        return 400, err("PICK_CHAMPION_FIRST", "Pick a champion first")
    mode, map_id = current_map()
    recs = recommended_pages(me["championId"], me["position"], map_id)
    idx = _int_arg(a, "index", 0)
    if not 0 <= idx < len(recs):
        return 400, err("RECOMMENDATION_NOT_FOUND", "Recommendation not found")
    r = recs[idx]

    champ = next((c["name"] for c in champions() if c["id"] == me["championId"]), "")
    perks = [p["id"] for p in r["perks"]]

    # Like the client: the recommendation goes to a temporary page, the user's pages stay untouched and no free
    # page slot is needed. An existing temporary page is reused. If the client rejects the temporary page we
    # fall back to the old path (our page / new page / page chosen by the user).
    status, data, page_id = _apply_temporary(r, idx, me["championId"], champ, perks)
    if not 200 <= status < 300:
        status, data, page_id = _apply_to_custom_page(a, champ, r, perks)
        if status is None:
            return data
    if not 200 <= status < 300:
        return status, data
    if page_id is not None:
        status, data = lcu.request("PUT", "/lol-perks/v1/currentpage", page_id)
        if not 200 <= status < 300:
            return status, data

    # Also apply the recommended spells (if valid in this mode) and verify the result.
    body = Err(message=None)
    if a.get("withSpells"):
        note = apply_spells(r.get("summonerSpellIds") or [], mode)
        if note:
            body.update(spells=note["text"], spellsCode=note["code"], spellsParams=note["params"])
    return 200, body


def _spell_note(code, text, **params):
    return {"code": code, "text": text, "params": params}


SPELLS_SETTLE = 0.4  # s: longest wait for the client to show new spells
CHAMP_SELECT_SESSION = "/lol-champ-select/v1/session"


def apply_spells(ids, mode):
    """Sets the spells and verifies by reading them back from the client.
    Result: None (ok) or {code, text (fallback), params}."""
    if len(ids) != 2:
        return _spell_note("SPELLS_NO_DATA", "The recommendation has no spells")
    allowed = {s["id"] for s in spells_for_mode(mode)}
    s1, s2 = int(ids[0]), int(ids[1])
    if s1 not in allowed or s2 not in allowed:
        return _spell_note("SPELLS_NOT_IN_MODE", f"Recommended spells are not allowed in this mode ({s1}, {s2})",
                           spell1=s1, spell2=s2)
    last = None
    for attempt in range(2):
        # Read back as soon as the client reports the session changed (at most SPELLS_SETTLE s; without the event
        # stream after SPELLS_SETTLE, as before).
        with EventWaiter((CHAMP_SELECT_SESSION,)) as w:
            status, data = lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection",
                                       {"spell1Id": s1, "spell2Id": s2})
            deadline = time.monotonic() + SPELLS_SETTLE
            while True:
                w.wait(deadline - time.monotonic())
                me = my_champ_info() or {}
                if {me.get("spell1"), me.get("spell2")} == {s1, s2}:
                    return None
                if time.monotonic() >= deadline:
                    break
        last = f"{status} {(data or {}).get('message') if isinstance(data, dict) else ''}".strip()
        print(f"  could not set spells (attempt {attempt + 1}): client {last}, current spells "
              f"{me.get('spell1')}/{me.get('spell2')}")
    return _spell_note("SPELLS_REJECTED", f"The client rejected it ({last})", detail=last)


# ---------------------------------------------------------------------------
# Pre-game analysis: looks at the 10 players in the background when the game starts.
# ---------------------------------------------------------------------------
from concurrent.futures import Future, ThreadPoolExecutor, as_completed

TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]
DIVISIONS = {"IV": 0, "III": 1, "II": 2, "I": 3}
_analysis = {"key": None, "status": "idle", "data": None, "done": 0, "total": 0, "teams": None, "slots": None}
_analysis_lock = threading.Lock()

# Per-request limit: the client sometimes hangs waiting for Riot's servers; one slow request must not
# block the whole analysis, that player's missing data just stays empty.
ANALYSIS_TIMEOUT = 8
# Match history is the slow part: the client works through these requests one after another, about 7 s for 20 matches
# (measured 2026-12-22; 5 matches about 3 s). Five at once meant that one answered and the rest ran into the timeout,
# and the client kept working on the abandoned ones, so the next requests timed out too. So: one at a time, with a
# timeout that starts when it is this request's turn.
HISTORY_TIMEOUT = 15
_history_lock = threading.Lock()
# A player's raw data (rank, recent matches, mastery) is kept this long: you, your premade friend and
# teammates prefetched in champ select do not wait at game start.
PLAYER_TTL = 10 * 60
_player_raw = {}       # puuid -> (time, raw data)
_player_inflight = {}  # puuid -> Future (do not fetch the same player twice)
_raw_lock = threading.Lock()
# 10 at once strains the client; pre-analysis and match analysis share this pool.
_analysis_pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix="analysis")


def rank_info(puuid):
    rs = lcu.get(f"/lol-ranked/v1/ranked-stats/{puuid}", timeout=ANALYSIS_TIMEOUT) or {}
    queues = {q.get("queueType"): q for q in rs.get("queues", [])}
    for qt, label, code in (("RANKED_SOLO_5x5", "Solo/Duo", "solo"), ("RANKED_FLEX_SR", "Flex", "flex")):
        q = queues.get(qt) or {}
        tier = q.get("tier") or ""
        if tier and tier not in ("NONE", "UNRANKED"):
            return {"queue": label, "queueCode": code, "tier": tier, "division": q.get("division") if q.get("division") != "NA" else "",
                    "lp": q.get("leaguePoints", 0)}
    return None


def rank_score(r):
    """Numeric value for the average rank (Iron IV = 0)."""
    if not r or r["tier"] not in TIERS:
        return None
    return TIERS.index(r["tier"]) * 4 + DIVISIONS.get(r["division"], 3)


def score_to_rank(score):
    tier = TIERS[min(int(score // 4), len(TIERS) - 1)]
    div = ["IV", "III", "II", "I"][int(score % 4)] if tier not in ("MASTER", "GRANDMASTER", "CHALLENGER") else ""
    return {"tier": tier, "division": div}


def recent_games(puuid, count=20):
    """The player's recent real matches (no practice, custom or tutorial); None if unavailable."""
    # No second try here: it would hold up everyone else. Incomplete players are fetched again at the end of the match
    # analysis (_run_analysis) and on the next round in champ select (analysis_tick).
    with _history_lock:
        mh = lcu.get(f"/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex={count}",
                     timeout=HISTORY_TIMEOUT)
    if not mh:
        return None
    out = []
    for gm in (mh.get("games") or {}).get("games") or []:
        if gm.get("gameType") != "MATCHED_GAME" or gm.get("gameMode") in ("PRACTICETOOL", "TUTORIAL"):
            continue
        p = (gm.get("participants") or [{}])[0]
        st = p.get("stats") or {}
        if gm.get("gameDuration", 0) < 300:  # skip games that ended early (remake)
            continue
        out.append({"championId": p.get("championId"), "win": bool(st.get("win")),
                    "k": st.get("kills", 0), "d": st.get("deaths", 0), "a": st.get("assists", 0),
                    "time": gm.get("gameCreation", 0), "queueId": gm.get("queueId")})
    out.sort(key=lambda g: g["time"], reverse=True)
    return out[:count]


_FAILED = object()  # a part of a player's data raised an unexpected error


def _part(fn, *args, **kw):
    """One part of a player's data; an unexpected error (a strange client answer) costs only that part.
    LCUOffline still ends the whole fetch."""
    try:
        return fn(*args, **kw)
    except LCUOffline:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"  analysis: {getattr(fn, '__name__', 'read')} failed: {type(e).__name__}: {e}")
        return _FAILED


def _fetch_raw(puuid):
    """The player's champion independent raw data. `complete`: every part was fetched (only then cached)."""
    summ = _part(summoner_by_puuid, puuid, timeout=ANALYSIS_TIMEOUT)
    rank = _part(rank_info, puuid)
    games = _part(recent_games, puuid)
    mastery = _part(lcu.get, f"/lol-champion-mastery/v1/{puuid}/champion-mastery", timeout=ANALYSIS_TIMEOUT)
    failed = any(x is _FAILED for x in (summ, rank, games, mastery))
    summ, rank, games, mastery = (None if x is _FAILED else x for x in (summ, rank, games, mastery))
    return {"summoner": summ or {}, "rank": rank, "games": games or [],
            "mastery": mastery if isinstance(mastery, list) else [],
            "complete": not failed and games is not None and mastery is not None}


def _load_raw(puuid):
    raw = None
    try:
        raw = _fetch_raw(puuid)
    except LCUOffline:
        pass
    except Exception as e:  # noqa: BLE001 - the Future must finish and leave _player_inflight in any case
        print(f"  analysis: player data failed: {type(e).__name__}: {e}")
    finally:
        with _raw_lock:
            _player_inflight.pop(puuid, None)
            if raw and raw["complete"]:
                now = time.time()
                # Expired entries are dropped here (else every player ever met would stay in memory).
                for old in [p for p, (at, _) in _player_raw.items() if now - at >= PLAYER_TTL]:
                    del _player_raw[old]
                _player_raw[puuid] = (now, raw)
    return raw


def player_raw(puuid):
    """Future for a player's raw data: done if cached, the same one if in flight, else submitted to the pool."""
    with _raw_lock:
        hit = _player_raw.get(puuid)
        if hit and time.time() - hit[0] < PLAYER_TTL:
            f = Future()
            f.set_result(hit[1])
            return f
        f = _player_inflight.get(puuid)
        if f is None:
            f = _analysis_pool.submit(_load_raw, puuid)
            _player_inflight[puuid] = f
        return f


def build_player(p, raw):
    """Rank, form, champion performance, mastery and tags from raw data, for this match's champion."""
    res = {**p, "rank": None, "form": None, "champ": None, "mastery": None, "tags": []}
    res.setdefault("icon", 0)
    if not raw or not p.get("puuid") or p.get("bot"):
        return res
    s = raw["summoner"]
    if not res.get("name"):
        # In game the client sends no name/icon; we ask by id (cached).
        res["name"] = s.get("name", "")
        res["tag"] = s.get("tag") or res.get("tag", "")
    res["icon"] = res.get("icon") or s.get("icon") or 0
    res["rank"] = raw["rank"]
    games = raw["games"]
    if games:
        wins = sum(g["win"] for g in games)
        streak = 0
        for g in games:
            if g["win"] == games[0]["win"]:
                streak += 1
            else:
                break
        res["form"] = {"games": len(games), "wins": wins, "streak": streak if games[0]["win"] else -streak,
                       "last": [g["win"] for g in games[:10]]}
    cg = [g for g in games if g["championId"] == p.get("championId")]
    if cg:
        k, d, a = (sum(g[x] for g in cg) for x in "kda")
        res["champ"] = {"games": len(cg), "wins": sum(g["win"] for g in cg),
                        "kda": round((k + a) / max(d, 1), 2), "avg": [round(k / len(cg), 1), round(d / len(cg), 1), round(a / len(cg), 1)]}
    mastery = raw["mastery"]
    top = sorted(mastery, key=lambda m: m.get("championPoints", 0), reverse=True)
    m = next((x for x in mastery if x.get("championId") == p.get("championId")), None)
    if m:
        res["mastery"] = {"level": m.get("championLevel", 0), "points": m.get("championPoints", 0),
                          "lastPlay": m.get("lastPlayTime", 0),
                          "rank": next((i + 1 for i, x in enumerate(top) if x.get("championId") == p.get("championId")), None)}
    res["tags"] = player_tags(res, games)
    return res


def analyze_player(p):
    """Rank, form, champion performance, mastery and tags for one player."""
    if not p.get("puuid") or p.get("bot"):
        return build_player(p, None)
    return build_player(p, player_raw(p["puuid"]).result())


def player_tags(r, games):
    """Notable facts: {text (fallback), kind: good | bad | info, code, params}"""
    tags = []

    def tag(code, text, kind, **params):
        tags.append({"text": text, "kind": kind, "code": code, "params": params})

    m, c, f = r["mastery"], r["champ"], r["form"]
    points = (m or {}).get("points", 0)
    if points < 10000 and not c:
        tag("new_on_champ", "New on this champion", "bad")
    elif m and m.get("rank") == 1:
        tag("main_champ", "Main champion", "good")
    elif points >= 200000:
        tag("champ_expert", "Champion expert", "good")
    if m and m.get("lastPlay") and time.time() * 1000 - m["lastPlay"] > 60 * 24 * 3600 * 1000:
        tag("champ_long_break", "Has not played this champion for a long time", "info")
    if f:
        if f["streak"] >= 3:
            tag("win_streak", f"{f['streak']} win streak", "good", n=f["streak"])
        elif f["streak"] <= -3:
            tag("loss_streak", f"{-f['streak']} loss streak", "bad", n=-f["streak"])
        if f["games"] >= 8:
            wr = f["wins"] / f["games"]
            if wr >= 0.65:
                tag("in_form", "In form", "good")
            elif wr <= 0.35:
                tag("out_of_form", "Out of form", "bad")
    if c and c["games"] >= 4 and c["wins"] / c["games"] >= 0.65:
        tag("good_on_champ", "Good on this champion", "good")
    if not games:
        tag("no_recent_games", "No recent match data", "info")
    return tags


def live_game_players():
    """Gets the 10 players in the game from the client: (key, [my team, enemy team])."""
    gs = lcu.get("/lol-gameflow/v1/session") or {}
    gd = gs.get("gameData") or {}
    sel = {}
    for s in gd.get("playerChampionSelections") or []:
        sel[s.get("puuid") or s.get("summonerInternalName")] = s
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    teams = []
    for team in (gd.get("teamOne") or [], gd.get("teamTwo") or []):
        players = []
        for p in team:
            s = sel.get(p.get("puuid")) or sel.get(p.get("summonerInternalName")) or {}
            players.append({
                "puuid": p.get("puuid"),
                "bot": bool(p.get("botDifficulty") and p.get("botDifficulty") != "NONE") or not p.get("puuid"),
                "name": p.get("gameName") or p.get("summonerName") or p.get("riotIdGameName") or "",
                "tag": p.get("tagLine") or p.get("riotIdTagLine") or "",
                "icon": p.get("profileIconId") or 0,
                "championId": p.get("championId") or s.get("championId") or 0,
                "position": p.get("selectedPosition") or "",
                "spells": [s.get("spell1Id") or 0, s.get("spell2Id") or 0],
                "isMe": p.get("puuid") == me,
            })
        teams.append(players)
    _add_missing_players(teams, sel, me)
    if teams and teams[1] and any(p["isMe"] for p in teams[1]):
        teams.reverse()  # our team always first
    return gd.get("gameId"), teams


def _add_missing_players(teams, sel, me):
    """The client sometimes drops a player from the team lists (e.g. 5 vs 4) while the champion selections list
    has them: fills the gaps from there. The team comes from live game data (by champion name); if that is
    not there yet (loading screen), the player goes to the only short team."""
    if len(teams) != 2:
        return
    known = {p["puuid"] for t in teams for p in t if p.get("puuid")}
    missing = [s for key, s in sel.items() if s.get("puuid") and s["puuid"] not in known]
    if not missing:
        return
    live = live_client_players() or []
    names = {c["id"]: c["name"] for c in champions()} if live else {}
    my_team_no = next((i for i, t in enumerate(teams) if any(p["puuid"] == me for p in t)), None)
    my_side = None
    for lp in live:
        if my_team_no is not None and any(names.get(p["championId"]) == lp.get("championName") for p in teams[my_team_no]):
            my_side = lp.get("team")
            break
    for s in missing:
        cid = s.get("championId") or 0
        target = None
        lp = next((x for x in live if names.get(cid) and x.get("championName") == names.get(cid)), None)
        if lp and my_side and my_team_no is not None:
            target = my_team_no if lp.get("team") == my_side else 1 - my_team_no
        else:
            short = [i for i, t in enumerate(teams) if len(t) < 5]
            if len(short) == 1:
                target = short[0]
        if target is None:
            continue
        teams[target].append({
            "puuid": s["puuid"], "bot": False, "name": "", "tag": "", "icon": 0,
            "championId": cid, "position": "",
            "spells": [s.get("spell1Id") or 0, s.get("spell2Id") or 0], "isMe": s["puuid"] == me,
        })


def match_players(game_id):
    """For testing: sets up the 10 players of a past match as if it were the current match."""
    full = lcu.get(f"/lol-match-history/v1/games/{game_id}", timeout=25) or {}
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    ids = {i["participantId"]: i["player"] for i in full.get("participantIdentities", [])}
    by_team = {}
    for p in full.get("participants", []):
        pl = ids.get(p["participantId"], {})
        by_team.setdefault(p.get("teamId"), []).append({
            "puuid": pl.get("puuid"), "bot": not pl.get("puuid"),
            "name": pl.get("gameName") or pl.get("summonerName") or "", "tag": pl.get("tagLine", ""),
            "icon": pl.get("profileIcon") or 0,
            "championId": p.get("championId"), "position": "",
            "spells": [p.get("spell1Id") or 0, p.get("spell2Id") or 0], "isMe": pl.get("puuid") == me,
        })
    teams = [by_team.get(100, []), by_team.get(200, [])]
    if any(p["isMe"] for p in teams[1]):
        teams.reverse()
    return f"test-{game_id}", teams


def _run_analysis(key, teams):
    """Players are written to their slots as they finish (the phone fills rows one by one); when all are done
    team averages are computed."""
    flat = [p for t in teams for p in t]
    pending = {}
    for i, p in enumerate(flat):
        if p.get("puuid") and not p.get("bot"):
            pending[player_raw(p["puuid"])] = i  # cached and prefetched ones are ready at once
        else:
            _fill_slot(key, i, build_player(p, None))
    by_future = {}
    for f, i in pending.items():
        by_future.setdefault(f, []).append(i)
    retry = []
    for f in as_completed(by_future):
        raw = f.result()
        for i in by_future[f]:
            _fill_slot(key, i, build_player(flat[i], raw))
        if raw and not raw["complete"]:
            retry.append(by_future[f])
    # Timed out (incomplete) players are retried once after everyone else is done;
    # meanwhile their cards show partial data and are completed if an answer comes.
    for idxs in retry:
        with _analysis_lock:
            if _analysis["key"] != key:
                return
        raw = player_raw(flat[idxs[0]]["puuid"]).result()
        if raw and (raw["games"] or raw["mastery"] or raw["rank"]):
            for i in idxs:
                _fill_slot(key, i, build_player(flat[i], raw), replace=True)
    with _analysis_lock:
        if _analysis["key"] != key:
            return
        it = iter(_analysis["slots"])
    out = []
    for t in teams:
        players = [next(it) for _ in t]
        scores = [s for s in (rank_score(p["rank"]) for p in players) if s is not None]
        avg = score_to_rank(sum(scores) / len(scores)) if scores else None
        out.append({"players": players, "avgRank": avg, "ranked": len(scores)})
    with _analysis_lock:
        if _analysis["key"] == key:
            _analysis.update(status="ready", data={"teams": out})


def _fill_slot(key, i, player, replace=False):
    with _analysis_lock:
        if _analysis["key"] != key:
            return
        if _analysis["slots"][i] is None:
            _analysis["done"] += 1
        elif not replace:
            return
        _analysis["slots"][i] = player


def _partial_data():
    """During analysis: finished players are full, pending ones have basic info and `pending: true`.
    (Called under the lock.)"""
    slots = iter(_analysis["slots"])
    teams = []
    for t in _analysis["teams"]:
        players = []
        for p in t:
            done = next(slots)
            players.append(done if done is not None else
                           {**p, "pending": True, "rank": None, "form": None, "champ": None, "mastery": None, "tags": []})
        teams.append({"players": players, "avgRank": None, "ranked": 0})
    return {"teams": teams}


_live = {"key": None, "players": None}
NO_BAN = -1  # a ban slot whose player banned nothing
_last_bans = {"mine": [], "theirs": [], "time": 0, "game": None}
BANS_MAX_AGE = 20 * 60  # s: bans without a game id are shown only this long after champ select


def record_bans(s):
    """Bans of a (normalized) champ select session split by team, kept for the game's analysis."""
    my_cells = {p.get("cellId") for p in s.get("myTeam", [])}
    mine, theirs = [], []
    for group in s.get("actions", []):
        for a in group:
            if a.get("type") == "ban":
                (mine if a.get("actorCellId") in my_cells else theirs).append(ban_slot(a))
    _last_bans.update(mine=mine, theirs=theirs, time=time.time(), game=s.get("gameId") or None)


def ban_slot(a):
    """What one ban action shows in its slot: the champion id, NO_BAN when the player banned nothing (the turn is over
    without a champion), 0 while the turn is still open. One value per ban action, in the client's order, so a slot
    never moves: with only the banned champions in the list a skipped ban shifted every later one a slot to the left."""
    if not a.get("completed"):
        return 0
    cid = a.get("championId") or 0
    return cid if cid > 0 else NO_BAN


def bans_for(key):
    """Bans recorded for the game [key] (gameflow gameId); None if they belong to another game."""
    game = _last_bans.get("game")
    if game is not None and key is not None:
        if str(game) != str(key):
            return None
    elif time.time() - _last_bans["time"] >= BANS_MAX_AGE:
        return None
    # The analysis lists banned champions only (apps up to 1.7.2 draw an icon for every entry).
    return [c for c in _last_bans["mine"] if c > 0], [c for c in _last_bans["theirs"] if c > 0]


class LiveClient:
    """The game's live data service (https://127.0.0.1:2999/liveclientdata, up while a match runs). One connection is
    kept and reused, so the state rebuilds in game do not open a new TLS connection every time."""

    def __init__(self, port=2999):
        self.port = port
        self._conn = None
        self._lock = threading.Lock()

    def get(self, path, timeout=1):
        """JSON of /liveclientdata/<path>. OSError if the service is not reachable or answers an error."""
        with self._lock:
            for attempt in range(2):
                conn, reused = self._conn, self._conn is not None
                self._conn = None
                if conn is None:
                    conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=lcu.ctx, timeout=timeout)
                try:
                    if conn.sock is not None:
                        conn.sock.settimeout(timeout)
                    conn.request("GET", f"/liveclientdata/{path}", headers={"Accept": "application/json"})
                    r = conn.getresponse()
                    body = r.read()
                except TimeoutError:
                    conn.close()
                    raise
                except (OSError, http.client.HTTPException) as e:
                    conn.close()
                    if reused and attempt == 0:
                        continue  # the kept connection went stale (a new match): once more on a new one
                    raise OSError(f"live data: {type(e).__name__}") from e
                except BaseException:
                    conn.close()
                    raise
                if r.will_close:
                    conn.close()
                else:
                    self._conn = conn
                if r.status != 200:
                    raise OSError(f"live data: HTTP {r.status}")
                return json.loads(body)
        raise OSError("live data: unreachable")

    def close(self):
        with self._lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()


LIVE_CLIENT = LiveClient()


def live_client_players():
    """Live game data (on port 2999 once the game has loaded): spells and runes
    of all players, bots included."""
    try:
        data = LIVE_CLIENT.get("playerlist", timeout=2)
        return data if isinstance(data, list) else None
    except (OSError, ValueError):
        return None


def enrich_analysis(data, key):
    """Adds live spell/rune info, bots and bans to a finished analysis."""
    out = {**data, "teams": [{**t, "players": [dict(p) for p in t["players"]]} for t in data["teams"]]}
    bans = bans_for(key)
    if bans and len(out["teams"]) >= 2:
        out["teams"][0]["bans"], out["teams"][1]["bans"] = bans

    if _live["key"] != key:
        pl = live_client_players()
        if not pl:
            return out
        _live.update(key=key, players=pl)
    pl = _live["players"]

    info = perk_info()
    spell_by_name = {}
    for s in sorted(all_spells(), key=lambda s: -s["id"]):  # for equal names keep the lower id
        spell_by_name[s.get("name")] = s
    champ_ids = {c["name"]: c["id"] for c in champions()}

    def attach(p, lp):
        runes = lp.get("runes") or {}
        key_id = (runes.get("keystone") or {}).get("id")
        sec_id = (runes.get("secondaryRuneTree") or {}).get("id")
        p["runes"] = {"keystone": (info.get(key_id) or {}).get("icon", ""),
                      "keystoneName": (runes.get("keystone") or {}).get("displayName", ""),
                      "secondary": (info.get(sec_id) or {}).get("icon", "")}
        ss = lp.get("summonerSpells") or {}
        p["spellIcons"] = [
            (spell_by_name.get((ss.get(k) or {}).get("displayName")) or {}).get("iconPath", "")
            for k in ("summonerSpellOne", "summonerSpellTwo")
        ]

    by_riot_id = {lp.get("riotId"): lp for lp in pl}
    my_side = None
    for ti, t in enumerate(out["teams"]):
        for p in t["players"]:
            lp = by_riot_id.get(f"{p.get('name')}#{p.get('tag')}")
            if lp:
                attach(p, lp)
                if ti == 0:
                    my_side = lp.get("team")
    if my_side:  # add bots to the right team
        for lp in pl:
            if lp.get("isBot"):
                bot = {"bot": True, "name": lp.get("championName", ""), "tag": "", "isMe": False, "icon": 0,
                       "championId": champ_ids.get(lp.get("championName"), 0),
                       "position": lp.get("position", ""), "tags": []}
                attach(bot, lp)
                out["teams"][0 if lp.get("team") == my_side else 1]["players"].append(bot)
    return out


def analysis_state(test_game=None):
    """Starts the analysis if needed and returns its state."""
    if test_game:
        key, teams = match_players(int(test_game))
    else:
        if lcu.get("/lol-gameflow/v1/gameflow-phase") not in ("GameStart", "InProgress", "Reconnect"):
            return {"status": "idle"}
        if is_tft_mode(current_game_mode()):
            return {"status": "unsupported"}
        key, teams = live_game_players()
    if not teams or not any(teams):
        return {"status": "nodata"}
    with _analysis_lock:
        if _analysis["key"] != key:
            total = sum(len(t) for t in teams)
            _analysis.update(key=key, status="loading", data=None, done=0, total=total,
                             teams=teams, slots=[None] * total)
            threading.Thread(target=_run_analysis, args=(key, teams), daemon=True).start()
        res = {k: _analysis[k] for k in ("status", "data", "done", "total")}
        if res["status"] == "loading":
            res["data"] = _partial_data()
    if res["status"] == "ready" and res["data"]:
        res["data"] = enrich_analysis(res["data"], key)
    return res


_last_api_use = 0.0       # when the phone/web last asked for state
_analysis_auto = {"phase": None}
ANALYSIS_IDLE_WINDOW = 15 * 60


def note_api_use():
    global _last_api_use
    _last_api_use = time.time()
    note_demand()


def analysis_tick():
    """Background: prefetches teammates in champ select and starts the analysis as soon as the game starts
    (without waiting for the phone to open the game screen). Leaves the client alone when the remote is unused."""
    if time.time() - _last_api_use > ANALYSIS_IDLE_WINDOW and not PUSH.active():
        return
    phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2)
    if phase == "ChampSelect":
        _analysis_auto["phase"] = phase
        s = champ_select_session() or {}
        if s:
            record_bans(s)  # the analysis shows this game's bans even if the phone never opened champ select
        # Only my team: enemy ids are hidden in champ select (Riot rule), they come at game start.
        for p in s.get("myTeam") or []:
            if p.get("puuid"):
                player_raw(p["puuid"])
    elif phase in ("GameStart", "InProgress", "Reconnect"):
        if _analysis_auto["phase"] != "game" and not is_tft_mode(current_game_mode()):
            started = analysis_state().get("status") in ("loading", "ready")
            _analysis_auto["phase"] = "game" if started else phase  # not yet: try again soon
    else:
        _analysis_auto["phase"] = phase


def _note_league_version():
    """Telemetry setup info: version of the connected League client (once per connection)."""
    st = telemetry.state()
    if st is None or not st.url or st.system.get("league") or lcu.port is None:
        return
    data = lcu.get("/system/v1/builds") or {}
    telemetry.set_system("league", str(data.get("version") or ""))


ANALYSIS_BUSY_PHASES = ("ChampSelect", "GameStart", "InProgress", "Reconnect")


def analysis_wait_timeout():
    return 2 if _analysis_auto.get("phase") in ANALYSIS_BUSY_PHASES else 10


def analysis_loop():
    seqs = None
    while True:
        # With the stream: on a change, else every 2 s in champ select and while waiting for the game's players, and
        # every 10 s otherwise (also once the match analysis started: only a phase change matters then, and it comes
        # as an event). Without the stream: every 2 s (the loop_wait fallback), as before.
        seqs = loop_wait(2, analysis_wait_timeout(), seqs=seqs)
        try:
            _note_league_version()
            analysis_tick()
        except LCUOffline:
            pass
        except Exception as e:  # background analysis must never take the server down
            print(f"analysis loop: {e}", flush=True)
            time.sleep(5)


# ---------------------------------------------------------------------------
# Friends, invites and chat
# ---------------------------------------------------------------------------

AVAIL_ORDER = {"chat": 0, "away": 1, "dnd": 2, "mobile": 3, "offline": 4}
GROUP_CHAT_NAMES = {"championSelect": "Champ select chat", "customGame": "Lobby chat",
                    "lobby": "Lobby chat", "postGame": "Post-game chat", "club": "Club chat"}
# Group chat type -> language independent name code (unknown ones "group")
GROUP_CHAT_CODES = {"championSelect": "champ_select", "customGame": "lobby", "lobby": "lobby",
                    "postGame": "post_game", "club": "club"}


def my_chat_id():
    return static_data("chat_me", lambda: (lcu.get("/lol-chat/v1/me") or {}).get("pid"))


def friends_state():
    out = []
    for f in lcu.get("/lol-chat/v1/friends") or []:
        lol = f.get("lol") or {}
        out.append({
            "id": f.get("pid") or f.get("id"),
            "summonerId": f.get("summonerId"),
            "puuid": f.get("puuid"),
            "name": f.get("gameName") or f.get("name") or "",
            "tag": f.get("gameTag") or "",
            "icon": f.get("icon"),
            "availability": f.get("availability") or "offline",
            "product": f.get("product") or "",
            "status": lol.get("gameStatus") or "",
            "queueId": int(lol["queueId"]) if str(lol.get("queueId") or "").lstrip("-").isdigit() else None,
            "championId": int(lol["championId"]) if str(lol.get("championId") or "").isdigit() else 0,
            "since": int(lol["timeStamp"]) if str(lol.get("timeStamp") or "").isdigit() else 0,
            "lastSeen": f.get("lastSeenOnlineTimestamp") or 0,
            "statusMessage": f.get("statusMessage") or "",
        })
    out.sort(key=lambda f: (AVAIL_ORDER.get(f["availability"], 5), f["name"].lower()))
    return out


def sender_name(msg, friends_by_id):
    pid = msg.get("fromPid") or msg.get("fromId")
    if pid and pid in friends_by_id:
        return friends_by_id[pid]
    sid = msg.get("fromSummonerId")
    if sid:
        info = summoner_by_id(sid)
        if info and info["name"]:
            return info["name"]
    return ""


def friend_icons(friends=None):
    """puuid -> profile icon from the friend list."""
    if friends is None:
        friends = lcu.get("/lol-chat/v1/friends") or []
    return {f.get("puuid"): f.get("icon") for f in friends
            if f.get("puuid") and isinstance(f.get("icon"), int) and f.get("icon") > 0}


def conversations_state():
    out = []
    known = None
    for c in lcu.get("/lol-chat/v1/conversations") or []:
        last = c.get("lastMessage") or {}
        group = c.get("type") != "chat"
        icon = 0
        if not group:
            if known is None:
                known = friend_icons()
            icon = summoner_icon(c.get("puuid") or pid_puuid(c.get("pid") or c.get("id")), known=known)
        out.append({
            "id": c["id"],
            "type": c.get("type"),
            "group": group,
            "name": GROUP_CHAT_NAMES.get(c.get("type"), "Group chat") if group else (c.get("gameName") or c.get("name") or ""),
            "nameCode": GROUP_CHAT_CODES.get(c.get("type"), "group") if group else None,
            "tag": "" if group else (c.get("gameTag") or ""),
            "icon": icon,
            "unread": c.get("unreadMessageCount") or 0,
            "last": {"body": last.get("body", ""), "time": last.get("timestamp", ""),
                     "mine": (last.get("fromPid") or last.get("fromId")) == my_chat_id(),
                     "system": last.get("type") not in CHAT_TYPES} if last else None,
        })
    # Sort by latest message, keep group (lobby) chats on top
    out.sort(key=lambda c: (c["last"] or {}).get("time", ""), reverse=True)
    out.sort(key=lambda c: not c["group"])
    return out


CHAT_TYPES = ("chat", "groupchat")
# (pattern, fallback text, language independent code)
_NOTICE_TR = [
    (r"^You are now the party owner\.?$", "You are now the party owner.", "you_party_owner"),
    (r"^(.+) is now the party owner\.?$", r"\1 is now the party owner.", "party_owner"),
    (r"^(.+) has joined the lobby\.?$", r"\1 joined the lobby.", "joined_lobby"),
    (r"^(.+) has left the lobby\.?$", r"\1 left the lobby.", "left_lobby"),
    (r"^(.+) was kicked from the lobby\.?$", r"\1 was kicked from the lobby.", "kicked_lobby"),
]


def parse_notice(text):
    """Recognizes a client notice: (fallback text, {code, name}) or (text, None)."""
    for pattern, repl, code in _NOTICE_TR:
        m = re.match(pattern, text or "")
        if m:
            return re.sub(pattern, repl, text), {"code": code, "name": m.group(1) if m.groups() else ""}
    return text, None


def mark_read(conv_id):
    """Marks a chat opened on the phone as read in the client.

    The only way to mark as read is to make the chat active (open); PUTting unreadMessageCount does
    not work. Afterwards the chat open on the PC is restored, or the active chat is cleared.
    """
    before = (lcu.get("/lol-chat/v1/conversations/active") or {}).get("id")
    if before == conv_id:
        return
    lcu.request("PUT", "/lol-chat/v1/conversations/active", {"id": conv_id})
    if before:
        lcu.request("PUT", "/lol-chat/v1/conversations/active", {"id": before})
    else:
        lcu.request("DELETE", "/lol-chat/v1/conversations/active")


def messages_state(conv_id):
    me = my_chat_id()
    flist = friends_state()
    friends = {f["id"]: f["name"] for f in flist}
    known = friend_icons(flist)
    msgs = lcu.get(f"/lol-chat/v1/conversations/{quote(conv_id, safe='')}/messages") or []
    conv = next((c for c in lcu.get("/lol-chat/v1/conversations") or [] if c.get("id") == conv_id), {})
    if conv.get("unreadMessageCount"):
        mark_read(conv_id)
    group = conv.get("type", "chat") != "chat"
    out = []
    for m in msgs[-100:]:
        mine = (m.get("fromPid") or m.get("fromId")) == me
        body = m.get("body", "")
        # Every non-chat type (system, information, celebration...) is shown as a centered notice
        system = m.get("type") not in CHAT_TYPES
        notice = None
        if system:
            body, notice = parse_notice(body)
        name = "" if mine else sender_name(m, friends)
        icon = 0
        if not mine and not system:
            icon = summoner_icon(m.get("fromPuuid") or pid_puuid(m.get("fromPid") or m.get("fromId")),
                                 sid=m.get("fromSummonerId"), known=known)
        if system and body in ("joined_room", "left_room"):
            # Client internal messages: hide in direct chats, make readable in groups
            if not group:
                continue
            notice = {"code": ("you_" if mine else "") + body, "name": "" if mine else name}
            body = f"{'You' if mine else (name or 'A player')} {'joined' if body == 'joined_room' else 'left'}"
        out.append({"id": m.get("id"), "body": body, "time": m.get("timestamp", ""),
                    "mine": mine, "system": system, "from": name, "fromIcon": icon, "notice": notice})
    return out


def social_summary():
    """Short summary sent to the phone every second: unread messages and pending invites."""
    unread = sum(c.get("unreadMessageCount") or 0 for c in lcu.get("/lol-chat/v1/conversations") or [])
    invites = []
    for inv in lcu.get("/lol-lobby/v2/received-invitations") or []:
        if (inv.get("state") or "").lower() != "pending":
            continue
        q = (inv.get("gameConfig") or {}).get("queueId")
        qname, qcode, qparams = queue_label(q) if q else ("", None, None)
        invites.append({"id": inv.get("invitationId"),
                        "from": inv.get("fromSummonerName") or inv.get("fromGameName") or "",
                        "fromId": inv.get("fromSummonerId"),
                        "fromCode": None,
                        "queue": qname, "queueNameCode": qcode, "queueNameParams": qparams})
    # The inviter's icon (and name if empty) is looked up by id (cached)
    for inv in invites:
        s = (summoner_by_id(inv["fromId"]) if inv["fromId"] else None) or {}
        inv["fromIcon"] = s.get("icon") or 0
        if not inv["from"]:
            inv["from"] = s.get("name", "")
            if not inv["from"]:
                inv["from"], inv["fromCode"] = "A friend", "unknown_friend"
    return {"unread": unread, "invites": invites}


def recent_players():
    """Recently played players (for the invite panel): newest first, each once,
    excluding friends and ourselves."""
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    friends = {f.get("puuid") for f in lcu.get("/lol-chat/v1/friends") or []}
    rows = lcu.get("/lol-match-history/v1/recently-played-summoners", timeout=15) or []
    rows.sort(key=lambda r: r.get("gameCreationDate") or "", reverse=True)
    out, seen = [], set()
    for r in rows:
        p = r.get("puuid")
        if not p or p in seen or p == me or p in friends or not r.get("summonerId"):
            continue
        seen.add(p)
        out.append({"summonerId": r["summonerId"], "name": r.get("gameName") or r.get("summonerName") or "",
                    "tag": r.get("tagLine") or "", "championId": r.get("championId") or 0,
                    "icon": r.get("profileIconId") or 0,
                    "time": r.get("gameCreationDate") or ""})
    out = out[:25]
    # The list has no icons: fill them with one bulk request (cached); errors must not break the list
    try:
        infos = summoners_by_ids([p["summonerId"] for p in out if not p["icon"]])
    except LCUOffline:
        raise
    except Exception:
        infos = {}
    for p in out:
        p["icon"] = p["icon"] or (infos.get(p["summonerId"]) or {}).get("icon") or 0
    return out


def send_message(conv_id, body, group):
    body = (body or "").strip()
    if not body:
        return 400, err("EMPTY_MESSAGE", "Cannot send an empty message")
    if len(body) > 500:
        return 400, err("MESSAGE_TOO_LONG", "Message is too long", max=500)
    return lcu.request("POST", f"/lol-chat/v1/conversations/{quote(conv_id, safe='')}/messages",
                       {"body": body, "type": "groupchat" if group else "chat"})


# ---------------------------------------------------------------------------
# Auto mode: accept the match, ban, pick, apply runes and spells.
# Runs on the server in the background so it works while the phone is locked.
# ---------------------------------------------------------------------------
from collections import deque

AUTO_FILE = os.path.join(DATA_DIR, paths.AUTO_NAME)
_auto_events = deque(maxlen=30)
_auto_done = {"session": None, "actions": set(), "tries": {}, "intent": False, "loadout": None, "ready": None}


def load_autopilot():
    """Settings on disk (including the old single-list format) -> per-role settings (kumanda_autopilot)."""
    try:
        with open(AUTO_FILE) as f:
            return autopilot.load(json.load(f))
    except (OSError, ValueError):
        return autopilot.defaults()


# Current settings. Replaced as a whole (never changed in place) so the auto mode thread always sees either the old
# or the new settings, never a half-updated dict.
_auto = load_autopilot()
_auto_save_lock = threading.Lock()


def write_json_atomic(path, data):
    """Writes JSON next to [path] and moves it into place: a crash mid-write never leaves a broken file."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def save_autopilot(a):
    """Validates and saves settings from the phone."""
    global _auto
    try:
        new = autopilot.validate(a)
    except autopilot.InvalidSettings as e:
        return 400, err(e.code, e.text)
    except (TypeError, ValueError, AttributeError):
        raise BadInput("invalid settings") from None
    with _auto_save_lock:
        write_json_atomic(AUTO_FILE, new)  # first: a failed write keeps the old settings in use and on disk
        _auto = new
    if new["enabled"]:
        auto_log("Auto mode enabled", "autopilot_enabled")
    else:
        auto_log("Settings saved", "settings_saved")
    return 200, {"message": None}


def auto_log(text, code, **params):
    """Auto mode log entry: fallback `text` + language independent `code`/`params`."""
    _auto_events.appendleft({"time": time.strftime("%H:%M:%S"), "text": text, "code": code, "params": params})
    print(f"  auto: {text}")
    notify_change("state")  # the phone shows the last entry (autopilot.last)


def champ_name_of(cid):
    return next((c["name"] for c in champions() if c["id"] == cid), str(cid))


def autopilot_state():
    info = perk_info()
    icon = lambda pid: (info.get(pid) or {}).get("icon", "")
    pages = [{"id": p["id"], "name": p.get("name", ""),
              # For the strip: keystone and secondary tree icons (like the champ select rune button)
              "keystone": icon((p.get("selectedPerkIds") or [None])[0]), "secondary": icon(p.get("subStyleId"))}
             for p in lcu.get("/lol-perks/v1/pages") or []
             if p.get("isValid", True) and not p.get("isTemporary")]
    return {"settings": dict(_auto), "events": list(_auto_events), "pages": pages}


MAX_LOCK_TRIES = 3


def _auto_reset(sid=None):
    _auto_done.update(session=sid, actions=set(), tries={}, intent=False, loadout=None)


def _auto_champ_select(s):
    if not s:
        return
    sid = s.get("gameId") or s.get("id")
    if _auto_done["session"] != sid:
        _auto_reset(sid)
    me = s.get("localPlayerCellId")
    mine = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    planning = (s.get("timer") or {}).get("phase") == "PLANNING"
    # Lists of the assigned role; no pick/ban in modes without roles (ARAM, Blind Pick...)
    position = mine.get("assignedPosition")
    picks, bans = autopilot.lists_for(_auto, position)
    pick_ids = [p["id"] for p in picks]

    # Taken/banned champions: completed actions and enemy locks.
    # Teammates' hovers or champions they are picking now are kept apart
    # (we neither snipe nor ban them). My own hover is not a blocker.
    taken, team_claims = set(), set()
    for p in s.get("theirTeam", []):
        if p.get("championId"):
            taken.add(p["championId"])
    for p in s.get("myTeam", []):
        if p.get("cellId") == me:
            continue
        for key in ("championPickIntent", "championId"):
            if p.get(key):
                team_claims.add(p[key])
    my_pick, my_pick_done, my_pick_any = None, 0, False
    for group in s.get("actions", []):
        for a in group:
            cid = a.get("championId") or 0
            if a.get("completed") and cid > 0 and (a.get("type") == "ban" or a.get("actorCellId") != me):
                taken.add(cid)
            if a.get("actorCellId") == me and a.get("type") == "pick":
                my_pick_any = True
                if a.get("completed"):
                    my_pick_done = cid or my_pick_done
                elif my_pick is None:
                    my_pick = a
    team_claims -= taken
    my_intent = mine.get("championPickIntent") or 0

    def first_available(prefs, kind):
        listed = [i for i in (lcu.get(f"/lol-champ-select/v1/{kind}-champion-ids") or []) if isinstance(i, int) and i > 0]
        for cid in prefs:
            if cid in taken or cid in team_claims:
                continue
            if kind == "bannable" and cid == my_intent:
                continue
            if listed and cid not in listed:
                continue
            return cid
        return None

    # 1) Planning phase: hover the role's first available champion (unless the user hovered one)
    if planning and my_pick and pick_ids and not _auto_done["intent"]:
        _auto_done["intent"] = True
        cid = None if my_intent else first_available(pick_ids, "pickable")
        if cid:
            st, _ = lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{my_pick['id']}", {"championId": cid})
            if 200 <= st < 300:
                auto_log(f"{champ_name_of(cid)} hovered", "champ_hovered", championId=cid, champion=champ_name_of(cid))
            else:
                # Not hovered: try again on the next tick, a few times at most (planning is short).
                tries = _auto_done["tries"]["hover"] = _auto_done["tries"].get("hover", 0) + 1
                _auto_done["intent"] = tries >= MAX_LOCK_TRIES
                print(f"  auto: hover {cid} failed ({st}), try {tries}")

    # 2) My turn: ban or pick from the role's list
    if not planning:
        for group in s.get("actions", []):
            for a in group:
                if a.get("actorCellId") != me or a.get("completed") or not a.get("isInProgress"):
                    continue
                if a["id"] in _auto_done["actions"]:
                    continue
                kind = a.get("type")
                prefs = bans if kind == "ban" else pick_ids if kind == "pick" else []
                if not prefs:
                    continue
                cid = first_available(prefs, "bannable" if kind == "ban" else "pickable")
                if not cid:
                    _auto_done["actions"].add(a["id"])
                    auto_log(f"No champion left, the {'ban' if kind == 'ban' else 'pick'} is up to you",
                             "no_champion_left", kind=kind)
                    continue
                time.sleep(1.5)  # short wait so the client UI can catch up
                # The player may have locked or banned on the PC meanwhile: look again before acting.
                fresh = champ_select_session() or {}
                now_a = next((x for g in fresh.get("actions", []) for x in g if x.get("id") == a["id"]), None)
                if now_a is None or now_a.get("completed") or not now_a.get("isInProgress"):
                    _auto_done["actions"].add(a["id"])
                    continue
                st, d = lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{a['id']}",
                                    {"championId": cid, "completed": True})
                ok_text, fail_text = ("banned", "ban failed") if kind == "ban" else ("locked", "lock failed")
                ok_code, fail_code = ("champ_banned", "champ_ban_failed") if kind == "ban" else ("champ_locked", "champ_lock_failed")
                if 200 <= st < 300:
                    _auto_done["actions"].add(a["id"])
                    auto_log(f"{champ_name_of(cid)} {ok_text}", ok_code, championId=cid, champion=champ_name_of(cid))
                else:
                    # Someone may have taken it meanwhile: the next tick re-evaluates the list and retries
                    tries = _auto_done["tries"][a["id"]] = _auto_done["tries"].get(a["id"], 0) + 1
                    if tries >= MAX_LOCK_TRIES:
                        _auto_done["actions"].add(a["id"])
                    auto_log(f"{champ_name_of(cid)} {fail_text} ({st})", fail_code,
                             championId=cid, champion=champ_name_of(cid), status=st)

    # 3) Once a champion is locked: its spells and runes for this role (untouched if not in the list).
    # In modes with pick actions only a completed pick counts (not applied to a hovered champion).
    locked = my_pick_done if my_pick_any else (mine.get("championId") or 0)
    if locked and _auto_done["loadout"] != locked:
        _auto_done["loadout"] = locked
        entry = autopilot.pick_entry(_auto, position, locked)
        if entry:
            _apply_loadout(entry)


def _apply_loadout(entry):
    if entry["spells"]:
        mode, _ = current_map()
        note = apply_spells(entry["spells"], mode)
        if not note:
            auto_log("Spells set", "spells_set")
        else:
            auto_log(f"Could not set spells: {note['text']}", "spells_failed",
                     reason=note["code"], **note["params"])
    runes = entry["runes"]
    if runes == "recommended":
        st, d = apply_recommended({"index": 0, "withSpells": False})
        if st == 409:
            auto_log("No free page for recommended runes; pick a page once from the phone", "runes_need_page")
        elif 200 <= st < 300:
            auto_log("Recommended runes applied", "runes_applied")
        else:
            auto_log(f"Could not apply runes ({st})", "runes_failed", status=st)
    elif runes != "none":
        st, d = lcu.request("PUT", "/lol-perks/v1/currentpage", int(runes))
        if 200 <= st < 300:
            auto_log("Rune page selected", "rune_page_set")
        else:
            auto_log(f"Could not select rune page ({st})", "rune_page_failed", status=st)


# Notification events (match found, ban/pick turn) are detected in the same loop
PUSH = push_mod.PushService(DATA_DIR, host_fn=lambda: push_host())
FIREWALL = firewall_mod.Firewall()
FIREWALL_STATE = os.path.join(DATA_DIR, "firewall.json")


def firewall_watch(sleep=time.sleep):
    """Windows: a while after start, check whether the firewall lets the phone in. If a block rule is in the way
    (a dismissed or cancelled Windows prompt), open the fix's UAC prompt once; after the user declines it, only the
    window's banner and its Allow button remain (no prompt at every start)."""
    sleep(20)
    status = FIREWALL.check()
    telemetry.count(f"fw.{status}")
    if status != "blocked" or _firewall_declined():
        return
    result = FIREWALL.fix()
    telemetry.count(f"fw.fix_{result}")
    if result == "cancelled":
        try:
            with open(FIREWALL_STATE, "w", encoding="utf-8") as f:
                json.dump({"declinedAt": int(time.time())}, f)
        except OSError:
            pass


def _firewall_declined():
    try:
        with open(FIREWALL_STATE, encoding="utf-8") as f:
            return bool(json.load(f).get("declinedAt"))
    except (OSError, ValueError, AttributeError):
        return False
_push_detector = push_events.EventDetector()
_activity = live_activity.ActivityTracker()
_activity_queue = {"name": None}  # queue name for this cycle (read once when queueing)


def _activity_tick(phase, rc, session):
    """iPhone Live Activity: update/end it if the visible state changed. Queue name and queue time are read
    once per cycle."""
    search = None
    if phase in ("Matchmaking", "ReadyCheck", "ChampSelect", push_events.LOADING):
        if _activity_queue["name"] is None:
            try:
                q = ((lcu.get("/lol-gameflow/v1/session") or {}).get("gameData") or {}).get("queue") or {}
                _activity_queue["name"] = queue_name(q.get("id")) if q.get("id") else ""
            except LCUOffline:
                raise
            except Exception:
                _activity_queue["name"] = ""
        if phase == "Matchmaking" and _activity.queue_since is None:
            search = lcu.get("/lol-matchmaking/v1/search") or {}
    else:
        _activity_queue["name"] = None
    change = _activity.update(phase, ready_check=rc, session=session, search=search,
                              queue=(_activity_queue["name"] or "")[:48],
                              champ_name=lambda cid: champ_name_of(cid)[:32], auto=bool(_auto.get("enabled")))
    PUSH.activity(change)
    if change is None and _activity.state is None and phase not in ("Matchmaking", "ReadyCheck", "ChampSelect",
                                                                     push_events.LOADING):
        PUSH.end_orphan_activities()  # phase without an activity: close leftovers from a previous run


GAME_START_GIVE_UP = 300  # s on the loading screen: "game started" is sent anyway (the live data service never came up)
_start_gate = {"done": False}


def _push_phase(phase):
    """The phase for notifications and the Live Activity: while the client says "in game" but the match clock is not
    running yet (loading screen), push_events.LOADING; the client phase once the match has started. The client enters
    InProgress when the loading screen opens, so without this "game started" came minutes early."""
    if phase not in GAME_PHASES:
        _start_gate["done"] = False
        return phase
    if _start_gate["done"]:
        return phase
    try:
        game_id = ((lcu.get("/lol-gameflow/v1/session") or {}).get("gameData") or {}).get("gameId")
    except LCUOffline:
        raise
    except Exception:  # noqa: BLE001
        game_id = None
    st = game_status(game_id)
    if st.get("loaded") or st.get("loadingSeconds", 0) >= GAME_START_GIVE_UP:
        _start_gate["done"] = True
        return phase
    return push_events.LOADING


def autopilot_tick():
    """One step of the auto mode loop: reads the client if auto mode or auto accept is on, or a device
    wants notifications. Notification events are detected from the same snapshot before automation acts;
    sending is queued and does not block this loop. Auto accept is independent of auto mode (champ select
    automation)."""
    settings = _auto  # one consistent snapshot for this tick (a save replaces _auto as a whole)
    auto_on = bool(settings.get("enabled"))
    accept_on = bool(settings.get("autoAccept"))
    push_on = PUSH.active()
    activity_on = push_on and PUSH.activity_wanted()
    if not push_on:
        _push_detector.reset()
    if not activity_on and _activity.state is not None:
        _activity.reset()
    if not auto_on and not accept_on and not push_on:
        return
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase")
        if push_on:
            phase = _push_phase(phase)
        _auto_phase["last"] = phase
    except LCUOffline:
        _auto_phase["last"] = None
        _push_detector.update(None)
        if activity_on:
            change = _activity.update(None)  # client closed: end the activity
            PUSH.activity(change)
            if change is None:
                PUSH.end_orphan_activities()
        raise
    rc = session = None
    if phase == "ReadyCheck" and (push_on or accept_on):
        rc = lcu.get("/lol-matchmaking/v1/ready-check") or {}
    elif phase == "ChampSelect" and (push_on or auto_on):
        session = champ_select_session()
    if push_on:
        for ev in _push_detector.update(phase, rc, session, settings):
            PUSH.notify(ev)
    if activity_on:
        _activity_tick(phase, rc, session)
    if phase == "ReadyCheck" and accept_on:
        if rc.get("playerResponse") == "None":
            st, _ = lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept")
            if 200 <= st < 300:
                auto_log("Match accepted", "match_accepted")
            else:
                auto_log(f"Could not accept match ({st})", "match_accept_failed", status=st)
    if not auto_on:
        return
    if phase == "ChampSelect":
        _auto_champ_select(session)
    else:
        _auto_reset()  # dodge / new queue: the next select starts clean (even if the session id repeats or is empty)


# With the event stream up the loop runs when the client reports a change, and at least this often (timed work:
# auto mode picks, the Live Activity). Without the stream it runs every second, as before.
AUTO_TIMED_PHASES = ("ReadyCheck", "ChampSelect", push_events.LOADING)
AUTO_TIMED_TICK = 1.0  # s
AUTO_IDLE_TICK = 5.0   # s
_auto_phase = {"last": None}  # phase seen by the last tick


def autopilot_offline_wait():
    """Seconds to wait after a tick found no client: longer while nobody looks (each try can mean a process scan);
    0 (normal timing) if someone is looking or the client is known."""
    if lcu.port is not None or someone_looking():
        return 0
    return OFFLINE_AUTO_WAIT if _auto.get("enabled") or _auto.get("autoAccept") else OFFLINE_IDLE_WAIT


def autopilot_loop():
    seqs = None
    offline = False
    while True:
        backoff = autopilot_offline_wait() if offline else 0
        if backoff:
            # Woken early when the event stream comes up or the phone / window starts asking (they find the client).
            seqs = _seqs(("state",))
            end = time.monotonic() + backoff
            while time.monotonic() < end and not someone_looking() and lcu.port is None:
                if wait_topics(("state",), seqs, min(5.0, end - time.monotonic())):
                    break
        else:
            timeout = AUTO_TIMED_TICK if _auto_phase["last"] in AUTO_TIMED_PHASES else AUTO_IDLE_TICK
            seqs = loop_wait(1, timeout, seqs=seqs)
        offline = False
        try:
            autopilot_tick()
        except LCUOffline:
            offline = True
        except Exception as e:  # automation must never take the server down
            auto_log(f"Error: {e}", "error", error=str(e))
            time.sleep(3)


def skins_state():
    """Owned skins and chromas of the locked champion."""
    car = lcu.get("/lol-champ-select/v1/skin-carousel-skins") or []
    out, locked = [], 0
    for sk in car:
        if not sk.get("unlocked") or sk.get("disabled"):
            locked += 1
            continue
        out.append({
            "id": sk["id"], "name": sk.get("name", ""),
            "tile": sk.get("tilePath") or sk.get("splashPath") or "",
            "chromas": [
                {"id": c["id"], "name": c.get("name", ""), "color": (c.get("colors") or ["#888"])[0],
                 "preview": c.get("chromaPreviewPath", "")}
                for c in sk.get("childSkins") or [] if c.get("unlocked") and not c.get("disabled")
            ],
        })
    return {"skins": out, "lockedCount": locked}


def set_skin(skin_id):
    allowed = set()
    for sk in skins_state()["skins"]:
        allowed.add(sk["id"])
        allowed.update(c["id"] for c in sk["chromas"])
    if skin_id not in allowed:
        return 400, err("SKIN_NOT_SELECTABLE", "This skin cannot be selected")
    return lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection", {"selectedSkinId": skin_id})


ASSET_PREFIX = "/lol-game-data/assets/"


def valid_asset_path(p):
    """Only game images: the asset prefix, no parent folders, no query, no control characters."""
    return (isinstance(p, str) and p.startswith(ASSET_PREFIX) and len(p) <= 512 and ".." not in p
            and "?" not in p and "#" not in p and not any(ord(c) < 0x21 or ord(c) == 0x7F for c in p.replace(" ", "")))


def asset(path):
    """Forwards client game images (spell/rune icons) to the phone."""
    icons = _cache["icons"]
    data = icons.get(path)
    if data is None:
        # A space (some image names have one) is sent encoded; other characters as the client gave them.
        status, data = lcu.request("GET", quote(path, safe="/:@-._~!$&'()*+,;=%"), raw=True)
        if status != 200:
            return None
        icons.put(path, data)
    return data


def champion_icon(cid):
    icons = _cache["icons"]
    data = icons.get(cid)
    if data is None:
        status, data = lcu.request(
            "GET", f"/lol-game-data/assets/v1/champion-icons/{cid}.png", raw=True
        )
        if status != 200:
            return None
        icons.put(cid, data)
    return data


# ---------------------------------------------------------------------------
# Simplified state sent to the phone
# ---------------------------------------------------------------------------
def time_left(timer):
    """Seconds left. The client updates the timer only when something changes,
    so we subtract the time since the last update."""
    if timer.get("isInfinite"):
        return 0
    left = timer.get("adjustedTimeLeftInPhase") or 0
    stamp = timer.get("internalNowInEpochMs")
    if stamp:
        left -= time.time() * 1000 - stamp
    return max(0, int(left / 1000))


def time_total(timer):
    """Total seconds of the phase (full timer bar length); 0 if untimed."""
    if timer.get("isInfinite"):
        return 0
    return max(0, int((timer.get("totalTimeInPhase") or 0) / 1000))


DEBUG_DIR = os.path.join(DATA_DIR, "debug")
_last_snapshot = None


def dev_mode():
    """KUMANDA_DEV=1: developer extras (raw champ select recording, test analysis of a past game)."""
    return os.environ.get("KUMANDA_DEV") == "1"


def record_snapshot(s, extra):
    """Developers only (KUMANDA_DEV=1): writes raw champ select data to a local file (only when it changes), so
    problems can be checked against real data instead of guesses. Off for everyone else: the raw session carries
    teammates' names."""
    global _last_snapshot
    if not dev_mode():
        return
    key = json.dumps({
        "timer": (s.get("timer") or {}).get("phase"),
        "actions": s.get("actions"),
        "teams": [(p.get("cellId"), p.get("championId"), p.get("championPickIntent"))
                  for p in s.get("myTeam", []) + s.get("theirTeam", [])],
        "swaps": {f: s.get(f) for f in SWAP_FIELDS},
        "extra": extra,
    }, sort_keys=True)
    if key == _last_snapshot:
        return
    _last_snapshot = key
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        path = os.path.join(DEBUG_DIR, "champselect.jsonl")
        if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
            os.replace(path, path + ".old")
        with open(path, "a") as f:
            f.write(json.dumps({"time": time.strftime("%H:%M:%S"), "extra": extra, "session": s}) + "\n")
    except OSError:
        pass


# Client field -> our type name, and its name in the request path
SWAP_FIELDS = {"positionSwaps": "position", "pickOrderSwaps": "order", "trades": "trade"}
# The session still lists champion trades under `trades`, but since late 2025 the client takes requests at
# `champion-swaps/{id}/...` and answers 404 "Invalid URI format" at the old `trades/{id}/...`.
SWAP_PATHS = {"position": "position-swaps", "order": "pick-order-swaps", "trade": "champion-swaps"}
SWAP_LEGACY_PATHS = {"trade": "trades"}  # older clients, tried once if the new path is not there
SWAP_OPS = {"request", "accept", "decline", "cancel"}


def fallback_allowed(kind, taken):
    """If the client's pickable/bannable list is empty we build our own."""
    if kind == "ban":
        ids = [c["id"] for c in champions()]
    else:
        ids = []
        for c in lcu.get("/lol-champions/v1/owned-champions-minimal") or []:
            own = c.get("ownership") or {}
            if own.get("owned") or c.get("freeToPlay") or (own.get("rental") or {}).get("rented"):
                ids.append(c["id"])
    return [i for i in ids if i not in taken]



def visible_name(p):
    """A teammate's name in champ select, if the client shows it.

    In ranked Riot may hide names: with `nameVisibilityType` "HIDDEN" the name is neither sent nor
    shown (Riot rule; we never try to find a hidden name another way). "VISIBLE" (normal/custom game)
    and "UNHIDDEN" (a visible player in ranked: yourself, your premades...) are shown."""
    if (p.get("nameVisibilityType") or "VISIBLE").upper() == "HIDDEN":
        return ""
    return p.get("gameName") or ""


def is_bot(p):
    """Is this champ select player a bot?

    In recorded real sessions (custom game, queue 3100) bots come with `isHumanoid: true`, `summonerId: 0`,
    empty `gameName` and `nameVisibilityType: "VISIBLE"`; human players have `isHumanoid` false.
    We do not guess about HIDDEN players: they are not bots unless the client says so explicitly."""
    if p.get("isHumanoid") is True:
        return True
    hidden = (p.get("nameVisibilityType") or "VISIBLE").upper() == "HIDDEN"
    return not hidden and not p.get("summonerId") and not p.get("gameName")


# Modes without rune pages and spell choice (Arena: augments, fixed Flash; Swarm: PvE).
NO_LOADOUT_MODES = {"CHERRY", "STRAWBERRY"}
_mode_features = {"key": None, "value": None}


def mode_features(session):
    """Does this champ select have bans, runes and summoner spells?

    - Bans: if the client's action list has a ban action (none in blind pick, ARAM, custom...).
      `bans.numBans` is 0 in every mode, so it is unreliable.
    - Runes and spells: none in NO_LOADOUT_MODES; spells also none if the mode has no valid spell.
    Mode info is read once per session."""
    has_bans = any(a.get("type") == "ban" for group in session.get("actions", []) for a in group)
    key = (session.get("gameId"), session.get("queueId"))
    if _mode_features["key"] != key:
        mode, _ = current_map()
        loadout = mode.upper() not in NO_LOADOUT_MODES
        _mode_features.update(key=key, value={
            "hasRunes": loadout,
            "hasSpells": loadout and bool(spells_for_mode(mode)),
        })
    return {"hasBans": has_bans, **_mode_features["value"]}

def bench_state(session):
    """ARAM bench: champions nobody picked that can be swapped in.

    Recorded ARAM sessions (queue 450) have `benchEnabled: true` and
    `benchChampions: [{"championId", "isPriority"}]`. None if the bench is off.

    `owned`: False for a champion the player cannot play (the client shows it gray with a lock and takes a swap
    request for it with 204 without doing anything). True while the owned list is not known."""
    if not session.get("benchEnabled"):
        return None
    out = []
    playable = set(playable_champions(timeout=1)) if session.get("benchChampions") else set()
    for b in session.get("benchChampions") or []:
        cid = (b or {}).get("championId") or 0
        if isinstance(cid, int) and cid > 0:
            out.append({"championId": cid, "isPriority": bool(b.get("isPriority")),
                        "owned": not playable or cid in playable})
    return out


def rerolls_remaining(session):
    """Rerolls left; 0 if the client does not allow rerolling."""
    if not session.get("allowRerolling"):
        return 0
    n = session.get("rerollsRemaining") or 0
    return n if isinstance(n, int) and n > 0 else 0


def aram_subset(session, my_action):
    """New ARAM: the 2 or 3 champions offered to the player at the start of the pick.

    If the session has `allowSubsetChampionPicks: true` and our pick action is running, the offered champions
    are read with `GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list` (in the client
    `inventoryDraft.subsetChampionIds`). None once picked or if the list is empty."""
    if not session.get("allowSubsetChampionPicks"):
        return None
    if not my_action or my_action.get("type") != "pick" or my_action.get("intent"):
        return None
    ids = lcu.get("/lol-lobby-team-builder/champ-select/v1/subset-champion-list") or []
    ids = [i for i in ids if isinstance(i, int) and i > 0] if isinstance(ids, list) else []
    return ids or None


def bench_swap(champion_id):
    """Swaps your champion with one on the bench (ARAM).

    Sent to the client only while the bench is on, the champion is on the bench now and the player owns it."""
    s = champ_select_session()
    owned = {b["championId"]: b["owned"] for b in (bench_state(s) if s else None) or []}
    if champion_id not in owned:
        return 409, err("BENCH_CHAMPION_UNAVAILABLE", "This champion is not on the bench", championId=champion_id)
    if not owned[champion_id]:
        return 409, err("CHAMPION_NOT_OWNED", "You don't own this champion", championId=champion_id)
    return lcu.request("POST", f"/lol-champ-select/v1/session/bench/swap/{champion_id}")


def reroll():
    """Rerolls the champion (ARAM); only if the client allows it and rerolls are left."""
    s = champ_select_session()
    if not s or rerolls_remaining(s) <= 0:
        return 409, err("REROLL_NOT_ALLOWED", "No rerolls left")
    return lcu.request("POST", "/lol-champ-select/v1/session/my-selection/reroll")


def _normalized_session(s):
    """Session list/dict fields can come null (or broken) from the client; replace with empty values."""
    def players(v):
        return [p for p in v if isinstance(p, dict)] if isinstance(v, list) else []
    return {**s,
            "timer": s.get("timer") if isinstance(s.get("timer"), dict) else {},
            "actions": [[a for a in g if isinstance(a, dict)] for g in s.get("actions") or [] if isinstance(g, list)],
            "myTeam": players(s.get("myTeam")), "theirTeam": players(s.get("theirTeam"))}


# Arena (game mode CHERRY): the client's session lists every player of the match in `myTeam`. Who plays together is
# not in the session at all: the client's own champ select screen groups the cells by their number, two per team, or
# three in the queues below (its table GAME_MODES_WITH_SUBTEAMS, read 2026-12-26). A new trio queue must be added here.
ARENA_MODE = "CHERRY"
ARENA_TEAM_SIZE = 2
ARENA_TRIO_QUEUES = {1740, 1750, 1751, 1753, 1756, 1759, 1762, 1765}
_session_mode = {"key": None, "mode": None}


def session_mode(s):
    """Game mode of this champ select (CLASSIC, ARAM, CHERRY...), asked once per session."""
    key = (s.get("gameId"), s.get("queueId"))
    if _session_mode["key"] != key:
        _session_mode.update(key=key, mode=str(current_map()[0]).upper())
    return _session_mode["mode"]


def split_subteams(s):
    """In Arena, moves everyone who is not in the player's own team of two or three from `myTeam` to `theirTeam`, so
    that teammates, bans and hovers mean the same as in every other mode. Other modes: unchanged."""
    if session_mode(s) != ARENA_MODE:
        return s
    me = s.get("localPlayerCellId")
    if not isinstance(me, int) or me < 0:
        return s
    size = 3 if s.get("queueId") in ARENA_TRIO_QUEUES else ARENA_TEAM_SIZE
    everyone = sorted(s["myTeam"] + s["theirTeam"], key=lambda p: p.get("cellId") if isinstance(p.get("cellId"), int) else 0)
    mine = [p for p in everyone if isinstance(p.get("cellId"), int) and p["cellId"] // size == me // size]
    if not mine:
        return s
    return {**s, "myTeam": mine, "theirTeam": [p for p in everyone if p not in mine]}


def champ_select_session():
    """The champ select session with null or broken list fields replaced (see _normalized_session) and, in Arena,
    split into the player's own team and the others (see split_subteams); None outside champ select."""
    s = lcu.get("/lol-champ-select/v1/session")
    return split_subteams(_normalized_session(s)) if isinstance(s, dict) and s else None


def champ_select_state():
    s = champ_select_session()
    if not s:
        return None
    me = s.get("localPlayerCellId")
    timer = s["timer"]
    planning = timer.get("phase") == "PLANNING"

    my_action = None
    my_next_pick = None  # our pick action used in the planning (hover) phase
    bans = []
    acting = {}  # players whose turn it is: cellId -> "pick"/"ban"
    current_type = None  # type of the running action: "ban" / "pick" (none in planning)
    for group in s.get("actions", []):
        for a in group:
            # An empty ban (-1) is not a champion, skip it.
            if a.get("type") == "ban" and a.get("completed") and (a.get("championId") or 0) > 0:
                bans.append(a["championId"])
            if a.get("isInProgress") and not a.get("completed") and not planning:
                acting[a.get("actorCellId")] = a.get("type")
                if current_type is None and a.get("type") in ("ban", "pick"):
                    current_type = a.get("type")
            if a.get("actorCellId") != me or a.get("completed"):
                continue
            if a.get("type") == "pick" and my_next_pick is None:
                my_next_pick = a
            if a.get("isInProgress") and not planning:
                my_action = {
                    "id": a.get("id"),
                    "type": a.get("type"),
                    "championId": a.get("championId") or 0,
                    "intent": False,
                }

    mine_p = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    # On our pick turn, preselect the champion we hovered in planning.
    if my_action and my_action["type"] == "pick" and not my_action["championId"]:
        my_action["championId"] = mine_p.get("championPickIntent") or 0

    # Planning (hover) phase: nobody's turn yet, but writing a champion to our pick
    # action tells the team "I will play this".
    if planning and my_next_pick:
        my_action = {
            "id": my_next_pick.get("id"),
            "type": "pick",
            "championId": my_next_pick.get("championId") or mine_p.get("championPickIntent") or 0,
            "intent": True,
        }

    # Swap/trade requests: for each teammate {type: {id, state}}
    swaps = {}
    for field, kind in SWAP_FIELDS.items():
        for x in s.get(field) or []:
            swaps.setdefault(x.get("cellId"), {})[kind] = {"id": x.get("id"), "state": x.get("state")}

    def player(p):
        locked = p.get("championId") or 0
        return {
            "cellId": p.get("cellId"),
            "swaps": {} if p.get("cellId") == me else swaps.get(p.get("cellId"), {}),
            "championId": locked or p.get("championPickIntent") or 0,
            "locked": bool(locked),           # locked, or only hovered
            "acting": acting.get(p.get("cellId")),  # is it their turn now
            "position": (p.get("assignedPosition") or "").upper(),
            "isMe": p.get("cellId") == me,
            "name": visible_name(p),
            "bot": is_bot(p),
            "spells": [p.get("spell1Id") or 0, p.get("spell2Id") or 0],
        }

    def enemy(p):
        locked = p.get("championId") or 0
        return {
            # Riot normally does not send enemy hovers; if it does, we show them.
            "championId": locked or p.get("championPickIntent") or 0,
            "locked": bool(locked),
            "acting": acting.get(p.get("cellId")),
            "position": (p.get("assignedPosition") or "").upper(),
            # Name only if the client shows it (hidden stays hidden); else the app shows "Bot" / "Enemy N".
            "name": visible_name(p),
            "bot": is_bot(p),
        }

    mine = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    allowed = None
    source = None
    if my_action:
        kind = "pickable" if my_action["type"] == "pick" else "bannable"
        # At ban start the client may send only [-1] ("no ban"); drop invalid ids.
        allowed = [i for i in (lcu.get(f"/lol-champ-select/v1/{kind}-champion-ids") or []) if isinstance(i, int) and i > 0]
        source = "client"
        if not allowed:
            taken = set(bans) | {p.get("championId") for p in s.get("myTeam", []) + s.get("theirTeam", []) if p.get("championId")}
            allowed = fallback_allowed(my_action["type"], taken)
            source = "fallback"

    subset = aram_subset(s, my_action)
    record_snapshot(s, {"myAction": my_action, "allowedCount": len(allowed or []), "allowedSource": source,
                        "subset": subset})

    record_bans(s)  # split by team: shown in the analysis once the game starts
    qid = s.get("queueId")
    qname, qcode, qparams = queue_label(qid) if qid and qid > 0 else ("", None, None)

    return {
        "myAction": my_action,
        "allowed": allowed,
        "myTeam": [player(p) for p in s.get("myTeam", [])],
        "theirTeam": [enemy(p) for p in s.get("theirTeam", [])],
        "bans": bans,
        "myChampionId": mine.get("championId") or mine.get("championPickIntent") or 0,
        "myPosition": (mine.get("assignedPosition") or "").upper(),
        "spells": [mine.get("spell1Id") or 0, mine.get("spell2Id") or 0],
        "skinId": mine.get("selectedSkinId") or 0,
        # A skin can be chosen once the champion is locked
        "skinSelectable": bool(s.get("allowSkinSelection", True)) and bool(mine.get("championId")),
        "timerPhase": timer.get("phase", ""),
        # Type of the running actions ("ban" / "pick"); None in planning and finalization.
        "currentActionType": current_type,
        # Does the client show the "Quit" button (yes in custom games, no in matchmade games)
        "canQuit": bool(s.get("showQuitButton")),
        "timeLeft": time_left(timer),
        # Total phase time (for the shrinking bar on the phone)
        "timeTotal": time_total(timer),
        # Team 1 = blue (starts bottom left), 2 = red (starts top right)
        "side": "red" if mine.get("team") == 2 else "blue",
        **mode_features(s),
        "queueName": qname,
        "queueNameCode": qcode,              # set if the name is made by this server (e.g. custom_draft), else None
        "queueNameParams": qparams,
        "bansMine": [cid for cid in _last_bans["mine"]],
        "bansTheirs": [cid for cid in _last_bans["theirs"]],
        # ARAM: champions nobody picked ("Available champions"); None without a bench
        "bench": bench_state(s),
        # ARAM: the 2 or 3 champions offered at pick start (while picking); else None
        "subset": subset,
        # Rerolls left (0 if the client does not allow it)
        "rerollsRemaining": rerolls_remaining(s),
    }


_loading_since = None  # when the loading screen started (on entering the game phase)
_game_loaded = False   # game start seen once in this match: no more event list requests
# Once the game runs, its clock is read from the live data service only this often; in between it is counted on from
# the last read (the phone counts the game time itself, it only needs a starting point).
GAME_TIME_REFRESH = 30.0  # s
_game_clock = {"time": None, "at": 0.0}
_game_id = None  # the match the values above belong to (gameflow session gameId)
# One thread at a time reads and changes the four values above. State builds run in several threads (held phone
# requests, auto mode, the analysis loop) and can disagree about the phase for a moment when a match starts or ends:
# without the lock, one build's reset (not in a game) could land between another's "the timer is set" and its use of
# the timer, and that /api/state answered 500 (found by a stress run, 2026-12-25). Reentrant: game_status resets.
_game_lock = threading.RLock()


def _live_json(path):
    return LIVE_CLIENT.get(path, timeout=1)


def reset_loading_timer():
    """Resets the timer for the next loading screen after leaving the game phase."""
    global _loading_since, _game_loaded, _game_id
    with _game_lock:
        if _loading_since is not None or _game_loaded:
            LIVE_CLIENT.close()  # the match is over: do not keep a connection to its service
        _loading_since = None
        _game_loaded = False
        _game_clock.update(time=None, at=0.0)
        _game_id = None


def game_started(events, game_time):
    """Has the game really started? The live data service (2999) also answers on the loading screen;
    the real sign is the "GameStart" event after loading. If the events cannot be read, game time is used."""
    if any(isinstance(e, dict) and e.get("EventName") == "GameStart" for e in events or []):
        return True
    return game_time >= 2


def current_game_mode(session=None):
    """Mode of the game being played/set up (e.g. "CLASSIC", "TFT"); "" if unknown. [session]: an already read
    gameflow session."""
    gs = session if session is not None else (lcu.get("/lol-gameflow/v1/session") or {})
    q = (gs.get("gameData") or {}).get("queue") or {}
    return str(q.get("gameMode") or (gs.get("map") or {}).get("gameMode") or "")


def game_status(game_id=None):
    """Loading screen or game? [game_id]: the gameflow session's match id.

    A new match id starts over: the loading timer, the clock and the kept connection to the live data service. The
    state is rebuilt out of the game only when something asks for it, so without this a match right after another
    could inherit the old loading timer; and a game process left running from an earlier match (seen 2026-12-18: a
    game that never rendered kept going for two hours) answered on the kept connection with its own clock.

    Note: no local source gives the loading percentage (Riot does not share it); instead
    the time spent on the loading screen (`loadingSeconds`) is sent."""
    with _game_lock:
        return _game_status(game_id)


def _game_status(game_id):
    global _loading_since, _game_loaded, _game_id
    if game_id and game_id != _game_id:
        if _game_id is not None:
            reset_loading_timer()
        _game_id = game_id
    now = time.time()
    if _loading_since is None:
        _loading_since = now
    if _game_loaded and _game_clock["time"] is not None and 0 <= now - _game_clock["at"] < GAME_TIME_REFRESH:
        return {"loaded": True, "gameTime": int(_game_clock["time"] + now - _game_clock["at"])}
    game_time, events = 0.0, None
    try:
        game_time = float(_live_json("gamestats").get("gameTime") or 0)
        # The event list carries everything since match start and grows; it is needed only for "has it started".
        # Once start is seen it is not requested again until the match ends.
        if not _game_loaded:
            events = (_live_json("eventdata") or {}).get("Events") or []
            events = events if isinstance(events, list) else []
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        pass
    if _game_loaded and game_time <= 0:
        # The game service no longer answers (match ending): "loading" is returned, as before.
        return {"loaded": False, "loadingSeconds": int(now - _loading_since)}
    if _game_loaded or game_started(events, game_time):
        _game_loaded = True
        _game_clock.update(time=game_time, at=now)
        return {"loaded": True, "gameTime": int(game_time)}
    return {"loaded": False, "loadingSeconds": int(now - _loading_since)}


# Oldest phone app this desktop works with. When an older one connects, the app (in versions that know this field)
# shows an "Update required" screen. Raise it BY HAND when a release breaks old apps (e.g. "1.7.0"); leave it
# alone otherwise. 1.7.0 is on the App Store (2026-12-19); apps before 1.7.0 do not read this field and are not
# blocked by it.
MIN_APP_VERSION = "1.7.0"


def server_version():
    """Server version (same number as the desktop app); shown in Profile > App > Version."""
    try:
        from kumanda_desktop import __version__  # imports only the standard library
        return __version__
    except Exception:
        return ""


def client_locale():
    """The client's locale (e.g. "tr_TR"). Fetched once per client and kept."""
    return static_data("locale", lambda: (lcu.get("/riotclient/region-locale") or {}).get("locale") or None)


BOT_DIFFICULTIES = ("RSINTRO", "RSBEGINNER", "RSINTERMEDIATE")


def available_bots():
    """Bot champions and difficulties that can be added in a custom game."""
    return [{"id": b["id"], "difficulties": b.get("botDifficulties") or []}
            for b in lcu.get("/lol-lobby/v2/lobby/custom/available-bots") or [] if b.get("active")]


BOT_LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]


def _default_bot_position(taken):
    """First free role in the team for a bot without one; Middle if all are taken.
    The client rejects an empty role (400 BAD_JSON_FORMAT)."""
    return next((lane for lane in BOT_LANES if lane not in taken), "MIDDLE")


def _team_bot_positions(team, exclude_uuid=""):
    """Roles of the bots in that team in a custom game."""
    gc = (lcu.get("/lol-lobby/v2/lobby") or {}).get("gameConfig") or {}
    return {(m.get("botPosition") or "").upper() for m in gc.get(f"customTeam{team}") or []
            if m.get("isBot") and m.get("botUuid") != exclude_uuid}


def _bot_params(a):
    diff = a.get("difficulty") or "RSINTERMEDIATE"
    team = str(a.get("team") or "100")
    if diff not in BOT_DIFFICULTIES or team not in ("100", "200"):
        raise BadInput("invalid bot settings")
    position = str(a.get("position") or "").upper()
    if position not in BOT_LANES:
        position = _default_bot_position(_team_bot_positions(team, a.get("botUuid") or ""))
    # The client's LolLobbyLobbyBotParams shape; the role cannot be empty
    return {"championId": _int_arg(a, "championId"), "botDifficulty": diff, "teamId": team,
            "position": position, "botUuid": a.get("botUuid") or ""}


def bot_add(a):
    return lcu.request("POST", "/lol-lobby/v1/lobby/custom/bots", _bot_params(a))


def _required_id(a, key):
    """Required id field (text or number) -> text. BadInput (400) if missing, empty or another type."""
    v = a.get(key)
    if isinstance(v, bool) or not isinstance(v, (str, int)) or str(v) == "":
        raise BadInput(f"invalid {key}")
    return str(v)


def bot_remove(a):
    uuid, team = quote(_required_id(a, "botUuid"), safe=""), str(a.get("team") or "100")
    if team not in ("100", "200"):
        raise BadInput("invalid team")
    name = quote(str(a.get("internalName") or ""), safe="")
    # Bots have an empty summonerInternalName; try the paths the client accepts in turn
    status, data = 404, None
    for n in dict.fromkeys([name, "bot", uuid]):
        status, data = lcu.request("DELETE", f"/lol-lobby/v1/lobby/custom/bots/{n}/{uuid}/{team}")
        if 200 <= status < 300:
            break
    return status, data


def bot_update(a):
    """Changes difficulty/champion: the client's update path first, else remove + add again."""
    uuid = quote(_required_id(a, "botUuid"), safe="")
    name = quote(str(a.get("internalName") or ""), safe="")
    params = _bot_params(a)
    for n in dict.fromkeys([name, "bot", uuid]):
        status, data = lcu.request("POST", f"/lol-lobby/v1/lobby/custom/bots/{n}/{uuid}", params)
        if 200 <= status < 300:
            return status, data
    status, data = bot_remove(a)
    if not 200 <= status < 300:
        return status, data
    return bot_add({**a, "botUuid": ""})


def not_ready_restriction(lb, phase):
    """Players not back in the lobby yet (e.g. a friend still on the post-game screen).

    The client shows them as `ready: false` but not in the restriction list; queueing then fails
    with INVALID_PLAYER. We report it as a synthetic restriction so the button is disabled.
    Only in the Lobby phase and while we are ready (in queue everyone looks `ready: false`).
    """
    if phase != "Lobby" or not (lb.get("localMember") or {}).get("ready"):
        return []
    waiting = [m.get("puuid") or "" for m in lb.get("members") or [] if not m.get("isBot") and not m.get("ready")]
    return [{"code": "PlayersNotReady", "puuids": waiting, "args": {}}] if waiting else []


# The client's leaver-buster warnings must be acknowledged in a window on the PC (some make you type "I agree").
# We do not acknowledge them from the phone; we only show "a warning is waiting on the PC".
LEAVER_WARNINGS = ("TaintedWarning", "PunishmentIncurred", "PunishedGamesRemaining", "PreLockoutWarning",
                   "OnLockoutWarning", "RankedRestrictedGames")


def penalty_state(members=None):
    """Queue penalties: queue lockout (dodge/leaver), low priority queue, ranked restriction, pending warnings,
    account ban. None if there are none.

    Sources: /lol-lobby/v2/lobby/matchmaking/search-state (errors + lowPriorityData; filled on a queue attempt),
    /lol-leaver-buster/v1/notifications, /lol-leaver-buster/v1/ranked-restriction, /lol-player-behavior/v1/ban.
    """
    out = {}
    me = lcu.get("/lol-summoner/v1/current-summoner") or {}
    my_sid = me.get("summonerId")
    names = {m.get("summonerId"): m.get("name") for m in members or [] if m.get("summonerId")}

    def who(sid):
        return {"mine": bool(sid) and sid == my_sid, "name": "" if sid == my_sid else (names.get(sid) or "")}

    ss = lcu.get("/lol-lobby/v2/lobby/matchmaking/search-state") or {}
    errors = [e for e in ss.get("errors") or [] if (e.get("penaltyTimeRemaining") or 0) > 0]
    if errors:
        e = max(errors, key=lambda e: e.get("penaltyTimeRemaining") or 0)
        out["queueLockout"] = {"seconds": int(round(e["penaltyTimeRemaining"])), "reason": e.get("errorType") or "",
                               **who(e.get("penalizedSummonerId"))}
    lp = ss.get("lowPriorityData") or {}
    if (lp.get("penaltyTimeRemaining") or 0) > 0:
        ids = lp.get("penalizedSummonerIds") or []
        out["lowPriority"] = {"seconds": int(round(lp["penaltyTimeRemaining"])),
                              "total": int(round(lp.get("penaltyTime") or 0)), "reason": lp.get("reason") or "",
                              "mine": my_sid in ids, "names": [names[i] for i in ids if i in names and i != my_sid]}
    rr = lcu.get("/lol-leaver-buster/v1/ranked-restriction") or {}
    if (rr.get("punishedGamesRemaining") or 0) > 0:
        out["rankedRestriction"] = {"games": int(rr["punishedGamesRemaining"])}
    notes = [n for n in lcu.get("/lol-leaver-buster/v1/notifications") or [] if n.get("type") in LEAVER_WARNINGS]
    if notes:
        out["warnings"] = [{"type": n.get("type"), "games": n.get("punishedGamesRemaining") or 0} for n in notes]
    ban = lcu.get("/lol-player-behavior/v1/ban") or {}
    if ban.get("isPermaBan") or (ban.get("timeUntilBanExpires") or 0) > 0:
        out["ban"] = {"permanent": bool(ban.get("isPermaBan")),
                      "seconds": int((ban.get("timeUntilBanExpires") or 0) / 1000), "reason": ban.get("reason") or ""}
    return out or None


def lobby_members(lb, gc, is_custom):
    """Lobby members: name, profile icon, roles. Custom games have two teams (100/200), bots included."""
    me = (lb.get("localMember") or {}).get("puuid")
    if is_custom and (gc.get("customTeam100") or gc.get("customTeam200")):
        src = [(m, 100) for m in gc.get("customTeam100") or []] + [(m, 200) for m in gc.get("customTeam200") or []]
    else:
        src = [(m, None) for m in lb.get("members") or []]
    out = []
    for m, team in src:
        bot = bool(m.get("isBot"))
        champ = m.get("botChampionId") or 0
        out.append({
            "name": (champ_name_of(champ) if champ else "Bot") if bot else member_name(m),
            "icon": m.get("summonerIconId") or 0,
            "bot": bot,
            "champion": champ,
            "team": team,
            "puuid": m.get("puuid") or "",
            "summonerId": m.get("summonerId") or 0,
            "botUuid": m.get("botUuid") or m.get("botId") or "",
            "internalName": m.get("summonerInternalName") or "",
            "difficulty": m.get("botDifficulty") if bot else "",
            "botPosition": m.get("botPosition") or "",
            "isMe": bool(me) and m.get("puuid") == me,
            "isLeader": bool(m.get("isLeader")),
            # Can invite to the lobby (the leader can toggle it: member_invite)
            "canInvite": bool(m.get("isLeader") or m.get("allowedInviteOthers")),
            "pos1": m.get("firstPositionPreference") or "",
            "pos2": m.get("secondPositionPreference") or "",
        })
    return out


def _disconnected_state():
    difflog.note_phase(None)
    st = {"connected": False}
    # If League was launched from the phone: Riot Client starting / waiting for sign-in / League starting.
    stage = LAUNCHER.stage()
    if stage:
        st["launch"] = {"stage": stage}
    return st


def build_state():
    try:
        phase = difflog.note_phase(lcu.get("/lol-gameflow/v1/gameflow-phase"))
    except LCUOffline:
        return _disconnected_state()
    try:
        return _build_connected_state(phase)
    except LCUOffline:
        # The client closed while the state was being read: the same answer as a closed client (not a 503).
        return _disconnected_state()


def _build_connected_state(phase):
    LAUNCHER.reset_stage()
    st = {"connected": True, "phase": phase or "None",
          "locale": client_locale(),
          "autopilot": {"enabled": _auto.get("enabled"), "last": _auto_events[0] if _auto_events else None,
                        "firstPicks": autopilot.first_picks(_auto)}}

    me = lcu.get("/lol-summoner/v1/current-summoner") or {}
    st["summoner"] = {
        "name": me.get("gameName") or me.get("displayName") or "",
        "tag": me.get("tagLine") or "",
        "icon": me.get("profileIconId") or 0,
    }
    try:
        st["social"] = social_summary()
    except LCUOffline:
        raise
    except Exception:
        st["social"] = {"unread": 0, "invites": []}

    if phase in ("Lobby", "Matchmaking", "ReadyCheck"):
        lb = lcu.get("/lol-lobby/v2/lobby")
        if lb:
            gc = lb.get("gameConfig") or {}
            lm = lb.get("localMember") or {}
            is_custom = bool(gc.get("isCustom"))
            if is_custom:
                (qname, qcode), qparams = custom_label(gc), None
            else:
                qname, qcode, qparams = queue_label(gc.get("queueId"))
            st["lobby"] = {
                "queueId": gc.get("queueId"),
                "queueName": qname,
                "queueNameCode": qcode,      # set if the name is made by this server (e.g. custom_sr), else None
                "queueNameParams": qparams,
                "isCustom": is_custom,
                # Pick type in custom games and the types it can change to (the leader can change it)
                "pickType": custom_pick_type(gc) if is_custom else None,
                "tft": is_tft_mode(gc.get("gameMode")),  # TFT: no role or champion select, lobby of 8
                "pickTypes": CUSTOM_PRESETS[custom_preset_of(gc)]["pickTypes"] if custom_preset_of(gc) else [],
                "showPositions": bool(gc.get("showPositionSelector")),  # the client can enable it in custom games too
                # Swiftplay: two slots (role + champion) instead of role preferences; pickable champions included
                "quickPlay": bool(gc.get("showQuickPlaySlotSelection")),
                "pos1": lm.get("firstPositionPreference") or "",
                "pos2": lm.get("secondPositionPreference") or "",
                "isLeader": True if lm.get("isLeader") is None else bool(lm.get("isLeader")),
                # This server knows the member commands (member_kick / member_promote / member_invite)
                "memberActions": True,
                # Knows the custom game switch team command (custom_switch_team)
                "switchTeam": True,
                "maxSize": gc.get("maxLobbySize") or 5,
                "chatId": lb.get("multiUserChatId") or "",  # id of the lobby chat room
                # Conditions blocking queueing (e.g. same primary role). canStartActivity may stay True even then.
                "restrictions": [{"code": r.get("restrictionCode") or "", "puuids": r.get("puuids") or [],
                                  "args": r.get("restrictionArgs") or {}} for r in lb.get("restrictions") or []]
                                + not_ready_restriction(lb, phase),
                # The client gives roles in upper case here (MIDDLE); empty means unselected
                "members": lobby_members(lb, gc, is_custom),
                "maxTeam": gc.get("maxTeamSize") or 5,
            }
            if st["lobby"]["quickPlay"]:
                st["lobby"]["slots"] = [{**{k: v for k, v in sl.items() if k != "perks"}, **quickplay_rune(sl["perks"])}
                                        for sl in quickplay_slots(lm.get("playerSlots") or lcu.get(QP_SLOTS_PATH))]
                st["lobby"]["slotChampions"] = playable_champions()
                # Scarce (priority) roles: in Swiftplay one of the picks must be one of these
                # (QPPlayerScarcePositionCoverageRestriction).
                st["lobby"]["scarcePositions"] = [p for p in lb.get("scarcePositions") or [] if p in QP_ROLES]

    if phase == "Matchmaking":
        sr = lcu.get("/lol-matchmaking/v1/search") or {}
        st["search"] = {
            "timeInQueue": int(sr.get("timeInQueue") or 0),
            "estimate": int(sr.get("estimatedQueueTime") or 0),
        }

    if phase in ("None", "Lobby", "Matchmaking"):
        pen = penalty_state((st.get("lobby") or {}).get("members"))
        if pen:
            st["penalty"] = pen

    if phase == "ReadyCheck":
        rc = lcu.get("/lol-matchmaking/v1/ready-check") or {}
        st["readyCheck"] = {
            "response": rc.get("playerResponse") or "None",
            "timer": int(rc.get("timer") or 0),
        }

    if phase == "ChampSelect":
        st["champSelect"] = champ_select_state()

    if phase in ("GameStart", "InProgress", "Reconnect"):
        session = lcu.get("/lol-gameflow/v1/session") or {}
        st["game"] = game_status((session.get("gameData") or {}).get("gameId"))
        st["game"]["tft"] = is_tft_mode(current_game_mode(session))
    else:
        reset_loading_timer()

    return st


# ---------------------------------------------------------------------------
# Commands from the phone
# ---------------------------------------------------------------------------
POSITIONS = {"TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY", "FILL", "UNSELECTED"}

# Swiftplay lobby: two "slots" instead of role preferences; each slot is a role + the champion to play
# in it. The client puts its own recommended runes and spells into each slot; so do we.
QP_SLOTS_PATH = "/lol-lobby/v1/lobby/members/localMember/player-slots"
QP_ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
QP_SPELLS = {"TOP": (12, 4), "JUNGLE": (11, 4), "MIDDLE": (14, 4), "BOTTOM": (7, 4), "UTILITY": (14, 4)}
QP_SLOT_COUNT = 2


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def quickplay_slots(raw):
    """Client slot list -> [{position, championId, skinId, spell1, spell2}] (always 2 slots)."""
    out = []
    for sl in (raw if isinstance(raw, list) else [])[:QP_SLOT_COUNT]:
        sl = sl if isinstance(sl, dict) else {}
        pos = str(sl.get("positionPreference") or "").upper()
        out.append({"position": pos if pos in QP_ROLES else "", "championId": max(0, _int(sl.get("championId"))),
                    "skinId": max(0, _int(sl.get("skinId"))), "spell1": max(0, _int(sl.get("spell1"))),
                    "spell2": max(0, _int(sl.get("spell2"))), "perks": str(sl.get("perks") or "")})
    while len(out) < QP_SLOT_COUNT:
        out.append({"position": "", "championId": 0, "skinId": 0, "spell1": 0, "spell2": 0, "perks": ""})
    return out


def quickplay_rune(perks):
    """Slot runes (client text format) -> keystone and secondary tree icons for the card."""
    try:
        p = json.loads(perks) if perks else {}
    except ValueError:
        p = {}
    p = p if isinstance(p, dict) else {}
    ids = p.get("perkIds") if isinstance(p.get("perkIds"), list) else []
    info = perk_info() if ids or p.get("perkSubStyle") else {}
    key, sub = (ids[0] if ids else 0), p.get("perkSubStyle") or 0
    return {"keystone": (info.get(key) or {}).get("name", ""), "keystoneIcon": (info.get(key) or {}).get("icon", ""),
            "secondaryIcon": (info.get(sub) or {}).get("icon", "")}


_qp_owned = {"at": 0.0, "ids": []}


def playable_champions(timeout=5):
    """Champions the player can play: owned, free rotation and rentals (30 s cache; the last list stays if the client
    does not answer)."""
    now = time.time()
    if now - _qp_owned["at"] > 30 or not _qp_owned["ids"]:
        ids = []
        for c in lcu.get("/lol-champions/v1/owned-champions-minimal", timeout=timeout) or []:
            own = c.get("ownership") or {}
            if (own.get("owned") or c.get("freeToPlay") or (own.get("rental") or {}).get("rented")) and _int(c.get("id")) > 0:
                ids.append(_int(c.get("id")))
        if ids:
            _qp_owned.update(at=now, ids=sorted(set(ids)))
    return list(_qp_owned["ids"])


def _qp_spells(slot, pos):
    """Spells on role change: role default if empty; Smite added for jungle, removed when leaving jungle."""
    s1, s2 = slot["spell1"], slot["spell2"]
    if not s1 or not s2 or s1 == s2:
        return QP_SPELLS[pos]
    has_smite = autopilot.SMITE in (s1, s2)
    if pos == "JUNGLE" and not has_smite:
        return QP_SPELLS["JUNGLE"]
    if pos != "JUNGLE" and has_smite:
        return QP_SPELLS[pos]
    return s1, s2


def _qp_perks(cid, pos):
    """Runes the client recommends for this champion + role (in the client's own slot format, text)."""
    if not cid or not pos:
        return ""
    perks = lcu.get(f"/lol-perks/v1/quick-play-selections/champion/{cid}/position/{pos}")
    return perks if isinstance(perks, str) else ""


def set_quickplay_slot(a):
    """Changes a Swiftplay slot: `index` (0/1), `position`, `championId`, `runes` ("recommended", a rune page
    id or {perkIds, primaryStyleId, subStyleId}) and/or `spells` ([spell1, spell2]).

    If the other slot has the same role the two slots swap roles (as the client does); the same champion
    cannot be in both slots. A changed slot gets the client's recommended runes and role-fitting spells."""
    index = a.get("index")
    if index is None:
        raise BadInput("missing index")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < QP_SLOT_COUNT:
        return 400, err("INVALID_SLOT", "Invalid slot")
    pos = a.get("position")
    cid = a.get("championId")
    runes = a.get("runes")
    spells = a.get("spells")
    if pos is None and cid is None and runes is None and spells is None:
        return 400, err("BAD_REQUEST", "Role, champion, runes or spells required")
    if isinstance(runes, dict):
        ids, ps, ss = runes.get("perkIds"), runes.get("primaryStyleId"), runes.get("subStyleId")
        if not (isinstance(ids, list) and 1 <= len(ids) <= 12 and all(isinstance(x, int) and not isinstance(x, bool) for x in ids)
                and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in (ps, ss))):
            return 400, err("INVALID_RUNES", "Invalid runes")
    elif runes is not None and runes != "recommended" and (isinstance(runes, bool) or not isinstance(runes, int)):
        return 400, err("INVALID_RUNES", "Invalid rune page")
    if spells is not None and not (isinstance(spells, list) and len(spells) == 2
                                   and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in spells)
                                   and spells[0] != spells[1]):
        return 400, err("INVALID_SPELLS", "Invalid spells")
    if pos is not None and pos not in QP_ROLES:
        return 400, err("INVALID_POSITION", "Invalid role")
    if cid is not None and (isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0):
        return 400, err("INVALID_CHAMPION", "Invalid champion")
    slots = quickplay_slots(lcu.get(QP_SLOTS_PATH))
    me, other = slots[index], slots[1 - index]
    changed = set()
    if pos is not None and pos != me["position"]:
        if other["position"] == pos:
            other["position"] = me["position"]
            changed.add(1 - index)
        me["position"] = pos
        changed.add(index)
    if cid is not None and cid != me["championId"]:
        if cid == other["championId"]:
            return 400, err("SLOT_CHAMPION_TAKEN", "This champion is in the other slot")
        if cid not in playable_champions():
            return 400, err("CHAMPION_NOT_OWNED", "You do not own this champion")
        me["championId"], me["skinId"] = cid, cid * 1000
        changed.add(index)
    for i in changed:
        sl = slots[i]
        if sl["position"]:
            sl["spell1"], sl["spell2"] = _qp_spells(sl, sl["position"])
        sl["perks"] = _qp_perks(sl["championId"], sl["position"])
    # The player's own rune page / spells (applied after the champion and role change)
    if runes == "recommended":
        me["perks"] = _qp_perks(me["championId"], me["position"])
    elif isinstance(runes, dict):  # one of the recommended pages or edited runes
        me["perks"] = json.dumps({"perkIds": runes["perkIds"], "perkStyle": runes["primaryStyleId"],
                                  "perkSubStyle": runes["subStyleId"]}, separators=(",", ":"))
    elif runes is not None:
        page = next((p for p in lcu.get("/lol-perks/v1/pages") or [] if p.get("id") == runes), None)
        if not page or not page.get("selectedPerkIds"):
            return 404, err("RUNE_PAGE_NOT_FOUND", "Rune page not found")
        me["perks"] = json.dumps({"perkIds": page["selectedPerkIds"], "perkStyle": page.get("primaryStyleId"),
                                  "perkSubStyle": page.get("subStyleId")}, separators=(",", ":"))
    if spells is not None:
        me["spell1"], me["spell2"] = spells
    body = [{"championId": sl["championId"], "skinId": sl["skinId"], "positionPreference": sl["position"] or "UNSELECTED",
             "perks": sl["perks"], "spell1": sl["spell1"], "spell2": sl["spell2"]} for sl in slots]
    return lcu.request("PUT", QP_SLOTS_PATH, body)



def quit_champ_select():
    """Cancels champ select in a custom game; everyone returns to the lobby.

    Allowed only if the client shows the "Quit" button (`showQuitButton`): in a matchmade game
    leaving champ select is a dodge, which we do not do."""
    s = lcu.get("/lol-champ-select/v1/session")
    if not s or not s.get("showQuitButton"):
        return 409, err("QUIT_NOT_ALLOWED", "Cannot quit this champ select")
    return lcu.request("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select")


def create_custom_lobby(p, pick="blind"):
    return lcu.request("POST", "/lol-lobby/v2/lobby", {
        "isCustom": True,
        "queueId": PICK_QUEUES.get(p["key"], {}).get(pick, p["queueId"]),
        "customGameLobby": {
            "lobbyName": f"League Remote {secrets.randbelow(9000) + 1000}",
            "lobbyPassword": secrets.token_urlsafe(6),  # keep strangers out
            "configuration": {
                "gameMode": p["gameMode"],
                "mapId": p["mapId"],
                "teamSize": p["teamSize"],
                "mutators": {"id": PICK_TYPES.get(pick, PICK_TYPES["blind"])},
                "spectatorPolicy": "NotAllowed",
                "gameMutator": "",
                "gameServerRegion": "",
            },
        },
    })


CUSTOM_START_WAIT = 3.0  # s: how long to wait for the phase to leave Lobby after starting a custom game


def start_custom():
    """Starts a custom game.

    The client may accept the request with 2xx and not start (e.g. tournament draft with an empty enemy team):
    the phase stays Lobby and the phone would wait thinking it started. If the phase does not change soon, an
    error is returned. If the phase cannot be read (client not answering) no verdict; the reply is passed on."""
    with EventWaiter(("/lol-gameflow/v1/gameflow-phase",)) as w:
        status, data = lcu.request("POST", "/lol-lobby/v1/lobby/custom/start-champ-select")
        if status >= 400:
            return status, data
        stuck = isinstance(data, dict) and data.get("success") is False
        deadline = time.monotonic() + CUSTOM_START_WAIT
        while not stuck:
            phase = lcu.get("/lol-gameflow/v1/gameflow-phase")
            if phase != "Lobby":
                return status, data  # started (or the phase could not be read)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stuck = True
                break
            w.wait(remaining, fallback=0.25)  # the phase event; without the stream the old 0.25 s polling
    return 409, err("CUSTOM_START_FAILED", "The client did not start the game. Check that both teams are ready.")


def change_pick_type(pick):
    """Changes a custom lobby's pick type: the client does not change it in an existing lobby, so the lobby is
    reopened with the same mode and the bots are added back. Other players leave (the phone warns first)."""
    lb = lcu.get("/lol-lobby/v2/lobby") or {}
    gc = lb.get("gameConfig") or {}
    key = custom_preset_of(gc)
    if not key:
        return 409, err("NOT_CUSTOM_LOBBY", "You are not in a custom game lobby")
    if not (lb.get("localMember") or {}).get("isLeader"):
        return 403, err("NOT_LEADER", "Only the lobby leader can change it")
    preset = CUSTOM_PRESETS[key]
    if pick not in preset["pickTypes"]:
        return 400, err("UNKNOWN_PICK_TYPE", "This mode has no such pick type")
    old = custom_pick_type(gc) or "blind"
    if pick == old:
        return 200, {"botsMissing": 0}
    bots = [(m, team) for team in ("100", "200") for m in gc.get(f"customTeam{team}") or [] if m.get("isBot")]
    status, data = lcu.request("DELETE", "/lol-lobby/v2/lobby")
    if status >= 400:
        return status, data
    status, data = create_custom_lobby(preset, pick)
    if status >= 400:
        create_custom_lobby(preset, old)  # do not end up without a lobby
        return status, data
    missing = 0
    for m, team in bots:
        position = (m.get("botPosition") or "").upper()
        params = {"championId": m.get("botChampionId") or 0, "botDifficulty": m.get("botDifficulty") or "RSINTERMEDIATE",
                  "teamId": team, "position": position if position in BOT_LANES else "MIDDLE", "botUuid": ""}
        if lcu.request("POST", "/lol-lobby/v1/lobby/custom/bots", params)[0] >= 400:
            missing += 1
    return 200, {"botsMissing": missing}


def custom_switch_team():
    """Moves yourself to the other team in a custom game (the client switches one way: 100 <-> 200)."""
    lb = lcu.get("/lol-lobby/v2/lobby")
    if not lb:
        return 409, err("NOT_IN_LOBBY", "You are not in a lobby")
    gc = lb.get("gameConfig") or {}
    if not gc.get("isCustom"):
        return 409, err("NOT_CUSTOM_LOBBY", "You are not in a custom game lobby")
    lm = lb.get("localMember") or {}
    teams = {t: [m for m in gc.get(f"customTeam{t}") or [] if isinstance(m, dict)] for t in (100, 200)}

    def is_me(m):
        return (lm.get("puuid") and m.get("puuid") == lm.get("puuid")) or \
            (lm.get("summonerId") and m.get("summonerId") == lm.get("summonerId"))

    size = gc.get("maxTeamSize") or 5
    mine = next((t for t, ms in teams.items() if any(is_me(m) for m in ms)), None)
    if mine is not None:
        target = 200 if mine == 100 else 100
    else:  # spectator or team unknown: join the first team with room
        target = next((t for t in (100, 200) if len(teams[t]) < size), 100)
    if len(teams[target]) >= size:
        return 409, err("TEAM_FULL", "The other team is full", team=target)
    # The client's own "Join team" button sends the target team by name: TEAM1 (blue) / TEAM2 (red).
    return lcu.request("POST", f"/lol-lobby/v2/lobby/team/TEAM{1 if target == 100 else 2}")


def invite(summoner_id):
    """Invites to the lobby. The client returns an unauthorized or failed invite as 200 with state "Error";
    so we check permission first, then the invite state in the reply."""
    lb = lcu.get("/lol-lobby/v2/lobby")
    if isinstance(lb, dict):
        lm = lb.get("localMember") or {}
        if lm and not (lm.get("isLeader") or lm.get("allowedInviteOthers")):
            return 403, err("NO_INVITE_PERMISSION", "You are not allowed to invite")
    status, data = lcu.request("POST", "/lol-lobby/v2/lobby/invitations", [{"toSummonerId": summoner_id}])
    if status < 400 and isinstance(data, list):
        mine = [i for i in data if isinstance(i, dict) and i.get("toSummonerId") == summoner_id] or data
        if any(isinstance(i, dict) and i.get("state") == "Error" for i in mine):
            return 409, err("INVITE_FAILED", "Could not send the invite")
    return status, data


MEMBER_OPS = {"member_kick": "kick", "member_promote": "promote"}


def lobby_member_action(a):
    """The leader kicks another lobby player, gives them the lead, or grants/revokes their invite permission."""
    sid = _int_arg(a, "summonerId")
    if a["type"] == "member_invite":
        op = {"grant": "grant-invite", "revoke": "revoke-invite"}.get(_str_arg(a, "op"))
        if not op:
            return 400, err("INVALID_OP", "Invalid operation")
    else:
        op = MEMBER_OPS[a["type"]]
    lb = lcu.get("/lol-lobby/v2/lobby")
    if not lb:
        return 409, err("NOT_IN_LOBBY", "You are not in a lobby")
    lm = lb.get("localMember") or {}
    if not lm.get("isLeader"):
        return 403, err("NOT_LEADER", "Only the lobby leader can do this")
    gc = lb.get("gameConfig") or {}
    others = [m for m in (lb.get("members") or []) + (gc.get("customTeam100") or []) + (gc.get("customTeam200") or [])
              if isinstance(m, dict) and not m.get("isBot") and m.get("summonerId")
              and not (lm.get("puuid") and m.get("puuid") == lm.get("puuid"))]
    if sid <= 0 or sid == lm.get("summonerId") or not any(m.get("summonerId") == sid for m in others):
        return 404, err("MEMBER_NOT_FOUND", "This player is not in the lobby")
    return lcu.request("POST", f"/lol-lobby/v2/lobby/members/{sid}/{op}")


def do_action(a):
    t = a.get("type")
    if t == "create_lobby":
        return lcu.request("POST", "/lol-lobby/v2/lobby", {"queueId": _int_arg(a, "queueId")})
    if t == "create_custom":
        p = CUSTOM_PRESETS.get(_str_arg(a, "preset"))
        if not p:
            return 400, err("UNKNOWN_CUSTOM_MODE", "Unknown custom mode")
        pick = a.get("pickType") or "blind"
        if pick != "blind" and pick not in p["pickTypes"]:
            return 400, err("UNKNOWN_PICK_TYPE", "This mode has no such pick type")
        return create_custom_lobby(p, pick)
    if t == "change_pick_type":
        return change_pick_type(a.get("pickType"))
    if t == "start_custom":
        return start_custom()
    if t == "leave_lobby":
        return lcu.request("DELETE", "/lol-lobby/v2/lobby")
    if t == "quit_champselect":
        return quit_champ_select()
    if t == "positions":
        p1, p2 = _str_arg(a, "first", "UNSELECTED"), _str_arg(a, "second", "UNSELECTED")
        if p1 not in POSITIONS or p2 not in POSITIONS:
            return 400, err("INVALID_POSITION", "Invalid role")
        return lcu.request(
            "PUT",
            "/lol-lobby/v2/lobby/members/localMember/position-preferences",
            {"firstPreference": p1, "secondPreference": p2},
        )
    if t == "set_slot":
        return set_quickplay_slot(a)
    if t == "search_start":
        return lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
    if t == "search_cancel":
        return lcu.request("DELETE", "/lol-lobby/v2/lobby/matchmaking/search")
    if t == "accept":
        return lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept")
    if t == "decline":
        return lcu.request("POST", "/lol-matchmaking/v1/ready-check/decline")
    if t == "hover":
        aid, cid = _int_arg(a, "actionId"), _int_arg(a, "championId")
        return lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{aid}", {"championId": cid})
    if t == "lock":
        aid, cid = _int_arg(a, "actionId"), _int_arg(a, "championId")
        # Note: ".../actions/{id}/complete" returns 204 and does nothing.
        # Sending the champion and "completed" in one request works.
        return lcu.request(
            "PATCH", f"/lol-champ-select/v1/session/actions/{aid}",
            {"championId": cid, "completed": True},
        )
    if t == "bench_swap":
        return bench_swap(_int_arg(a, "championId"))
    if t == "reroll":
        return reroll()
    if t == "spells":
        s1, s2 = _int_arg(a, "spell1"), _int_arg(a, "spell2")
        mode, _ = current_map()
        allowed = {s["id"] for s in spells_for_mode(mode)}
        if s1 not in allowed or s2 not in allowed or s1 == s2:
            return 400, err("SPELLS_NOT_ALLOWED", "These spells are not allowed in this mode")
        return lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection",
                           {"spell1Id": s1, "spell2Id": s2})
    if t == "rune_page":
        return lcu.request("PUT", "/lol-perks/v1/currentpage", _int_arg(a, "pageId"))
    if t == "apply_runes":
        return apply_recommended(a)
    if t == "save_page":
        return save_page(a)
    if t == "skin":
        return set_skin(_int_arg(a, "skinId"))
    if t == "bot_add":
        return bot_add(a)
    if t == "bot_remove":
        return bot_remove(a)
    if t == "bot_update":
        return bot_update(a)
    if t == "autopilot_save":
        return save_autopilot(a.get("settings") or {})
    if t == "send_message":
        body = a.get("body")
        if body is not None and not isinstance(body, str):
            raise BadInput("invalid message")
        return send_message(_required_id(a, "conversationId"), body, bool(a.get("group")))
    if t == "invite":
        return invite(_int_arg(a, "summonerId"))
    if t == "invite_answer":
        op = _str_arg(a, "op")
        if op not in ("accept", "decline"):
            return 400, err("INVALID_OP", "Invalid operation")
        inv = quote(_required_id(a, "invitationId"), safe="")
        return lcu.request("POST", f"/lol-lobby/v2/received-invitations/{inv}/{op}")
    if t == "swap":
        kind, op, sid = _str_arg(a, "kind"), _str_arg(a, "op"), _int_arg(a, "id")
        if kind not in SWAP_PATHS or op not in SWAP_OPS:
            return 400, err("INVALID_SWAP", "Invalid swap request")
        status, data = lcu.request("POST", f"/lol-champ-select/v1/session/{SWAP_PATHS[kind]}/{sid}/{op}")
        if status == 404 and kind in SWAP_LEGACY_PATHS:
            status, data = lcu.request("POST", f"/lol-champ-select/v1/session/{SWAP_LEGACY_PATHS[kind]}/{sid}/{op}")
        return status, data
    if t == "custom_switch_team":
        return custom_switch_team()
    if t in ("member_kick", "member_promote", "member_invite"):
        return lobby_member_action(a)
    if t == "play_again":
        return lcu.request("POST", "/lol-lobby/v2/play-again")
    return 400, err("UNKNOWN_COMMAND", f"Unknown command: {t}", type=str(t))


# ---------------------------------------------------------------------------
# Pairing (QR) and the desktop page
# ---------------------------------------------------------------------------
SERVER_NAME = pairing.computer_name()
LOCAL_IPS = ("127.0.0.1", "::1")
# Desktop page files: served only to this computer
DESKTOP_FILES = ("desktop.html", "desktop.js", "desktop.css", "desktop-icon.png", "desktop-logo.svg")
PHONE_WINDOW = 10  # s: any remote IP asking /api/state within this time is a "connected phone"

_hosts_cache = {"at": 0.0, "hosts": []}
_qr_cache = {"url": None, "svg": None}
_phones_lock = threading.Lock()


def lan_hosts(max_age=15):
    """Local network addresses (the interface scan is cheap but not needed on every request)."""
    now = time.time()
    if now - _hosts_cache["at"] > max_age:
        _hosts_cache.update(at=now, hosts=pairing.lan_hosts())
    return list(_hosts_cache["hosts"])


def pair_url():
    return pairing.pair_url(lan_hosts(), PORT, ACCESS_KEY, SERVER_NAME)


# One phone at a time: the remote device that sent a request in the last PHONE_WINDOW s is the "connected phone";
# another device arriving in that time gets PHONE_BUSY (409). A browser on this computer does not count. A new
# pairing approved on the computer replaces the old phone.
_phone = {"ip": None, "seen": 0.0, "name": None, "web": False}
# Devices disconnected from the computer or replaced by an approved new phone: cannot reconnect on their own
# (PHONE_KICKED); unblocked when allowed again on the computer or when the app restarts.
_kicked = set()


def device_from_headers(headers):
    """(name, is web): the app sends `X-Kumanda-Device`; for a browser the name is guessed from User-Agent."""
    name = (headers.get("X-Kumanda-Device") or "").strip()
    if name:
        return discovery.PairRequests.clean_name(name), False
    ua = headers.get("User-Agent") or ""
    for needle, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                          ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux")):
        if needle in ua:
            return label, True
    return None, True


def claim_phone(ip, name=None, web=False, now=None, force=False):
    """Makes [ip] the connected phone; if another phone is connected returns its name (request refused)."""
    if ip in LOCAL_IPS or ip in lan_hosts():  # this computer itself (incl. a browser using the LAN address)
        return None
    now = now or time.time()
    with _phones_lock:
        cur = _phone["ip"]
        replaced = False
        if force:
            _kicked.discard(ip)
            if cur and cur != ip and now - _phone["seen"] <= PHONE_WINDOW:
                _kicked.add(cur)  # replaced by the new phone
                replaced = True
        if cur and cur != ip and not force and now - _phone["seen"] <= PHONE_WINDOW:
            return _phone["name"] or "?"
        if cur != ip or name:
            _phone.update(name=name or (_phone["name"] if cur == ip else None), web=web)
        _phone.update(ip=ip, seen=now)
    if replaced:
        PUSH.devices.clear()  # the replaced phone gets no notifications either (the new phone registers itself)
    return None


def phone_kicked(ip):
    with _phones_lock:
        return ip in _kicked


def disconnect_phone():
    """The "Disconnect" button on the computer: the phone drops and cannot reconnect without asking."""
    with _phones_lock:
        if _phone["ip"]:
            _kicked.add(_phone["ip"])
        _phone.update(ip=None, seen=0.0, name=None, web=False)
    PUSH.devices.clear()  # no notifications to the disconnected phone either


def pending_pair_requests(now=None):
    """Pending requests; if another phone is connected its name is in `replaces` (it is dropped if allowed)."""
    now = now or time.time()
    with _phones_lock:
        active = _phone["ip"] if _phone["ip"] and now - _phone["seen"] <= PHONE_WINDOW else None
        name = _phone["name"]
    items = PAIR_REQUESTS.pending()
    for r in items:
        r["replaces"] = (name or "?") if active and active != r["ip"] else None
    return items


def connected_phone(now=None):
    """Connected phone {name, web} or None."""
    now = now or time.time()
    with _phones_lock:
        if not _phone["ip"] or now - _phone["seen"] > PHONE_WINDOW:
            return None
        return {"name": _phone["name"], "web": _phone["web"]}


def phone_count(now=None):
    return 1 if connected_phone(now) else 0


def push_host():
    """`kumanda.host` in notifications: the ip:port where the phone reaches this server."""
    hosts = lan_hosts()
    return f"{hosts[0]}:{PORT}" if hosts else None


PUSH_ERRORS = {
    "PUSH_BAD_IDS": "Key ID and Team ID must be 10 characters (upper case letters and digits)",
    "PUSH_BAD_KEY_FILE": "Invalid key file (.p8 expected)",
    "PUSH_NEED_KEY_FILE": "Choose the .p8 key file first",
    "PUSH_DEPS_MISSING": "Notification components missing (pip install -r requirements.txt)",
    "PUSH_NOT_CONFIGURED": "No notification key",
    "PUSH_NO_DEVICES": "No registered devices",
}


def push_register(body):
    try:
        reg = push_mod.normalize_registration(body)
    except push_mod.RegistrationError as e:
        return 400, err("PUSH_INVALID_REGISTRATION", "Invalid notification registration", field=e.field)
    dropped = PUSH.devices.register(reg, exclusive=True)  # one phone at a time: only this device gets notifications
    print(f"  push: device registered ({reg['name'] or 'unnamed'}, {reg['platform']}, {reg['env']})"
          + (f"; removed {dropped} earlier registration(s)" if dropped else ""))
    return 200, {"ok": True, "configured": PUSH.configured_for(reg)}


def push_presence(body):
    """Phone: {token, appState: foreground|background|closed, liveActivity?}. 404 if not registered.
    `state` is accepted in place of `appState`."""
    body = body if isinstance(body, dict) else {}
    token = push_mod.normalize_token(body.get("token"))
    la = body.get("liveActivity")
    try:
        state = body.get("appState", body.get("state"))
        found = PUSH.devices.set_presence(token, state, la if isinstance(la, bool) else None)
    except push_mod.RegistrationError as e:
        return 400, err("PUSH_INVALID_REGISTRATION", "Invalid notification registration", field=e.field)
    if not found:
        return 404, err("PUSH_NOT_REGISTERED", "This device is not registered")
    return 200, {"ok": True}


def _client_running():
    """Is the League client (LCU) running now? Skips the failed search cache."""
    return lcu.discover(force=True) is not None


LAUNCHER = launcher_mod.Launcher(_client_running)

# Keep the computer from sleeping when idle while in queue / champ select / game.
# --- Event stream: changes reach the phone, the window and the background loops at once ---
# The client's event stream (kumanda_lcu_events) only WAKES waiters; data is always read over HTTP as before (event
# data can differ from a fresh read). Events are sorted into topics; each waiter waits for its own topics:
# - "state": GET /api/state?since=<rev> waits until the phone state differs from <rev> (or STATE_HOLD_MAX passes);
#   the app then asks again at once. The auto mode / notification loop and the analysis loop wait on it too.
# - "friends", "chat": GET /api/changes tells the app which list changed; the app then reloads only that list.
# - "desktop": the desktop window's GET /api/desktop/info?since=<rev> (pair requests, phone, client found).
# Without the stream (client closed, old client, error) phone requests answer at once and every loop runs on its old
# fixed interval, exactly as before. An accepted POST to this server wakes "state" and "desktop" (a command may have
# changed something the client reports late or never, e.g. auto mode settings); a chat message also wakes "chat".
# Refused POSTs (wrong key, another phone) wake nothing.
STATE_HOLD_MAX = 6.0  # s: below PHONE_WINDOW, so a waiting phone still counts as connected
STATE_RECHECK = 2.0   # s: rebuild while waiting even without events (in game: the client sends none for the match)
STATE_SETTLE = 0.05   # s: events come in bursts (a lobby change is ~8 events); read once after the burst
TOPICS = ("state", "friends", "chat", "desktop")
# Events by topic. Everything else (patcher, clash, hovercards...) is ignored. TOPIC_SKIP: events of a prefix that do
# not change that topic (the phone state reads conversations for unread counts, never messages: a new message also
# updates its conversation).
TOPIC_PREFIXES = {
    "state": (
        "/lol-gameflow/", "/lol-lobby/", "/lol-lobby-team-builder/", "/lol-champ-select/", "/lol-matchmaking/",
        "/lol-chat/v1/conversations", "/lol-end-of-game/", "/lol-pre-end-of-game/", "/lol-leaver-buster/",
        "/lol-player-behavior/", "/lol-summoner/v1/current-summoner", "/lol-perks/", "/lol-champ-select-legacy/",
    ),
    "friends": ("/lol-chat/v1/friends", "/lol-chat/v1/friend-groups", "/lol-chat/v1/friend-requests"),
    "chat": ("/lol-chat/v1/conversations",),
    "desktop": ("/lol-gameflow/v1/gameflow-phase", "/lol-summoner/v1/current-summoner"),
}
TOPIC_SKIP = {"state": re.compile(r"^/lol-chat/v1/conversations/[^/]+/messages")}
# Resources the client updates every second only because a counter ticks (time in queue, ready check timer, penalty
# countdown). Their event data is read and the topic is woken only when something else in it changed.
TICKING_URIS = ("/lol-matchmaking/v1/search", "/lol-matchmaking/v1/ready-check",
                "/lol-lobby/v2/lobby/matchmaking/search-state", "/lol-lobby-team-builder/v1/matchmaking")
TICKING_KEYS = {"timeInQueue", "timer", "penaltyTimeRemaining"}
_ticking_seen = {}  # uri -> fingerprint of the last event without its ticking fields
# Fields that tick every second on their own; the app counts them down locally. A change only in these does not
# end a wait (it would answer every second for nothing). In game the client sends no events for the match itself;
# the game screen changes (loaded, player cards) are found by the STATE_RECHECK rebuild.
# "seconds": the penalty countdowns (queue lockout, low priority, ban); the app counts them down too, and the penalty
# ending removes its whole entry, which is a real change.
VOLATILE_STATE_KEYS = {"timeInQueue", "timeLeft", "timer", "gameTime", "loadingSeconds", "seconds"}
_change = threading.Condition()
_topic_seq = dict.fromkeys(TOPICS, 0)
BOOT_ID = secrets.token_hex(3)  # change tokens from before a restart never match


def notify_change(*topics):
    """Something changed: wake waiters of these topics (all topics if none given)."""
    with _change:
        for t in topics or TOPICS:
            _topic_seq[t] += 1
        _change.notify_all()


def _seqs(topics):
    with _change:
        return tuple(_topic_seq[t] for t in topics)


def wait_topics(topics, seqs, timeout):
    """Waits until one of `topics` moves past `seqs` (or `timeout`); True if something changed."""
    with _change:
        return _change.wait_for(lambda: tuple(_topic_seq[t] for t in topics) != tuple(seqs), timeout=timeout)


def _without_ticking(v):
    if isinstance(v, dict):
        return {k: _without_ticking(x) for k, x in v.items() if k not in TICKING_KEYS}
    if isinstance(v, list):
        return [_without_ticking(x) for x in v]
    return v


def _on_lcu_event(uri, event_type, data):
    lcu.invalidate(uri)  # before waking anyone: their next read must not come from the short cache
    if uri == "/lol-gameflow/v1/gameflow-phase":
        _awake_wake.set()
    if _event_waiters:
        with _event_waiters_lock:
            waiters = list(_event_waiters)
        for w in waiters:
            w.notify(uri)
    if uri in TICKING_URIS:
        mark = json.dumps([event_type, _without_ticking(data)], sort_keys=True, default=str)
        if _ticking_seen.get(uri) == mark:
            return  # only a counter moved
        _ticking_seen[uri] = mark
    hit = [t for t, prefixes in TOPIC_PREFIXES.items()
           if uri.startswith(prefixes) and not (t in TOPIC_SKIP and TOPIC_SKIP[t].match(uri))]
    if hit:
        notify_change(*hit)


def _on_stream_state(connected):
    _ticking_seen.clear()
    lcu.clear_cache()  # events may have been missed, and cache lifetimes change with the stream
    telemetry.count("lcu.stream_up" if connected else "lcu.stream_down")
    telemetry.trail("conn", "event stream " + ("up" if connected else "down"))
    notify_change()  # waiting requests answer now: without the stream the app goes back to its own interval


# with_data=False: only each event's uri is read (events only wake waiters; the data is read over HTTP).
EVENTS = lcu_events.EventStream(lambda: (lcu.port, lcu.token) if lcu.port and lcu.token else None,
                                _on_lcu_event, _on_stream_state, log=print, with_data=False, data_for=TICKING_URIS)
lcu.live = lambda: EVENTS.connected
lcu.on_refreshed = lambda: notify_change("state", "desktop")  # a new name or icon: show it now


def loop_wait(fallback, timeout, topics=("state",), seqs=None):
    """Background loops: with the stream up, wait for an event of `topics` (at most `timeout` s, so time based work
    still runs); without it, sleep `fallback` s as before (`timeout` is not used then). Returns the topic counters
    to pass next time."""
    if EVENTS.connected and seqs is not None:
        if wait_topics(topics, seqs, timeout):
            time.sleep(STATE_SETTLE)
    else:
        time.sleep(fallback)
    return _seqs(topics)


_event_waiters = set()
_event_waiters_lock = threading.Lock()


class EventWaiter:
    """Waits for a client event under one of `prefixes`, with a fixed wait as the upper limit. Enter it before sending
    the command whose effect is awaited, so an early event is not missed:

        with EventWaiter(("/lol-gameflow/v1/gameflow-phase",)) as w:
            lcu.request("POST", ...)
            w.wait(3.0, fallback=0.25)

    Without the event stream wait() sleeps `fallback` (default: `timeout`), the fixed wait used before."""

    def __init__(self, prefixes):
        self.prefixes = tuple(prefixes)
        self._event = threading.Event()

    def __enter__(self):
        with _event_waiters_lock:
            _event_waiters.add(self)
        return self

    def __exit__(self, *exc):
        with _event_waiters_lock:
            _event_waiters.discard(self)

    def notify(self, uri):
        if uri.startswith(self.prefixes):
            self._event.set()

    def wait(self, timeout, fallback=None):
        """True if a matching event came (it is consumed), False after the time limit or without the stream."""
        if timeout <= 0:
            return False
        if not EVENTS.connected:
            time.sleep(timeout if fallback is None else min(fallback, timeout))
            return False
        hit = self._event.wait(timeout)
        self._event.clear()
        return hit


def wait_for_event(prefixes, timeout):
    """Waits for the next client event under `prefixes` (at most `timeout` s; without the stream: sleeps `timeout`)."""
    with EventWaiter(prefixes) as w:
        return w.wait(timeout)


def _without_volatile(v):
    if isinstance(v, dict):
        return {k: _without_volatile(x) for k, x in v.items() if k not in VOLATILE_STATE_KEYS}
    if isinstance(v, list):
        return [_without_volatile(x) for x in v]
    return v


def state_rev(st):
    """Short fingerprint of the state without the self-ticking fields."""
    raw = json.dumps(_without_volatile(st), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def phone_state():
    st = build_state()
    st["serverName"] = SERVER_NAME
    st["serverVersion"] = server_version()
    st["minAppVersion"] = MIN_APP_VERSION
    if os.path.exists(TEST_COMPUTER_FILE):
        st["testComputer"] = True
    st["desktopUpdate"] = desktop_update_status()
    return st


GAME_PHASES = ("GameStart", "InProgress", "Reconnect")


def phone_state_recheck(st):
    """How often a held phone state is rebuilt without an event. With the stream up and outside a game every change
    arrives as an event (or a request to this server), so it is rebuilt only when the hold ends; in game (the client
    sends no events for the match itself) and without the stream every STATE_RECHECK s."""
    if EVENTS.connected and st.get("phase") not in GAME_PHASES:
        return None
    return STATE_RECHECK


def hold_until_changed(build, since, wait, topic, live_only=True, clock=time.monotonic,
                       recheck=lambda st: STATE_RECHECK):
    """`build()` result and its rev, held until the rev differs from `since` (at most `wait` s, capped at
    STATE_HOLD_MAX). live_only: hold only while the event stream is up. recheck(result): seconds between rebuilds
    without an event (None: only at the end of the hold). Returns (result, rev, held)."""
    deadline = clock() + max(0.0, min(wait, STATE_HOLD_MAX))
    held = False
    woke = None  # time a client event ended the wait (to measure event → answer)
    while True:
        seqs = _seqs((topic,))
        t0 = time.monotonic()
        st = build()
        _note_build(topic, st, (time.monotonic() - t0) * 1000, woke)
        rev = state_rev(st)
        remaining = deadline - clock()
        if not since or rev != since or remaining <= 0 or (live_only and not EVENTS.connected):
            return st, rev, held
        held = True
        every = recheck(st)
        woke = time.monotonic() if wait_topics((topic,), seqs, remaining if every is None else min(remaining, every)) \
            else None
        if EVENTS.connected:
            time.sleep(STATE_SETTLE)


SLOW_BUILD_MS = 400  # a state build at least this slow is written to the log (it delays what the phone sees)


def _note_build(topic, st, ms, woke):
    """Counts how long a held answer took to build (telemetry `<topic>.build`, ms) and logs slow ones with the phase,
    and, after a client event, the time from the event to the answer."""
    telemetry.count(f"{topic}.build", ms=int(ms))
    since_event = None if woke is None else (time.monotonic() - woke) * 1000
    if since_event is not None:
        telemetry.count(f"{topic}.event_to_answer", ms=int(since_event))
    if ms >= SLOW_BUILD_MS:
        phase = st.get("phase") if isinstance(st, dict) else None
        extra = "" if since_event is None else f", {since_event:.0f} ms after the client event"
        difflog.write(f"slow {topic} build: {ms:.0f} ms (phase {phase}{extra})", "REQ")


def wait_for_state(since, wait, clock=time.monotonic):
    """The phone state, held until it differs from `since` while the event stream is up (at most `wait` s,
    capped at STATE_HOLD_MAX). Adds `rev` (fingerprint) and `live` (true: the next request may wait again)."""
    st, rev, held = hold_until_changed(phone_state, since, wait, "state", clock=clock, recheck=phone_state_recheck)
    if held:
        telemetry.count("state.held")
    st["rev"] = rev
    st["live"] = EVENTS.connected
    return st


def change_token(topics):
    return BOOT_ID + "." + ".".join(str(n) for n in _seqs(topics))


def wait_for_changes(topics, since, wait, clock=time.monotonic):
    """GET /api/changes: which of `topics` changed since the token `since` (held up to `wait` s while the stream is
    up). Answers {"token", "changed": [...], "live"}; an unknown or old token reports every topic as changed."""
    topics = [t for t in dict.fromkeys(topics) if t in ("friends", "chat")]
    if not topics:
        return {"token": "", "changed": [], "live": EVENTS.connected}
    prefix = BOOT_ID + "."
    parts = since[len(prefix):].split(".") if since.startswith(prefix) else []
    try:
        old = tuple(int(x) for x in parts) if len(parts) == len(topics) else None
    except ValueError:
        old = None
    if old is not None and old == _seqs(topics) and EVENTS.connected:
        deadline = clock() + max(0.0, min(wait, STATE_HOLD_MAX))
        while EVENTS.connected and _seqs(topics) == old:
            remaining = deadline - clock()
            if remaining <= 0:
                break
            wait_topics(topics, old, remaining)
        if EVENTS.connected and _seqs(topics) != old:
            time.sleep(STATE_SETTLE)
    now = _seqs(topics)
    changed = [t for i, t in enumerate(topics) if old is None or now[i] != old[i]]
    return {"token": change_token(topics), "changed": changed, "live": EVENTS.connected}


KEEP_AWAKE = awake_mod.KeepAwake(lambda: difflog.note_phase(lcu.get("/lol-gameflow/v1/gameflow-phase")),
                                 backend=awake_mod.default_backend())
_awake_wake = threading.Event()  # set on a game phase event: keep-awake checks at once


def keep_awake_interval():
    """Keep-awake check interval: the usual 20 s while the client is known or someone looks, else 60 s (with the
    client closed each check can mean a process scan)."""
    if lcu.port is not None or someone_looking():
        return awake_mod.CHECK_EVERY
    return OFFLINE_IDLE_WAIT


def client_launch():
    """Phone: starts League through the Riot Client if the client is closed."""
    t0 = time.monotonic()
    try:
        status = LAUNCHER.launch()
    except OSError as e:
        print(f"  could not start the League client: {e}")
        telemetry.count("client.launch_fail")
        telemetry.event("action", "client_launch", "500 CLIENT_LAUNCH_FAILED", context={"code": "CLIENT_LAUNCH_FAILED"})
        return 500, err("CLIENT_LAUNCH_FAILED", "Could not start the League client")
    ms = (time.monotonic() - t0) * 1000
    telemetry.count(f"client.launch.{re.sub(r'[^a-z0-9_]', '_', str(status).lower())[:20] or 'x'}", ms)
    telemetry.trail("action", f"client_launch {status} {int(ms)}ms")
    return 200, {"ok": status != launcher_mod.NOT_FOUND, "status": status}


def push_unregister(body):
    token = push_mod.normalize_token((body or {}).get("token"))
    if not token:
        return 400, err("PUSH_INVALID_REGISTRATION", "Invalid notification registration", field="token")
    PUSH.devices.remove(token=token)
    return 200, {"ok": True}


def push_save_config(body):
    """From the desktop: {keyId, teamId, p8?}. p8 is the file text; it is never printed anywhere."""
    pem = body.get("p8")
    if pem is not None and (not isinstance(pem, str) or len(pem) > 16 * 1024):
        return 400, err("PUSH_BAD_KEY_FILE", PUSH_ERRORS["PUSH_BAD_KEY_FILE"])
    try:
        PUSH.config.save(body.get("keyId"), body.get("teamId"), pem)
    except apns.ConfigError as e:
        return 400, err(e.code, PUSH_ERRORS.get(e.code, e.code))
    PUSH.sender.tokens.clear()
    PUSH.sender.last_error = None
    print("  push: APNs key saved")
    return 200, PUSH.desktop_status()


def push_send_test():
    if not PUSH.configured():
        code = "PUSH_DEPS_MISSING" if apns.deps_missing() else "PUSH_NOT_CONFIGURED"
        return 400, err(code, PUSH_ERRORS[code])
    if not len(PUSH.devices):
        return 400, err("PUSH_NO_DEVICES", PUSH_ERRORS["PUSH_NO_DEVICES"])
    results = PUSH.send_test()
    return 200, {"results": results, "status": PUSH.desktop_status()}


def desktop_info():
    """Everything the desktop page shows (QR, address, state)."""
    hosts = lan_hosts()
    url = pairing.pair_url(hosts, PORT, ACCESS_KEY, SERVER_NAME)
    if _qr_cache["url"] != url:
        _qr_cache.update(url=url, svg=pairing.qr_svg(url))
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2) or "None"
        connected = True
    except LCUOffline:
        phase, connected = None, False
    return {
        "name": SERVER_NAME, "hosts": hosts, "port": PORT, "key": ACCESS_KEY,
        "pairUrl": url, "qrSvg": _qr_cache["svg"],
        "connected": connected, "phase": phase, "phones": phone_count(), "phone": connected_phone(),
        "summoner": hello_summoner() if connected else None,
        "pairRequests": pending_pair_requests(),
        "pushUi": push_ui_visible(),
        "version": server_version(),
        "update": updater.status() if updater is not None else None,
        "firewall": FIREWALL.public() if FIREWALL.supported else None,
    }


def push_ui_visible():
    """The "Notifications" (APNs key) section of the desktop window is shown only to developers.

    Normal users have no Apple developer key; the section means nothing to them. Visible if a key is
    already set up or the app runs with KUMANDA_DEV=1.
    """
    return PUSH.config.is_set() or dev_mode()


# ---------------------------------------------------------------------------
# Local network discovery and approved pairing (kumanda_discovery)
# ---------------------------------------------------------------------------
PAIR_REQUESTS = discovery.PairRequests()
_advertiser = None


def start_discovery():
    """Starts the Bonjour advertisement (once). Separate from make_server so tests do not advertise."""
    global _advertiser
    if _advertiser is None and discovery.available():
        _advertiser = discovery.make_advertiser(SERVER_NAME, PORT, server_version(), lan_hosts).start()
    return _advertiser


def hello_summoner():
    """Riot ID and profile icon of the player signed in to the client; None if the client is closed.

    Shown on the phone before pairing as "whose computer is this". Anyone on the network can see it:
    only the name and icon, which are already public in friend lists, are given.
    """
    try:
        me = lcu.get("/lol-summoner/v1/current-summoner", timeout=2) or {}
    except LCUOffline:
        return None
    name = me.get("gameName") or me.get("displayName") or ""
    if not name:
        return None
    return {"name": name, "tag": me.get("tagLine") or "", "icon": me.get("profileIconId") or 0}


def hello():
    """Keyless introduction: the phone learns that the address it found is this server, the computer's name and
    (if the client is running) the signed-in player. Contains no access key."""
    return {"app": "kumanda", "name": SERVER_NAME, "version": server_version(), "pairRequest": True,
            "minAppVersion": MIN_APP_VERSION, "summoner": hello_summoner()}


def hello_icon():
    """Profile icon of the signed-in player (only that; no keyless access to other images)."""
    s = hello_summoner()
    try:
        return asset(f"/lol-game-data/assets/v1/profile-icons/{s['icon']}.jpg") if s and s["icon"] else None
    except LCUOffline:
        return None  # the client closed between the two reads: no image, like a closed client (not a 500)


# Set by the desktop app (kumanda_update.Updater); None when run from source.
updater = None


# The minimum gap between phone "update now" requests is kumanda_update.REQUEST_COOLDOWN (spares GitHub).
def desktop_update_status():
    """Update state for the phone: idle | checking | downloading | ready | installing | available | error,
    or "unsupported" for a copy that cannot update itself (run from source, KUMANDA_NO_UPDATE)."""
    if updater is None:
        return {"state": "unsupported", "version": None}
    return updater.status()


def desktop_update_request():
    """POST /api/update/check: the phone app wants a newer desktop. Brings the regular 2-hourly GitHub check
    forward; takes nothing (address, version) from the phone, only installs the latest published release."""
    if updater is None:
        return 200, {"ok": True, "started": False, **desktop_update_status()}
    started = updater.request_check()
    if started:
        print("  update: requested by the phone, checking now")
    return 200, {"ok": True, "started": started, **desktop_update_status()}


def update_gate():
    """Inputs for deciding whether an update may install (game phase, is a phone connected)."""
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2) or "None"
    except LCUOffline:
        phase = None  # client closed: safe to install
    except Exception:  # noqa: BLE001 - phase unknown: wait if a phone is connected
        phase = "Unknown"
    return phase, connected_phone() is not None


# Set by the desktop app: on a new pair request it opens (from the tray) and raises the window.
on_pair_request = None


def other_phone_connected(ip, now=None):
    """Is a phone other than [ip] connected to this computer (seen within PHONE_WINDOW)?"""
    now = now or time.time()
    with _phones_lock:
        return bool(_phone["ip"]) and _phone["ip"] != ip and now - _phone["seen"] <= PHONE_WINDOW


def pair_request_create(body, ip, authed=False):
    """Pair request. Approved at once if no other phone is connected (the phone gets the key on its first poll);
    otherwise the computer asks, and if allowed the old phone is disconnected. No code comparison.
    A device disconnected on the computer ("Disconnect" or replaced by another phone) is never approved on its own:
    the computer always asks, so a disconnect cannot be undone from the phone.
    [authed]: the request came with the right access key (a paired phone)."""
    created = PAIR_REQUESTS.create(body.get("device"), ip, takeover=authed)
    if not created:
        return 429, err("PAIR_BUSY", "Too many pending pair requests")
    rid, code = created
    device = pair_request_device(rid)
    if not other_phone_connected(ip) and not phone_kicked(ip):
        PAIR_REQUESTS.decide(rid, True)
        print(f"  pairing: {device} connected (no other phone was connected)")
        return 201, {"id": rid, "code": code, "name": SERVER_NAME, "ttl": discovery.PAIR_REQUEST_TTL,
                     "takeover": authed, "approved": True}
    print(f"  pairing: {device} wants to connect"
          + (" (was disconnected on this computer)" if phone_kicked(ip) else " (replacing the connected phone)"))
    if on_pair_request is not None:
        try:
            on_pair_request()
        except Exception:  # noqa: BLE001 - the request stands even without the window; the desktop poll shows it
            pass
    return 201, {"id": rid, "code": code, "name": SERVER_NAME, "ttl": discovery.PAIR_REQUEST_TTL, "takeover": authed}


def pair_request_device(rid):
    return next((r["device"] for r in PAIR_REQUESTS.pending() if r["id"] == rid), "?")


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


ERROR_LOG_MAX = 256 * 1024


def is_desktop_file(rel):
    """Is the web folder file [rel] (relative, resolved) part of the desktop window page (this computer only)?"""
    name = rel.replace("\\", "/").lower().rstrip(". ")
    return name in DESKTOP_FILES


def log_handler_error(method, path):
    """Appends an unexpected endpoint error to DATA_DIR/error.log (restarts when too big). The query string
    (access key) is not written."""
    import traceback
    detail = traceback.format_exc()
    print(f"  error: {method} {path}\n{detail}", file=sys.stderr)
    telemetry.current_exception("handler", context={"route": telemetry.route_name(method, path)})
    try:
        log = os.path.join(DATA_DIR, "error.log")
        mode = "w" if os.path.exists(log) and os.path.getsize(log) > ERROR_LOG_MAX else "a"
        with open(log, mode, encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {server_version()} ({sys.platform}) {method} {path}\n{detail}\n")
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not flood the terminal with every request.

    def _send(self, code, body, ctype="application/json", cache="no-store"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self._responded = True
        t0 = getattr(self, "_t0", None)
        if t0 is not None:
            ms = (time.monotonic() - t0) * 1000
            difflog.note_request(self.command, urlparse(self.path).path, code, ms,
                                 self.client_address[0] if self.client_address else "")
            telemetry.note_request("api", self.command, urlparse(self.path).path, ms, ok=code < 500)
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # The phone dropped the request (e.g. page changed); fine.

    def _authed(self, qs):
        key = self.headers.get("X-Key") or qs.get("k", [""])[0]
        # Compare bytes: as str, non-ASCII characters made compare_digest raise TypeError (500)
        return bool(key) and secrets.compare_digest(key.encode("utf-8", "replace"), ACCESS_KEY.encode("utf-8"))

    def _not_kicked(self):
        """A device disconnected on the computer gets nothing (409 PHONE_KICKED), not even images."""
        if phone_kicked(self.client_address[0]):
            telemetry.count("phone.kicked_refused")
            self._send(409, err("PHONE_KICKED", "Disconnected from the computer"))
            return False
        return True

    def _phone_ok(self):
        """One phone rule; sends 409 and returns False if another phone is connected."""
        ip = self.client_address[0]
        if not self._not_kicked():
            return False
        name, web = device_from_headers(self.headers)
        busy = claim_phone(ip, name, web)
        if busy is None:
            return True
        self._send(409, err("PHONE_BUSY", f"Another phone is connected: {busy}", device=busy))
        return False

    def _from_local(self):
        return self.client_address[0] in LOCAL_IPS

    def _desktop_ok(self):
        """Desktop endpoints: no key, but only from this computer. The Host header (DNS rebinding)
        and a custom header (other sites triggering via form/fetch) are checked too."""
        host = (self.headers.get("Host") or "").lower()
        host = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.split(":")[0]
        return (self._from_local() and host in ("127.0.0.1", "localhost", "::1")
                and self.headers.get("X-Kumanda-Desktop") == "1")

    def _json_body(self, max_len=64 * 1024):
        """JSON body (dict). ValueError if broken or too big."""
        raw = getattr(self, "_raw_body", b"")
        if len(raw) > max_len:
            raise ValueError("body too large")
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("body must be an object")
        return body

    def _desktop(self, method, path):
        if not self._desktop_ok():
            return self._send(403, err("LOCAL_ONLY", "Only available from this computer"))
        if method == "POST":
            self._wake = ("state", "desktop")
        if path.startswith("/api/desktop/push"):
            return self._desktop_push(method, path)
        if method == "GET" and path == "/api/desktop/info":
            if self.headers.get("X-Kumanda-Visible") == "1":
                note_demand()  # window visible: update the status line quickly if the client starts
            q = parse_qs(urlparse(self.path).query)
            since = (q.get("since") or [""])[0][:40]
            try:
                wait = float((q.get("wait") or ["0"])[0])
            except ValueError:
                wait = 0.0
            # The window is local: hold even without the event stream (pair requests come as POSTs and wake it).
            info, rev, _ = hold_until_changed(desktop_info, since, wait, "desktop", live_only=False)
            info["rev"] = rev
            return self._send(200, info)
        if method == "POST" and path == "/api/desktop/pair-decide":
            try:
                body = self._json_body()
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Bad request"))
            if not PAIR_REQUESTS.decide(str(body.get("id") or ""), bool(body.get("allow"))):
                return self._send(404, err("PAIR_EXPIRED", "Request not found or expired"))
            print("  pairing: " + ("allowed" if body.get("allow") else "denied"))
            return self._send(200, desktop_info())
        if method == "POST" and path == "/api/desktop/phone-disconnect":
            disconnect_phone()
            print("  phone disconnected")
            return self._send(200, desktop_info())
        if path == "/api/desktop/telemetry":
            # Error report / performance summary switches (desktop page -> Diagnostics).
            if method == "POST":
                try:
                    body = self._json_body()
                except (ValueError, TypeError):
                    return self._send(400, err("BAD_REQUEST", "Bad request"))
                pick = lambda k: bool(body[k]) if isinstance(body.get(k), bool) else None  # noqa: E731
                return self._send(200, telemetry.configure(errors=pick("errors"), perf=pick("perf")))
            return self._send(200, telemetry.status())
        if method == "POST" and path == "/api/desktop/firewall/fix":
            # Blocks until the user answers the UAC prompt (the window shows "waiting for your approval").
            result = FIREWALL.fix()
            telemetry.count(f"fw.fix_{result}")
            self._wake = ("desktop",)
            return self._send(200, {"result": result, **FIREWALL.public()})
        if method == "POST" and path == "/api/desktop/rotate-key":
            rotate_access_key()
            return self._send(200, desktop_info())
        return self._send(404, err("NOT_FOUND", "Not found"))

    def _desktop_push(self, method, path):
        if method == "GET" and path == "/api/desktop/push":
            return self._send(200, PUSH.desktop_status())
        if method != "POST":
            return self._send(404, err("NOT_FOUND", "Not found"))
        try:
            body = self._json_body()
        except (ValueError, TypeError):
            return self._send(400, err("BAD_REQUEST", "Bad request"))
        if path == "/api/desktop/push/config":
            return self._send(*push_save_config(body))
        if path == "/api/desktop/push/clear":
            PUSH.config.clear()
            PUSH.sender.tokens.clear()
            PUSH.sender.last_error = None
            print("  push: APNs key removed")
            return self._send(200, PUSH.desktop_status())
        if path == "/api/desktop/push/test":
            return self._send(*push_send_test())
        if path == "/api/desktop/push/remove-device":
            PUSH.devices.remove(dev_id=str(body.get("id") or "") or None)
            return self._send(200, PUSH.desktop_status())
        return self._send(404, err("NOT_FOUND", "Not found"))

    MAX_BODY = 64 * 1024
    DISCARD_LIMIT = 1024 * 1024  # how much of a refused body is read and dropped before the reply
    DISCARD_SECONDS = 2.0

    def _discard_body(self, length):
        """Reads and drops (part of) a body that is refused. Replying and closing with the body still unread makes
        Windows reset the connection, and the sender then sees a dropped connection instead of the reply. Bounded in
        size and time: the connection is closed after the reply anyway."""
        left = min(length, self.DISCARD_LIMIT)
        try:
            self.connection.settimeout(self.DISCARD_SECONDS)
            while left > 0:
                chunk = self.rfile.read(min(left, 64 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _note_lang(self):
        lang = self.headers.get("X-Kumanda-Lang") or parse_qs(urlparse(self.path).query).get("lang", [None])[0]
        _request_lang.set(lang[:16] if lang else None)

    def do_GET(self):
        self._t0 = time.monotonic()
        self._responded = False
        self._note_lang()
        self._guarded(self._do_get)

    def do_POST(self):
        self._t0 = time.monotonic()
        self._responded = False
        self._note_lang()
        # Read the body first: if the reply is sent and the connection closed before reading it, Windows resets
        # the connection (RST) and the phone sees "server unreachable" instead of the reply (e.g. 409, 401).
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return self._send(400, err("BAD_REQUEST", "Bad request"))
        if length > self.MAX_BODY:
            self.close_connection = True
            self._discard_body(length)
            return self._send(413, err("BODY_TOO_LARGE", "Request body too large"))
        self._raw_body = self.rfile.read(length) if length > 0 else b""
        self._wake = ()  # topics to wake after this request; set once the request is accepted
        try:
            self._guarded(self._do_post)
        finally:
            if self._wake:
                notify_change(*self._wake)  # a command may have changed the state (also desktop-side ones)

    def _guarded(self, handler):
        """Unexpected error in an endpoint: send 500 instead of dropping the connection, and write
        the details to error.log in the data folder (the windowed Windows build has no console)."""
        try:
            handler()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:  # noqa: BLE001
            log_handler_error(self.command, urlparse(self.path).path)
            if not getattr(self, "_responded", False):
                self._send(500, {"ok": False, "status": 500, "code": "INTERNAL"})

    def _do_get(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)

        if u.path.startswith("/api/desktop/"):
            return self._desktop("GET", u.path)

        if u.path == "/api/hello":
            return self._send(200, hello())
        if u.path == "/api/hello/icon":
            data = hello_icon()
            if data is None:
                return self._send(404, err("ASSET_NOT_FOUND", "No image"))
            return self._send(200, data, "image/jpeg", "max-age=300")
        if u.path == "/api/pair-request":
            rid = qs.get("id", [""])[0]
            res = PAIR_REQUESTS.status(rid, self.client_address[0], lambda: ACCESS_KEY)
            if res.get("status") == "approved":
                # Approved on the computer: this phone replaces the previously connected one.
                claim_phone(self.client_address[0], *device_from_headers(self.headers), force=True)
            return self._send(200, res)

        if u.path.startswith(("/api/", "/icon/")) or u.path == "/asset":
            if not self._authed(qs):
                return self._send(401, err("BAD_KEY", "Wrong access key"))
            if not (self._phone_ok() if u.path.startswith("/api/") else self._not_kicked()):
                return
            try:
                if u.path == "/api/state":
                    note_api_use()
                    since = (qs.get("since") or [""])[0][:40]
                    try:
                        wait = float((qs.get("wait") or ["0"])[0])
                    except ValueError:
                        wait = 0.0
                    return self._send(200, wait_for_state(since, wait))
                if u.path == "/api/push/status":
                    return self._send(200, PUSH.public_status())
                if u.path == "/api/pair-info":
                    return self._send(200, pairing.pair_info(SERVER_NAME, lan_hosts(), PORT))
                if u.path == "/api/champions":
                    return self._send(200, champions())
                if u.path == "/api/game-version":
                    return self._send(200, {"version": game_version()})
                if u.path == "/api/queues":
                    return self._send(200, mode_list())
                if u.path == "/api/spells":
                    # ?mode=CLASSIC: auto mode roles apply only to Summoner's Rift; Rift spells are listed
                    # whatever mode is selected in the client.
                    mode = (qs.get("mode") or [""])[0].upper()
                    if not re.fullmatch(r"[A-Z0-9_]{1,32}", mode):
                        mode = current_map()[0]
                    return self._send(200, spells_for_mode(mode))
                if u.path == "/api/runes":
                    # ?champion=103&position=MIDDLE: recommendations outside champ select (lobby, auto mode)
                    cid = (qs.get("champion") or [""])[0]
                    pos = (qs.get("position") or [""])[0].upper()
                    cid = int(cid) if cid.isdigit() and 0 < int(cid) < 100000 else None
                    pos = pos if pos in QP_ROLES else None
                    return self._send(200, runes_state(cid, pos))
                if u.path == "/api/autopilot":
                    return self._send(200, autopilot_state())
                if u.path == "/api/bots":
                    return self._send(200, available_bots())
                if u.path == "/api/recent-players":
                    return self._send(200, recent_players())
                if u.path == "/api/changes":
                    # ?topics=friends,chat&since=<token>&wait=6: which lists changed (see wait_for_changes)
                    try:
                        wait = float((qs.get("wait") or ["0"])[0])
                    except ValueError:
                        wait = 0.0
                    topics = (qs.get("topics") or [""])[0].split(",")
                    return self._send(200, wait_for_changes(topics, (qs.get("since") or [""])[0][:80], wait))
                if u.path == "/api/friends":
                    return self._send(200, friends_state())
                if u.path == "/api/conversations":
                    return self._send(200, conversations_state())
                if u.path == "/api/messages":
                    cid = qs.get("id", [""])[0]
                    if not cid:
                        return self._send(400, err("NO_CONVERSATION", "No conversation selected"))
                    return self._send(200, messages_state(cid))
                if u.path == "/api/skins":
                    return self._send(200, skins_state())
                if u.path == "/api/rune-tree":
                    return self._send(200, rune_tree())
                if u.path == "/api/analysis":
                    # ?test=<gameId>: analysis of a past match, for development only (it starts a full analysis).
                    test = qs.get("test", [""])[0] if dev_mode() else ""
                    return self._send(200, analysis_state(test if test.isdigit() else None))
                if u.path == "/asset":
                    p = qs.get("p", [""])[0]
                    # Allow only game images, not the client's other endpoints.
                    if not valid_asset_path(p):
                        return self._send(400, err("INVALID_PATH", "Invalid path"))
                    data = asset(p)
                    if data is None:
                        return self._send(404, err("ASSET_NOT_FOUND", "No image"))
                    ctype = "image/jpeg" if p.lower().endswith((".jpg", ".jpeg")) else "image/png"
                    return self._send(200, data, ctype, "max-age=86400")
                m = re.fullmatch(r"/icon/(\d+)", u.path)
                if m:
                    png = champion_icon(int(m.group(1)))
                    if png is None:
                        return self._send(404, err("ICON_NOT_FOUND", "No icon"))
                    return self._send(200, png, "image/png", "max-age=86400")
            except LCUOffline:
                return self._send(503, err("CLIENT_NOT_FOUND", "League client not found"))
            return self._send(404, err("NOT_FOUND", "Not found"))

        # Static files: the desktop window page (only from this computer) and the fonts, styles and language
        # files it uses. The root is a short page pointing to the app, replacing the removed browser UI.
        # Nothing secret here, no key needed.
        rel = "index.html" if u.path in ("", "/") else u.path.lstrip("/")
        root = os.path.realpath(WEB_DIR)
        path = os.path.realpath(os.path.join(root, rel))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            return self._send(404, b"Not found", "text/plain")
        # Checked on the resolved name ("/./desktop.html", "/i18n/../desktop.html" and other spellings, and a
        # different case on case-insensitive disks, all reach the same file).
        if is_desktop_file(os.path.relpath(path, root)) and not self._from_local():
            return self._send(404, b"Not found", "text/plain")
        with open(path, "rb") as f:
            data = f.read()
        ctype = CONTENT_TYPES.get(os.path.splitext(path)[1], "application/octet-stream")
        return self._send(200, data, ctype)

    def _do_post(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/desktop/"):
            return self._desktop("POST", u.path)
        if u.path == "/api/pair-request":
            try:
                body = self._json_body(max_len=4096)
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Bad request"))
            self._wake = ("desktop",)  # the window shows the request at once
            return self._send(*pair_request_create(body, self.client_address[0], authed=self._authed(parse_qs(u.query))))
        if u.path not in ("/api/action", "/api/push/register", "/api/push/unregister", "/api/push/presence",
                          "/api/client/launch", "/api/update/check"):
            return self._send(404, err("NOT_FOUND", "Not found"))
        if not self._authed(parse_qs(u.query)):
            return self._send(401, err("BAD_KEY", "Wrong access key"))
        if u.path in ("/api/action", "/api/client/launch", "/api/push/register", "/api/update/check"):
            if not self._phone_ok():
                return
        elif not self._not_kicked():  # push presence / unregister: no busy check, but a disconnected phone is refused
            return
        self._wake = ("state", "desktop")
        if u.path == "/api/update/check":
            return self._send(*desktop_update_request())  # body not read: no address/version is taken from the phone
        if u.path == "/api/client/launch":
            return self._send(*client_launch())
        if u.path.startswith("/api/push/"):
            try:
                body = self._json_body()
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Bad request"))
            fn = {"/api/push/register": push_register, "/api/push/presence": push_presence}.get(u.path, push_unregister)
            return self._send(*fn(body))
        t0 = time.monotonic()
        try:
            body = json.loads(self._raw_body or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except ValueError:  # UnicodeDecodeError and JSONDecodeError are ValueErrors too
            _note_command({}, 400, "BAD_REQUEST", t0)
            return self._send(400, {"ok": False, "message": "Bad request", "code": "BAD_REQUEST"})
        try:
            if body.get("type") == "send_message":
                self._wake = ("state", "desktop", "chat")
            before = OUTCOME.before(body) if _outcome_wanted() else None
            status, data = do_action(body)
            if 200 <= status < 300 and _outcome_wanted():
                OUTCOME.schedule(body, before)
        except LCUOffline:
            _note_command(body, 503, "CLIENT_NOT_FOUND", t0)
            return self._send(503, {"ok": False, "message": "League client not found", "code": "CLIENT_NOT_FOUND"})
        except BadInput:
            # Only a malformed field is the phone's fault; any other error goes to _guarded (500, error.log, report).
            _note_command(body, 400, "BAD_REQUEST", t0)
            return self._send(400, {"ok": False, "message": "Bad request", "code": "BAD_REQUEST"})
        ok = 200 <= status < 300
        message = data.get("message") if isinstance(data, dict) else None
        spells_note = data.get("spells") if isinstance(data, dict) else None
        _note_command(body, status, data.get("code") if isinstance(data, Err)
                      else "CLIENT_TIMEOUT" if status == 504 and data is None else None, t0,
                      lcu_message=None if ok or isinstance(data, Err) else message)
        print(f"  command: {str(body.get('type')):<14} → {status}{'' if ok else '  ' + str(message)}")
        res = {"ok": ok, "status": status, "message": message, "spells": spells_note,
               # Set only for messages made by this server; None for client (LCU) messages
               "code": data.get("code") if isinstance(data, Err) else None}
        if status == 504 and data is None:
            # LCU.request's own answer when the client did not reply in time. The message stays empty so app versions
            # that do not know the code keep showing their generic error.
            res["code"] = "CLIENT_TIMEOUT"
        if ok and isinstance(data, dict) and "botsMissing" in data:
            res["botsMissing"] = data["botsMissing"]  # change_pick_type: number of bots that could not be added back
        if isinstance(data, Err):
            if data.get("params"):
                res["params"] = data["params"]
            if data.get("spellsCode"):
                res["spellsCode"] = data["spellsCode"]
                res["spellsParams"] = data.get("spellsParams") or {}
        return self._send(200, res)


def _outcome_wanted():
    """Outcome checks run only while error reports are on (when off, no extra client requests)."""
    st = telemetry.state()
    return bool(st is not None and st.url and st.enabled("errors"))


def _report_unexpected(name, expected, observed, after_ms):
    """The client said "ok" to a command but the expected result was not seen: "action" report (short codes only)."""
    name = re.sub(r"[^a-z0-9_]", "_", name.lower())[:32] or "x"
    telemetry.trail("result", f"{name} unexpected {observed}")
    telemetry.count("cmd.unexpected")
    telemetry.event("action", name, "200 UNEXPECTED_RESULT",
                    context={"action": name, "status": 200, "code": "UNEXPECTED_RESULT",
                             "expected": expected, "observed": observed, "after_ms": after_ms})


OUTCOME = outcome.Checker(lambda path: lcu.get(path), lambda *a: _report_unexpected(*a), wait_event=wait_for_event)


def _note_command(body, status, code, t0, lcu_message=None):
    """Telemetry: a phone command is added to the trail; if it failed (even without a crash) an "action" report goes.
    Nothing but the command name and code is taken from the body (no champion/player ids, no text)."""
    name = re.sub(r"[^a-z0-9_]", "_", str(body.get("type") or "?").lower())[:32] or "x"
    ms = int((time.monotonic() - t0) * 1000)
    ok = 200 <= status < 300
    code = re.sub(r"[^A-Z0-9_]", "", str(code or ""))[:40] or "-"
    telemetry.trail("result", f"{name} {status} {code} {ms}ms")
    telemetry.count("cmd.ok" if ok else "cmd.fail", ms)
    if not ok:
        ctx = {"action": name, "status": status, "code": code, "ms": ms}
        if name == "swap":  # which swap (fixed words only)
            ctx.update({k: str(body.get(k))[:12] for k in ("kind", "op") if isinstance(body.get(k), str)})
        title = f"{status} {code}"
        if lcu_message:
            ctx["lcu_message"] = str(lcu_message)[:200]  # the client's own error text (scrubbed)
            if code == "-":  # no code of our own: the client's text tells errors apart in the reports list
                title = f"{status} {str(lcu_message)[:60]}"
        telemetry.event("action", name, title, context=ctx)


def telemetry_secrets():
    """Values that must never reach an error report: the access key and the client's password, and the names
    that show up in log lines and can identify a person: the computer's name and the phone's device name
    ("Alex's iPhone"). Very short names are left alone (they would blank out ordinary words)."""
    names = [SERVER_NAME, _phone.get("name")] + [d.get("name") for d in PUSH.devices.all()]
    return [ACCESS_KEY, lcu_password()] + sorted({n for n in names if isinstance(n, str) and len(n.strip()) >= 4},
                                                 key=len, reverse=True)


_autopilot_started = False


def make_server(port=None, host="0.0.0.0", background=True):
    """Builds the HTTP server and starts the auto mode loop (once). serve_forever is up to the caller.

    background=False: nothing process-wide is touched; no background loops (auto mode, analysis,
    keep awake) and no diagnostic log (stdout/stderr hook, summary thread). For tests: these loops read
    the module-level lcu/_auto/PUSH every second; they would live for the whole test run and send
    requests to other tests' fake clients (e.g. an extra "accept" POST)."""
    global PORT, _autopilot_started
    if port:
        PORT = int(port)
    if background:
        difflog.install(DATA_DIR, secrets=[ACCESS_KEY],
                        header=f"{server_version()} {sys.platform} python {sys.version.split()[0]} port {PORT}")
        # Error reports / performance summaries (kumanda_telemetry). Sends nothing without a server URL.
        telemetry.install(DATA_DIR, server_version() or "0.0.0", secrets=telemetry_secrets,
                          log_lines=difflog.recent)
        telemetry.set_context_provider(lambda: {"phase": str(difflog.current_phase() or "-")[:40]})
    server = ThreadingHTTPServer((host, PORT), Handler)
    server.daemon_threads = True
    if background and not _autopilot_started:
        _autopilot_started = True
        threading.Thread(target=autopilot_loop, name="autopilot", daemon=True).start()
        threading.Thread(target=analysis_loop, name="analysis", daemon=True).start()
        threading.Thread(target=KEEP_AWAKE.run, args=(time.sleep,),
                         kwargs={"wake": _awake_wake, "interval": keep_awake_interval},
                         name="keep-awake", daemon=True).start()
        threading.Thread(target=EVENTS.run, name="lcu-events", daemon=True).start()
        if FIREWALL.supported:
            threading.Thread(target=firewall_watch, name="firewall", daemon=True).start()
    return server


def push_banner():
    missing = apns.deps_missing()
    if missing:
        return f"off (missing packages: {', '.join(missing)})"
    if not PUSH.config.is_set():
        return "no APNs key (--apns-key, --apns-key-id, --apns-team-id)"
    return f"ready, {len(PUSH.devices)} iPhone(s) registered"


def print_banner(qr=True):
    hosts = lan_hosts()
    ip = hosts[0] if hosts else "127.0.0.1"
    url = pair_url()
    print()
    print("  League Remote is running")
    print("  ─────────────────────────")
    print(f"  Computer:      {SERVER_NAME}")
    print(f"  Address:       {ip}:{PORT}")
    print(f"  Pairing:       {url}")
    print(f"  Notifications: {push_banner()}")
    print()
    if qr and pairing.qr_terminal(url):
        print("  Scan this QR code in the League Remote app.")
    elif qr:
        print("  (For QR: pip install -r requirements.txt)")
    print("  Phone and computer must be on the same Wi-Fi. Press Ctrl+C to stop.")
    print()


def configure_apns_cli(key_path, key_id, team_id):
    """--apns-* flags: saves the configuration (the old key stays if none is given)."""
    try:
        if key_path:
            PUSH.config.save_from_file(os.path.expanduser(key_path), key_id, team_id)
        else:
            PUSH.config.save(key_id, team_id)
    except apns.ConfigError as e:
        print(f"  Could not save the notification key: {PUSH_ERRORS.get(e.code, e.code)} [{e.code}]")
        return False
    missing = apns.deps_missing()
    print(f"  Notification key saved ({PUSH.config.summary()['keyId']}).")
    if missing:
        print(f"  Warning: packages missing for sending notifications: {', '.join(missing)} "
              "(pip install -r requirements.txt)")
    return True


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="League Remote server (headless)")
    ap.add_argument("--port", type=int, default=PORT, help="port to listen on (default: PORT env variable or 8765)")
    ap.add_argument("--no-qr", action="store_true", help="do not draw the QR code in the terminal")
    ap.add_argument("--apns-key", metavar="PATH", help="iPhone notifications: the .p8 key downloaded from "
                    "App Store Connect (copied to the data folder)")
    ap.add_argument("--apns-key-id", metavar="ID", help="Key ID of the APNs key (10 characters)")
    ap.add_argument("--apns-team-id", metavar="ID", help="Apple Developer Team ID (10 characters)")
    args = ap.parse_args(argv)
    if args.apns_key or args.apns_key_id or args.apns_team_id:
        if not configure_apns_cli(args.apns_key, args.apns_key_id, args.apns_team_id):
            return 2
    server = make_server(args.port)
    start_discovery()
    print_banner(qr=not args.no_qr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")


if __name__ == "__main__":
    sys.exit(main())
