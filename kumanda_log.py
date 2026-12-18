"""Diagnostic log: to find out later what happened when, after a problem.

* Every line the server writes to stdout/stderr (commands, notifications, autopilot, errors) also goes to
  DATA_DIR/logs/kumanda.log with a timestamp. The packaged app has no stdout; the file is still written.
* A request summary once a minute: how many requests, which endpoints, average and slowest time, which addresses.
  Shows how often the phone polls (e.g. for an overheating complaint).
* Game phase transitions (Lobby → ChampSelect → ...).

Past 2 MB the file rotates to kumanda.log.1, .2, .3. Secrets such as the access key are never written.
"""

import os
import re
import sys
import threading
import time
from collections import deque

LOG_NAME = "kumanda.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 3
SUMMARY_EVERY = 60

_lock = threading.RLock()
_file = None
_path = None
_secrets = []
_installed = False
_stats = {}
_clients = set()
_UNSET = object()
_phase = _UNSET
_recent = deque(maxlen=200)  # recent lines (telemetry attaches them to error reports as context)


def _stamp(t=None):
    t = time.time() if t is None else t
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"


def redact(text):
    for s in _secrets:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"([?&]k=)[^&\s]+", r"\1***", text)


def _rotate():
    global _file
    try:
        if _file and _file.tell() < MAX_BYTES:
            return
    except (OSError, ValueError):
        pass
    try:
        if _file:
            _file.close()
        for i in range(BACKUPS - 1, 0, -1):
            src = f"{_path}.{i}"
            if os.path.exists(src):
                os.replace(src, f"{_path}.{i + 1}")
        if os.path.exists(_path) and os.path.getsize(_path) >= MAX_BYTES:
            os.replace(_path, f"{_path}.1")
        _file = open(_path, "a", encoding="utf-8")
    except OSError:
        _file = None


def write(line, tag="   "):
    """One log line (with timestamp and tag). Does nothing if not installed."""
    if not _path:
        return
    with _lock:
        _rotate()
        if not _file:
            return
        try:
            text = f"{_stamp()} {tag} {redact(line.rstrip())}"
            _recent.append(text)
            _file.write(text + "\n")
            _file.flush()
        except (OSError, ValueError):
            pass


class _Tee:
    """Replaces stdout/stderr: writes lines to the log and forwards them to the real stream, if any."""

    def __init__(self, stream, tag):
        self.stream, self.tag, self.buf = stream, tag, ""

    def write(self, s):
        if self.stream:
            try:
                self.stream.write(s)
            except (OSError, ValueError):
                pass
        with _lock:
            self.buf += s
            while "\n" in self.buf:
                line, self.buf = self.buf.split("\n", 1)
                if line.strip():
                    write(line.strip(), self.tag)
        return len(s)

    def flush(self):
        if self.stream:
            try:
                self.stream.flush()
            except (OSError, ValueError):
                pass

    def isatty(self):
        return bool(self.stream and getattr(self.stream, "isatty", lambda: False)())

    def __getattr__(self, name):
        return getattr(self.stream, name)


def install(data_dir, secrets=(), header=""):
    """Opens the log and hooks stdout/stderr into it (once). Returns the log file path."""
    global _path, _installed
    with _lock:
        _secrets[:] = [s for s in secrets if s]
        if _installed:
            return _path
        folder = os.path.join(data_dir, "logs")
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            return None
        _path = os.path.join(folder, LOG_NAME)
        _installed = True
        sys.stdout = _Tee(sys.stdout, "   ")
        sys.stderr = _Tee(sys.stderr, "ERR")
    write("=" * 20 + f" started {header}".rstrip(), "---")
    _hook_exceptions()
    threading.Thread(target=_summary_loop, name="log-summary", daemon=True).start()
    return _path


def _hook_exceptions():
    """Uncaught exceptions (main thread and others) go to the log too."""
    import traceback

    old_sys, old_thread = sys.excepthook, threading.excepthook

    def on_sys(t, e, tb):
        write("uncaught error:\n" + "".join(traceback.format_exception(t, e, tb)), "EXC")
        old_sys(t, e, tb)

    def on_thread(args):
        name = getattr(args.thread, "name", "?")
        write(f"thread {name} error:\n"
              + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)), "EXC")
        old_thread(args)

    sys.excepthook, threading.excepthook = on_sys, on_thread


def path():
    return _path


def recent(n=30):
    """The last n log lines (secrets already removed)."""
    with _lock:
        return list(_recent)[-n:]


def note_request(method, route, status, ms, client):
    """Adds a finished HTTP request to the per-minute summary. 5xx and very slow requests are logged at once."""
    if not _path:
        return
    key = f"{method} {route}"
    with _lock:
        s = _stats.setdefault(key, [0, 0.0, 0.0, 0])  # count, total ms, slowest ms, error count
        s[0] += 1
        s[1] += ms
        s[2] = max(s[2], ms)
        if status >= 400:
            s[3] += 1
        if client:
            _clients.add(client)
    if status >= 500 or ms >= 3000:
        write(f"request: {key} → {status} ({ms:.0f} ms, {client})", "REQ")


def summary(reset=True):
    """The latest summary line (for tests and the per-minute loop)."""
    with _lock:
        stats, clients = dict(_stats), sorted(_clients)
        if reset:
            _stats.clear()
            _clients.clear()
    if not stats:
        return None
    total = sum(s[0] for s in stats.values())
    errors = sum(s[3] for s in stats.values())
    slowest = max(stats.items(), key=lambda kv: kv[1][2])
    top = sorted(stats.items(), key=lambda kv: -kv[1][0])[:6]
    parts = ", ".join(f"{k} {s[0]}×{s[1] / s[0]:.0f}ms" for k, s in top)
    return (f"req/min: {total} ({parts}); errors {errors}; slowest {slowest[0]} {slowest[1][2]:.0f} ms; "
            f"clients: {', '.join(clients) or '-'}")


def _summary_loop():
    while True:
        time.sleep(SUMMARY_EVERY)
        line = summary()
        if line:
            write(line, "SUM")


def note_phase(phase):
    """Tracks the game phase; logs on change. Returns the phase unchanged (usable as a wrapper)."""
    global _phase
    if phase != _phase:
        write(f"phase: {'-' if _phase is _UNSET else _phase} → {phase}", "PHS")
        _phase = phase
        try:
            import kumanda_telemetry
            kumanda_telemetry.trail("phase", str(phase))
        except Exception:  # noqa: BLE001 - telemetry must never break the log
            pass
    return phase


def current_phase():
    """The last known game phase (None if none yet)."""
    return None if _phase is _UNSET else _phase
