"""Error reports and performance summaries (League Remote telemetry), desktop side.

Server: telemetry/ (Cloudflare Worker, reports.leagueremote.com). Contract: docs/API.md → "Telemetry".

* Error reports (on by default): uncaught Python errors, endpoint errors (those that reach error.log), crash.log
  left from the previous run, League client (LCU) 5xx/timeouts, updater and push relay errors.
  A repeated error sends one report + a counter.
* Performance summaries (on by default, can be turned off): request times per endpoint (histogram), LCU request
  times, process CPU and memory, startup time, quality counters (client connection lost, League launch time,
  failed commands...). An hourly summary, not raw rows. The partial summary is written to disk every minute;
  if the computer shuts down it is sent on the next launch.
* Setup info (every report): OS version and build, CPU, cores, memory (GB), graphics card and driver,
  motherboard model, WebView and League client version, language. No computer name, no serial number.
* Error reports include the steps before the error (phase changes, commands from the phone and their results,
  client connection): names and codes only. Failed commands go as an "action" report even without a crash.
* Scrubbed before sending: access key, LCU password, file paths with user names, IPs, emails,
  Riot ID (name#tag), PUUID. The server scrubs again.
* Identity: a random install id (not tied to a person); deleted when reports are turned off, a new one when on.
* From source or with KUMANDA_TELEMETRY=off nothing is sent and nothing breaks. Without a network it waits in a
  queue (at most QUEUE_MAX posts), then retries. No error ever reaches the app.

Uses only the standard library (+ certifi if present).
"""

import atexit
import json
import os
import re
import secrets as _secrets
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

# Telemetry server (telemetry/README.md → Deploy). When empty, the client sends nothing.
DEFAULT_URL = "https://reports.leagueremote.com"


def builtin_url(frozen=None):
    """The built-in address applies only to the packaged app: a copy running from source (development, tests) sends
    no reports; set KUMANDA_TELEMETRY=<address> to try it."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    return DEFAULT_URL if frozen else ""


SCHEMA = 1
SETTINGS_NAME = "telemetry.json"
QUEUE_NAME = "telemetry-queue.json"
PARTIAL_NAME = "telemetry-perf.json"  # partial performance summary (survives shutdown)
PENDING_NAME = "telemetry-errors.json"  # errors waiting for their post (survive a kill or a power cut)
QUEUE_MAX = 20
FLUSH_DELAY = 15  # wait this long after a new error (errors arriving together go in one post)
ERROR_EVERY = 300
PERF_EVERY = 3600
# Every minute, so a power cut, a Windows shutdown or a killed process loses at most a minute of the summary.
PARTIAL_EVERY = 60
SAMPLE_EVERY = 60
MAX_PENDING = 30
LOG_LINES = 30
TRAIL_MAX = 60
TRAIL_SEND = 40
TRAIL_KINDS = ("screen", "tap", "action", "phase", "conn", "result", "app")
_TRAIL_RX = re.compile(r"^[A-Za-z0-9 _./:#=<>{}()+-]{1,80}$")
_COUNTER_RX = re.compile(r"^[a-z][a-z0-9_.]{0,47}$")
MAX_COUNTERS = 60
# Histogram bounds (ms): must match LATENCY_BOUNDS in telemetry/src/hist.ts.
LATENCY_BOUNDS = [10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, float("inf")]

DEFAULTS = {"errors": True, "perf": True}

_lock = threading.RLock()
_state = None  # Telemetry instance (once install is called)


# ---------------------------------------------------------------------------
# Scrubbing: same rules as telemetry/src/scrub.ts
# ---------------------------------------------------------------------------
_RULES = [
    (re.compile(r"""([?&#](?:k|key|token|password|pw)=)[^&\s"']+""", re.I), r"\1***"),
    (re.compile(r"""\b(x-key|authorization|cookie|set-cookie)(["']?\s*[:=]\s*["']?)(basic |bearer )?[^\s"',;]+""", re.I),
     r"\1\2\3***"),
    (re.compile(r"""\b(password|passwd|remoting-auth-token|riotclient-auth-token|access[_-]?key)(["']?\s*[:=]\s*["']?)"""
                r"""[^\s"',;]+""", re.I), r"\1\2***"),
    (re.compile(r"riot:[A-Za-z0-9_\-]{8,}"), "riot:***"),
    (re.compile(r"""([A-Za-z]:\\+(?:Users|Documents and Settings)\\+)[^\\/\s"']+""", re.I), r"\1~"),
    (re.compile(r"""(/(?:Users|home)/)[^/\s"']+"""), r"\1~"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
    (re.compile(r"""[^\s#@"'(){}\[\],:;/\\]{2,16}#[A-Za-z0-9]{2,5}\b"""), "<riot-id>"),
    (re.compile(r"\b[A-Za-z0-9_-]{78}\b"), "<puuid>"),
    (re.compile(r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"), "<ip>"),
    (re.compile(r"\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b", re.I), "<ip>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<jwt>"),
    (re.compile(r"\b[0-9a-f]{40,}\b", re.I), "<hex>"),
]


def scrub(text, secrets=()):
    out = str(text)
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    for rx, to in _RULES:
        out = rx.sub(to, out)
    return out


def _is_id(seg):
    """Is the path segment an id (number, UUID, PUUID, chat id `x@pvp.net`, long/mixed string)?"""
    return bool(seg) and (seg.isdigit() or "@" in seg or "%" in seg or len(seg) >= 24
                          or (len(seg) >= 8 and re.search(r"\d", seg) and re.search(r"[A-Za-z]", seg)
                              and not re.fullmatch(r"v\d+", seg)))


def route_name(method, path):
    """`GET /lol-summoner/v1/summoners/123` → `GET /lol-summoner/v1/summoners/{id}`: the query string and ids
    (possibly personal parts such as names, PUUIDs, chat ids) are dropped, only the endpoint name stays."""
    path = path.split("?", 1)[0].split("#", 1)[0] or "/"
    path = "/".join("{id}" if _is_id(p) else p for p in path.split("/"))
    path = re.sub(r"[^A-Za-z0-9_/{}.:@-]", "_", path)[:95]
    return f"{re.sub(r'[^A-Z]', '', method.upper())[:7] or 'GET'} {path}"


def bucket(ms):
    for i, b in enumerate(LATENCY_BOUNDS):
        if ms <= b:
            return i
    return len(LATENCY_BOUNDS) - 1


def _norm_message(msg):
    m = re.sub(r"(['\"]).*?\1", "<s>", str(msg).split("\n", 1)[0])
    return re.sub(r"\d+", "<n>", m)[:160]


# ---------------------------------------------------------------------------
# Process metrics (no new dependencies)
# ---------------------------------------------------------------------------
def rss_mb():
    """The process's current memory use (MB) or None."""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetCurrentProcess.argtypes = []
            # Without a signature the -1 pseudo handle does not fit in an int and the call fails.
            get_info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
            get_info.restype = wintypes.BOOL
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            if get_info(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return pmc.WorkingSetSize / 1048576
            return None
        if sys.platform == "darwin":
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libproc.dylib")
            buf = (ctypes.c_uint64 * 64)()  # rusage_info_v2: 16-byte uuid, then u64 fields
            if lib.proc_pid_rusage(os.getpid(), 2, ctypes.byref(buf)) == 0:
                return buf[2 + 7] / 1048576  # ri_phys_footprint ("Memory" in Activity Monitor)
            return None
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576
    except Exception:  # noqa: BLE001
        return None


def os_version():
    import platform
    if sys.platform == "darwin":
        return platform.mac_ver()[0] or platform.release()
    if sys.platform.startswith("win"):
        return platform.version() or platform.release()
    return platform.release()


def device_model():
    """Computer model: `hw.model` on macOS (MacBookPro18,3), the CPU architecture elsewhere."""
    import platform
    if sys.platform == "darwin":
        try:
            import ctypes
            libc = ctypes.CDLL(None)
            size = ctypes.c_size_t(64)
            buf = ctypes.create_string_buffer(64)
            if libc.sysctlbyname(b"hw.model", buf, ctypes.byref(size), None, 0) == 0:
                return re.sub(r"[^A-Za-z0-9 ,._()+-]", "", buf.value.decode(errors="replace"))[:48] or "mac"
        except Exception:  # noqa: BLE001
            pass
    return re.sub(r"[^A-Za-z0-9 ,._()+-]", "", platform.machine() or "pc")[:48] or "pc"


_HW_RX = re.compile(r"[^A-Za-z0-9 ,._()@+/-]")
_LABEL_RX = re.compile(r"[^A-Za-z0-9 ._()+-]")


def _clean(value, rx, n):
    v = re.sub(r"\s+", " ", rx.sub("", str(value or ""))).strip()[:n].strip()
    return v or None


def _win_reg(path, name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except Exception:  # noqa: BLE001
        return None


def _sysctl(name, numeric=False):
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        if numeric:
            v = ctypes.c_uint64(0)
            size = ctypes.c_size_t(8)
            return v.value if libc.sysctlbyname(name.encode(), ctypes.byref(v), ctypes.byref(size), None, 0) == 0 else None
        size = ctypes.c_size_t(256)
        buf = ctypes.create_string_buffer(256)
        if libc.sysctlbyname(name.encode(), buf, ctypes.byref(size), None, 0) == 0:
            return buf.value.decode(errors="replace")
    except Exception:  # noqa: BLE001
        pass
    return None


def _ram_gb():
    try:
        if sys.platform.startswith("win"):
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
                                                      "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
                                                      "ullAvailExtendedVirtual")]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            if ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
                return round(m.ullTotalPhys / 2**30)
            return None
        if sys.platform == "darwin":
            v = _sysctl("hw.memsize", numeric=True)
            return round(v / 2**30) if v else None
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30)
    except Exception:  # noqa: BLE001
        return None


_GPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_WEBVIEW2 = [r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
             r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"]


def _windows_gpu():
    """The first real graphics card (Microsoft Basic / Remote Display drivers skipped): (name, driver version)."""
    for i in range(8):
        name = _win_reg(f"{_GPU_CLASS}\\{i:04d}", "DriverDesc")
        if not name:
            continue
        if re.search(r"Microsoft|Remote|Virtual|Parsec|Meta", str(name), re.I):
            continue
        return name, _win_reg(f"{_GPU_CLASS}\\{i:04d}", "DriverVersion")
    return None, None


def system_info():
    """Setup info: to split performance and crashes by hardware/version. No identity: no computer name, serial
    number or user name; language is two letters only (no region). Fields that cannot be read are not sent."""
    import locale
    import platform
    info = {"arch": _clean((platform.machine() or "").lower(), re.compile(r"[^a-z0-9_]"), 16),
            "cores": os.cpu_count() or None, "ram_gb": _ram_gb()}
    try:
        lang = (locale.getlocale()[0] or os.environ.get("LANG") or "").split("_")[0].split("-")[0].lower()
    except Exception:  # noqa: BLE001
        lang = ""
    if sys.platform.startswith("win"):
        nt = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        build, ubr = _win_reg(nt, "CurrentBuild"), _win_reg(nt, "UBR")
        gpu, driver = _windows_gpu()
        board = " ".join(str(x) for x in (_win_reg(r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardManufacturer"),
                                          _win_reg(r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardProduct")) if x)
        wv = next((v for v in (_win_reg(k, "pv") for k in _WEBVIEW2) if v and v != "0.0.0.0"), None)
        info.update({
            "os_build": _clean(f"{build}.{ubr}" if build and ubr is not None else build, _LABEL_RX, 32),
            "edition": _clean(" ".join(str(x) for x in (_win_reg(nt, "EditionID"), _win_reg(nt, "DisplayVersion"))
                                       if x), _LABEL_RX, 32),
            "cpu": _clean(_win_reg(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString"),
                          _HW_RX, 64),
            "gpu": _clean(gpu, _HW_RX, 64), "gpu_driver": _clean(driver, re.compile(r"[^0-9.]"), 32),
            "board": _clean(board, _HW_RX, 64), "webview": _clean(f"WebView2 {wv}" if wv else None, _LABEL_RX, 40)})
    elif sys.platform == "darwin":
        info.update({"os_build": _clean(_sysctl("kern.osversion"), _LABEL_RX, 32),
                     "cpu": _clean(_sysctl("machdep.cpu.brand_string"), _HW_RX, 64),
                     "board": _clean(_sysctl("hw.model"), _HW_RX, 64)})
    if re.fullmatch(r"[a-z]{2,3}", lang or ""):
        info["locale"] = lang
    if info.get("gpu_driver") and not re.match(r"[0-9]", info["gpu_driver"]):
        info.pop("gpu_driver")
    return {k: v for k, v in info.items() if v not in (None, "", 0) or k == "ram_gb" and v == 0}


def platform_name():
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


# ---------------------------------------------------------------------------
class Telemetry:
    def __init__(self, data_dir, version, url=None, secrets=(), log_lines=None, opener=None, clock=time.time,
                 env=None):
        env = os.environ if env is None else env
        self.dir = data_dir
        self.version = re.sub(r"[^0-9A-Za-z.+-]", "", version or "0.0.0") or "0.0.0"
        override = (env.get("KUMANDA_TELEMETRY") or "").strip()
        self.url = None if override.lower() == "off" else (override or url or builtin_url() or None)
        if self.url:
            self.url = self.url.rstrip("/")
        self._secrets = secrets  # a list, or a function returning one (since the key can change)
        self.log_lines = log_lines or (lambda n: [])
        self.opener = opener or _open
        self.clock = clock
        self.settings_path = os.path.join(data_dir, SETTINGS_NAME)
        self.queue_path = os.path.join(data_dir, QUEUE_NAME)
        self.partial_path = os.path.join(data_dir, PARTIAL_NAME)
        self.pending_path = os.path.join(data_dir, PENDING_NAME)
        self.system = {}
        self.trail_items = []  # (monotonic, kind, text)
        self.context_provider = None  # context added to every report (e.g. phase)
        self.settings = self._load(self.settings_path, {})
        self.queue = self._load(self.queue_path, [])
        if not isinstance(self.queue, list):
            self.queue = []
        self.pending = {}  # fingerprint → report (with counter)
        # Errors a killed run had not posted yet: they go with the first post of this run.
        restored = self._load(self.pending_path, []) if self.enabled("errors") else []
        for i, r in enumerate(restored[:MAX_PENDING] if isinstance(restored, list) else []):
            if isinstance(r, dict):
                self.pending[("restored", i)] = r
        self._reset_perf()
        self.retry_at = 0
        self.backoff = 60
        self.last_error_flush = clock()
        self.flush_at = clock() + FLUSH_DELAY if self.pending else None
        self.sent = 0
        self.last_status = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    @property
    def secrets(self):
        try:
            values = self._secrets() if callable(self._secrets) else self._secrets
            return [v for v in values if v]
        except Exception:  # noqa: BLE001
            return []

    # --- settings ---
    @staticmethod
    def _load(path, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _save(self, path, data):
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
        except OSError:
            pass

    def enabled(self, kind):
        return bool(self.settings.get(kind, DEFAULTS[kind]))

    def install_id(self):
        iid = self.settings.get("install")
        if not isinstance(iid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", iid):
            iid = _secrets.token_urlsafe(16)
            self.settings["install"] = iid
            self._save(self.settings_path, self.settings)
        return iid

    def configure(self, errors=None, perf=None):
        with _lock:
            if errors is not None:
                self.settings["errors"] = bool(errors)
            if perf is not None:
                self.settings["perf"] = bool(perf)
            if not self.enabled("errors") and not self.enabled("perf"):
                # Both off: the id and pending items are deleted; a new id when turned on again.
                self.settings.pop("install", None)
                self.queue, self.pending = [], {}
                self._save(self.queue_path, self.queue)
            if not self.enabled("errors"):
                self.pending = {}
                self._remove(self.pending_path)
                self.queue = [q for q in self.queue if q.get("path") != "/v1/errors"]
            if not self.enabled("perf"):
                self._reset_perf()
                self._drop_partial()
                self.queue = [q for q in self.queue if q.get("path") != "/v1/perf"]
            self._save(self.settings_path, self.settings)
            self._save(self.queue_path, self.queue)
        return self.status()

    def status(self):
        return {"errors": self.enabled("errors"), "perf": self.enabled("perf"), "active": bool(self.url),
                "queued": len(self.queue), "sent": self.sent}

    def envelope(self):
        env = {"v": SCHEMA, "install": self.install_id(), "app": "desktop", "version": self.version,
               "platform": platform_name(), "os": re.sub(r"[^A-Za-z0-9 ._()-]", "", os_version())[:40] or "?",
               "device": device_model(), "runtime": f"python {sys.version.split()[0]}"}
        if self.system:
            env["system"] = dict(self.system)
        return env

    def set_system(self, key, value):
        """Setup info learned later (e.g. the League client version)."""
        if key == "league":
            value = _clean(value, re.compile(r"[^0-9.]"), 32)
            value = value if value and value[0].isdigit() else None
        with _lock:
            if value:
                self.system[key] = value
            else:
                self.system.pop(key, None)

    # --- trail ---
    def trail(self, kind, message):
        """One line for the steps before an error: names/codes only (phase, command and result, connection)."""
        if kind not in TRAIL_KINDS:
            return
        m = re.sub(r"\s+", " ", scrub(str(message), self.secrets)).strip()[:80]
        if not _TRAIL_RX.fullmatch(m or ""):
            m = re.sub(r"[^A-Za-z0-9 _./:#=<>{}()+-]", "_", m)[:80]
            if not m:
                return
        with _lock:
            self.trail_items.append((time.monotonic(), kind, m))
            del self.trail_items[:-TRAIL_MAX]

    def _trail_for_report(self):
        now = time.monotonic()
        with _lock:
            items = self.trail_items[-TRAIL_SEND:]
        return [{"t": max(0, min(int(now - at), 86400)), "c": c, "m": m} for at, c, m in items]

    # --- counters ---
    def count(self, name, ms=None):
        """Quality counter (sent with the performance summary): how often; with a duration also total and max (ms)."""
        if not self.enabled("perf") or not _COUNTER_RX.fullmatch(name or ""):
            return
        with _lock:
            c = self.counters.get(name)
            if c is None:
                if len(self.counters) >= MAX_COUNTERS:
                    return
                c = self.counters[name] = {"name": name, "n": 0, "sum": 0, "max": 0}
            c["n"] = min(c["n"] + 1, 10_000_000)
            if ms is not None:
                ms = max(0, int(ms))
                c["sum"] = min(c["sum"] + ms, 10**12)
                c["max"] = min(max(c["max"], ms), 10**9)

    # --- errors ---
    def event(self, kind, type_, message="", stack="", fatal=False, context=None, log=True):
        if not self.enabled("errors"):
            return
        type_ = scrub(type_, self.secrets).replace("\n", " ")[:120] or "Error"
        message = scrub(message, self.secrets)[:2000]
        stack = scrub(stack, self.secrets)[-16000:]
        key = (kind, type_, _norm_message(message), _first_frame(stack))
        with _lock:
            p = self.pending.get(key)
            if p:
                p["count"] = min(p["count"] + 1, 10000)
                p["fatal"] = p["fatal"] or bool(fatal)
            elif len(self.pending) < MAX_PENDING:
                base = {}
                if self.context_provider:
                    try:
                        base = dict(self.context_provider() or {})
                    except Exception:  # noqa: BLE001
                        base = {}
                ctx = {k: (scrub(v, self.secrets)[:200] if isinstance(v, str) else v)
                       for k, v in list({**base, **(context or {})}.items())[:16]
                       if re.fullmatch(r"[a-z][a-z0-9_]{0,31}", k) and isinstance(v, (str, int, float, bool))}
                lines = [scrub(x, self.secrets)[:300] for x in self.log_lines(LOG_LINES)] if log else []
                self.pending[key] = {"kind": kind, "fatal": bool(fatal), "at": int(self.clock()), "type": type_,
                                     "message": message, "stack": stack, "context": ctx, "log": lines[-40:],
                                     "count": 1, "trail": self._trail_for_report() if log else []}
            new = p is None and key in self.pending
            snapshot = list(self.pending.values()) if new else None
            if self.flush_at is None:
                self.flush_at = self.clock() + FLUSH_DELAY
        if new:  # a new error is on disk at once (a repeat only raises a counter: not worth a write)
            self._save(self.pending_path, snapshot)
        self._wake.set()

    def exception(self, kind, exc, fatal=False, context=None, tb=None):
        tb = tb if tb is not None else exc.__traceback__
        stack = "".join(traceback.format_exception(type(exc), exc, tb))
        self.event(kind, type(exc).__name__, str(exc), stack, fatal=fatal, context=context)

    def take_crash_log(self):
        """What was added to crash.log since the last read: means the previous run crashed."""
        path = os.path.join(self.dir, "crash.log")
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        offset = self.settings.get("crashOffset", 0)
        if not isinstance(offset, int) or offset > size:
            offset = 0
        if size > offset and self.enabled("errors"):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    f.seek(offset)
                    text = f.read(64 * 1024)
            except OSError:
                text = ""
            for block in [b for b in re.split(r"(?m)^--- ", text) if b.strip()][-5:]:
                head, _, body = block.partition("\n")
                last = [x for x in body.strip().splitlines() if x.strip()]
                type_ = (last[-1].split(":", 1)[0].strip() if last else "crash")[:120] or "crash"
                self.event("crash_log", type_, last[-1] if last else head, body, fatal=True,
                           context={"header": head.strip()[:200]}, log=False)
        self.settings["crashOffset"] = size
        self._save(self.settings_path, self.settings)

    # --- performans ---
    def _reset_perf(self):
        self.requests = {}
        self.cpu = []
        self.rss = []
        self.perf_start = int(self.clock()) if hasattr(self, "clock") else int(time.time())
        self.sessions = 0
        self.startup = []
        self.counters = {}
        self._cpu_last = (time.monotonic(), time.process_time())

    def note_request(self, kind, method, path, ms, ok=True):
        if not self.enabled("perf"):
            return
        name = route_name(method, path)
        with _lock:
            r = self.requests.get((kind, name))
            if r is None:
                if len(self.requests) >= 80:
                    return
                r = self.requests[(kind, name)] = {"count": 0, "errors": 0, "max_ms": 0, "lat": [0] * 11}
            r["count"] += 1
            r["errors"] += 0 if ok else 1
            r["max_ms"] = max(r["max_ms"], int(ms))
            r["lat"][bucket(ms)] += 1

    def note_startup(self, ms):
        with _lock:
            self.sessions = 1
            self.startup.append(int(ms))

    def sample(self):
        """Per-minute CPU (%, sum over all cores) and memory sample."""
        if not self.enabled("perf"):
            return
        wall, cpu = time.monotonic(), time.process_time()
        w0, c0 = self._cpu_last
        self._cpu_last = (wall, cpu)
        if wall - w0 > 1:
            self.cpu.append(max(0.0, (cpu - c0) / (wall - w0) * 100))
        m = rss_mb()
        if m is not None:
            self.rss.append(m)

    def perf_body(self):
        now = int(self.clock())
        with _lock:
            reqs = [{"kind": k, "name": n, **v} for (k, n), v in self.requests.items()]
            if not reqs and not self.cpu and not self.sessions and not self.counters:
                return None
            n = len(self.cpu)
            body = {**self.envelope(),
                    "period": {"start": min(self.perf_start, now), "end": now},
                    "sessions": {"count": self.sessions, "seconds": max(now - self.perf_start, 0),
                                 "start_ms": {"n": len(self.startup), "sum": sum(self.startup),
                                              "max": max(self.startup, default=0)}},
                    "screens": [], "requests": reqs,
                    "counters": [dict(c) for c in self.counters.values()],
                    "process": {"samples": n, "cpu_avg": round(sum(self.cpu) / n, 2) if n else 0,
                                "cpu_max": round(max(self.cpu, default=0), 2),
                                "rss_avg_mb": round(sum(self.rss) / len(self.rss), 1) if self.rss else 0,
                                "rss_max_mb": round(max(self.rss, default=0), 1)} if n else None}
            if body["process"] is None:
                del body["process"]
            if not body["counters"]:
                del body["counters"]
            self._reset_perf()
        return body

    def save_partial(self):
        """Writes the partial summary to disk (survives a shutdown without quitting); the next launch sends it."""
        if not self.enabled("perf"):
            return
        with _lock:
            reqs = [{"kind": k, "name": n, **v} for (k, n), v in self.requests.items()]
            data = {"start": self.perf_start, "end": int(self.clock()), "requests": reqs, "cpu": self.cpu[-1440:],
                    "rss": self.rss[-1440:], "sessions": self.sessions, "startup": self.startup[-50:],
                    "counters": list(self.counters.values())}
        self._save(self.partial_path, data)

    def take_partial(self):
        """Queues the partial summary left from the previous run (once) and deletes the file."""
        data = self._load(self.partial_path, None)
        try:
            os.remove(self.partial_path)
        except OSError:
            pass
        if not isinstance(data, dict) or not self.enabled("perf"):
            return
        try:
            cpu = [float(x) for x in data.get("cpu", [])]
            rss = [float(x) for x in data.get("rss", [])]
            startup = [int(x) for x in data.get("startup", [])]
            start, end = int(data["start"]), int(data["end"])
            reqs = [r for r in data.get("requests", []) if isinstance(r, dict)][:80]
            counters = [c for c in data.get("counters", []) if isinstance(c, dict)][:MAX_COUNTERS]
        except (KeyError, TypeError, ValueError):
            return
        if not reqs and not cpu and not counters:
            return
        now = int(self.clock())
        end = min(max(end, start), now)
        if now - start > 25 * 86400:  # the server rejects anything older than 30 days
            return
        body = {**self.envelope(), "period": {"start": start, "end": end},
                "sessions": {"count": 1 if data.get("sessions") else 0, "seconds": max(end - start, 0),
                             "start_ms": {"n": len(startup), "sum": sum(startup), "max": max(startup, default=0)}},
                "screens": [], "requests": reqs}
        if counters:
            body["counters"] = counters
        if cpu:
            body["process"] = {"samples": len(cpu), "cpu_avg": round(sum(cpu) / len(cpu), 2),
                               "cpu_max": round(max(cpu), 2),
                               "rss_avg_mb": round(sum(rss) / len(rss), 1) if rss else 0,
                               "rss_max_mb": round(max(rss, default=0), 1)}
        self._enqueue("/v1/perf", body)

    def _drop_partial(self):
        self._remove(self.partial_path)

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass

    # --- sending ---
    def _enqueue(self, path, body):
        with _lock:
            self.queue.append({"path": path, "body": body})
            del self.queue[:-QUEUE_MAX]
            self._save(self.queue_path, self.queue)

    def collect(self, perf=False):
        """Queues pending errors (and the performance summary, if asked)."""
        with _lock:
            reports = list(self.pending.values())
            self.pending = {}
            self.flush_at = None
            self.last_error_flush = self.clock()
        for i in range(0, len(reports), 10):
            self._enqueue("/v1/errors", {**self.envelope(), "reports": reports[i:i + 10]})
        if reports:
            self._remove(self.pending_path)  # now in the queue file
        if perf and self.enabled("perf"):
            body = self.perf_body()
            if body:
                self._enqueue("/v1/perf", body)
            self._drop_partial()  # full summary queued: do not send the partial one too

    def send(self):
        """Sends the queue in order. 2xx and permanent errors (400/413/415) leave it; 429/5xx/network errors wait."""
        if not self.url or self.clock() < self.retry_at:
            return
        while True:
            with _lock:
                if not self.queue:
                    return
                item = self.queue[0]
            status, retry_after = self.opener(self.url + item["path"], item["body"])
            self.last_status = status
            with _lock:
                if status is not None and (200 <= status < 300 or status in (400, 404, 405, 413, 415)):
                    if self.queue and self.queue[0] is item:
                        self.queue.pop(0)
                    self.sent += 1 if 200 <= status < 300 else 0
                    self.backoff = 60
                    self._save(self.queue_path, self.queue)
                    continue
                wait = retry_after if retry_after else self.backoff
                self.backoff = min(self.backoff * 2, 6 * 3600)
                self.retry_at = self.clock() + min(wait, 24 * 3600)
                return

    def tick(self):
        """One step of the background loop (tests call it directly)."""
        now = self.clock()
        if self.flush_at is not None and now >= self.flush_at or now - self.last_error_flush >= ERROR_EVERY:
            self.collect(perf=False)
        if self.enabled("perf") and now - self.perf_start >= PERF_EVERY:
            self.collect(perf=True)
        self.send()

    def start(self):
        if self._thread or not self.url:
            return
        self._thread = threading.Thread(target=self._run, name="telemetry", daemon=True)
        self._thread.start()
        atexit.register(self.shutdown)

    def _run(self):
        next_sample = 0.0
        next_partial = time.monotonic() + PARTIAL_EVERY
        while not self._stop.is_set():
            try:
                if time.monotonic() >= next_sample:
                    self.sample()
                    next_sample = time.monotonic() + SAMPLE_EVERY
                if time.monotonic() >= next_partial:
                    self.save_partial()
                    next_partial = time.monotonic() + PARTIAL_EVERY
                self.tick()
            except Exception:  # noqa: BLE001 - telemetry must never take the app down
                pass
            self._wake.wait(FLUSH_DELAY)
            self._wake.clear()

    def shutdown(self):
        """On exit writes pending items to disk (no network wait); they are sent on the next launch."""
        self._stop.set()
        try:
            self.collect(perf=True)
        except Exception:  # noqa: BLE001
            pass


def _first_frame(stack):
    m = re.findall(r'File "([^"]+)", line \d+, in (\S+)', stack)
    return f"{os.path.basename(m[-1][0])}:{m[-1][1]}" if m else ""


_ctx = None


def _open(url, body):
    """POST JSON. Returns (status code, Retry-After seconds); (None, None) on network errors."""
    global _ctx
    if _ctx is None:
        import ssl
        try:
            import certifi
            _ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:  # noqa: BLE001
            _ctx = ssl.create_default_context()
    data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "LeagueRemoteDesktop"})
    try:
        with urllib.request.urlopen(req, timeout=15, context=_ctx if url.startswith("https") else None) as r:
            return r.status, None
    except urllib.error.HTTPError as e:
        try:
            ra = int(e.headers.get("Retry-After") or 0) or None
        except ValueError:
            ra = None
        return e.code, ra
    except Exception:  # noqa: BLE001 - no network, DNS, TLS
        return None, None


# ---------------------------------------------------------------------------
# Module-level interface: all of it is a silent no-op if not installed.
# ---------------------------------------------------------------------------
def install(data_dir, version, secrets=(), log_lines=None, **kw):
    """Once: reads settings, takes over crash.log, hooks uncaught errors, starts the sender thread."""
    global _state
    with _lock:
        if _state is not None:
            return _state
        _state = Telemetry(data_dir, version, secrets=secrets, log_lines=log_lines, **kw)
    if not _state.url:
        return _state  # no address: settings are read/written but nothing is collected and no files are touched
    try:
        _state.system = system_info()
    except Exception:  # noqa: BLE001
        _state.system = {}
    _state.take_crash_log()
    _state.take_partial()
    _hook()
    _state.start()
    return _state


def _hook():
    old_sys, old_thread = sys.excepthook, threading.excepthook

    def on_sys(t, e, tb):
        try:
            if _state and not issubclass(t, KeyboardInterrupt):
                _state.exception("python", e, fatal=True, tb=tb, context={"thread": "main"})
                _state.collect()
        except Exception:  # noqa: BLE001
            pass
        old_sys(t, e, tb)

    def on_thread(args):
        try:
            if _state and args.exc_value is not None:
                _state.exception("python", args.exc_value, tb=args.exc_traceback,
                                 context={"thread": re.sub(r"\d+", "N", getattr(args.thread, "name", "?"))[:40]})
        except Exception:  # noqa: BLE001
            pass
        old_thread(args)

    sys.excepthook, threading.excepthook = on_sys, on_thread


def state():
    return _state


def _active():
    return _state is not None and bool(_state.url)


def event(kind, type_, message="", stack="", fatal=False, context=None):
    if _active():
        try:
            _state.event(kind, type_, message, stack, fatal=fatal, context=context)
        except Exception:  # noqa: BLE001
            pass


def exception(kind, exc, fatal=False, context=None):
    if _active():
        try:
            _state.exception(kind, exc, fatal=fatal, context=context)
        except Exception:  # noqa: BLE001
            pass


def current_exception(kind, context=None):
    """From inside an `except` block: reports the current error."""
    e = sys.exc_info()[1]
    if e is not None:
        exception(kind, e, context=context)


def note_request(kind, method, path, ms, ok=True):
    if _active():
        try:
            _state.note_request(kind, method, path, ms, ok)
        except Exception:  # noqa: BLE001
            pass


def trail(kind, message):
    if _active():
        try:
            _state.trail(kind, message)
        except Exception:  # noqa: BLE001
            pass


def count(name, ms=None):
    if _active():
        try:
            _state.count(name, ms)
        except Exception:  # noqa: BLE001
            pass


def set_system(key, value):
    if _active():
        try:
            _state.set_system(key, value)
        except Exception:  # noqa: BLE001
            pass


def set_context_provider(fn):
    if _state is not None:
        _state.context_provider = fn


def note_startup(ms):
    if _active():
        _state.note_startup(ms)


def status():
    return _state.status() if _state else {"errors": DEFAULTS["errors"], "perf": DEFAULTS["perf"], "active": False,
                                           "queued": 0, "sent": 0}


def configure(errors=None, perf=None):
    return _state.configure(errors, perf) if _state else status()
