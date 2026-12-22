"""League Remote - freeze recorder.

If the whole app stops (no Python code runs, e.g. a deadlock between the window library and another thread), nothing
can write a log line. faulthandler's watchdog is a C thread that runs without Python, so it can: a heartbeat thread
keeps pushing its deadline forward, and when the heartbeat stops for `timeout` seconds the watchdog writes where every
thread is stuck into hang.log. At the next start `collect()` moves that into crash.log, which the telemetry module
already reports (paths scrubbed) and which the user can send.

Seen 2026-12-22 on Windows: the app froze for ~36 s when a match was found and Windows reported AppHang.
"""

import faulthandler
import os
import sys
import threading
import time

TIMEOUT = 20  # s without a heartbeat before the stacks are written
BEAT = 5      # s between heartbeats
FILE = "hang.log"
# Written by the heartbeat when it wakes up after a long pause: a frozen app that recovered, or the computer slept.
PAUSE_MARK = "# heartbeat resumed after"

_state = {"file": None, "thread": None, "stop": None}


def start(data_dir, timeout=TIMEOUT, beat=BEAT):
    """Arms the watchdog; returns False if it could not (it never breaks the app)."""
    if _state["thread"] is not None:
        return True
    try:
        os.makedirs(data_dir, exist_ok=True)
        f = open(os.path.join(data_dir, FILE), "a", encoding="utf-8")  # noqa: SIM115 - must stay open for the watchdog
    except OSError:
        return False
    stop = threading.Event()
    _state.update(file=f, stop=stop)

    def heartbeat():
        last = time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            if now - last > timeout:
                try:
                    f.write(f"{PAUSE_MARK} {int(now - last)} s\n")
                    f.flush()
                except (OSError, ValueError):
                    pass
            last = now
            try:
                faulthandler.dump_traceback_later(timeout, repeat=False, file=f, exit=False)
            except (OSError, ValueError, RuntimeError):
                return
            stop.wait(beat)
        faulthandler.cancel_dump_traceback_later()

    t = threading.Thread(target=heartbeat, name="kumanda-hang-watch", daemon=True)
    _state["thread"] = t
    t.start()
    return True


def stop():
    if _state["stop"] is not None:
        _state["stop"].set()
    try:
        faulthandler.cancel_dump_traceback_later()
    except Exception:  # noqa: BLE001
        pass


def collect(data_dir, version="?"):
    """Moves a freeze recorded by the previous run from hang.log into crash.log (as one "--- ... froze" block whose
    last line names the kind). Returns the text moved, or None."""
    path = os.path.join(data_dir, FILE)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(256 * 1024)
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
    except OSError:
        return None
    try:
        open(path, "w").close()
    except OSError:
        pass
    if "Thread " not in text and "Stack (most recent call first)" not in text:
        return None  # only pause marks: nothing was dumped
    kind = "HangOrSleep" if PAUSE_MARK in text else "Hang"
    detail = (f"{text.rstrip()}\n{kind}: League Remote stopped responding for {TIMEOUT} s or more "
              f"(recorded {when})\n")
    try:
        with open(os.path.join(data_dir, "crash.log"), "a", encoding="utf-8") as f:
            f.write(f"--- League Remote {version} ({sys.platform}) froze\n{detail}\n")
    except OSError:
        return None
    return detail
