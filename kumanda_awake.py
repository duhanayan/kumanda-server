"""Keeps the computer from idle-sleeping during the match flow.

While picking a champion from the phone the player does not touch the computer; if it idle-sleeps, the client
disconnects. System sleep is blocked while the client is in queue, ready check, champ select or in game, then released.
The display may still turn off (system sleep only).

- macOS: `caffeinate -i -w <kumanda pid>` (ends by itself if the app quits).
- Windows: `SetThreadExecutionState(ES_SYSTEM_REQUIRED)` resets the idle timer on every check.
"""

import os
import subprocess
import sys
import threading

# Client phases that block sleep (`/lol-gameflow/v1/gameflow-phase`).
AWAKE_PHASES = frozenset({"Matchmaking", "ReadyCheck", "ChampSelect", "GameStart", "InProgress", "Reconnect"})
CHECK_EVERY = 20  # s; enough since the Windows idle timeout is at least 1 min

ES_SYSTEM_REQUIRED = 0x00000001


def should_stay_awake(phase):
    return phase in AWAKE_PHASES


class _MacBackend:
    def __init__(self, popen=subprocess.Popen, pid=None):
        self.popen = popen
        self.pid = pid or os.getpid()
        self.proc = None

    def hold(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = self.popen(["/usr/bin/caffeinate", "-i", "-w", str(self.pid)],  # noqa: S603 (fixed arguments)
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def release(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()


class _WindowsBackend:
    def __init__(self, set_state=None):
        if set_state is None:
            import ctypes  # noqa: PLC0415 (Windows only)

            set_state = ctypes.windll.kernel32.SetThreadExecutionState
        self.set_state = set_state

    def hold(self):
        # No ES_CONTINUOUS: that flag stays tied to the calling thread. The timer is reset on every check instead.
        self.set_state(ES_SYSTEM_REQUIRED)

    def release(self):
        pass  # timer no longer reset; Windows sleeps on its own schedule


def default_backend(plat=None):
    plat = plat or sys.platform
    try:
        if plat == "darwin":
            return _MacBackend()
        if plat.startswith("win"):
            return _WindowsBackend()
    except (OSError, AttributeError):
        return None
    return None


class KeepAwake:
    """`phase()` returns the client phase (None or an exception if the client is closed). `tick()` runs per check."""

    def __init__(self, phase, backend=None, log=print):
        self.phase = phase
        self.backend = backend
        self.log = log
        self.holding = False

    def tick(self):
        try:
            phase = self.phase()
        except Exception:  # noqa: BLE001 - client closed/unreachable: sleep is not blocked
            phase = None
        if self.backend is None:
            return False
        if should_stay_awake(phase):
            self.backend.hold()
            if not self.holding:
                self.holding = True
                self.log(f"  blocking sleep ({phase})")
        elif self.holding:
            self.backend.release()
            self.holding = False
            self.log("  sleep block released")
        return self.holding

    def run(self, sleep, stop=None, wake=None, interval=None):
        """Checks the phase every `interval()` s (CHECK_EVERY by default). `wake`: a threading.Event set when the
        phase may have changed (client event); the next check then runs at once instead of after the interval."""
        stop = stop or threading.Event()
        while not stop.is_set():
            if wake is not None:
                wake.clear()  # before the check: a change during it still ends the next wait
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - a background thread must not take the server down
                self.log(f"sleep block: {e}")
            seconds = CHECK_EVERY
            if interval is not None:
                try:
                    seconds = interval()
                except Exception:  # noqa: BLE001
                    seconds = CHECK_EVERY
            if self.holding:
                seconds = min(seconds, CHECK_EVERY)  # Windows: the idle timer must be reset well within a minute
            if wake is not None:
                wake.wait(seconds)
            else:
                sleep(seconds)
        if self.holding and self.backend is not None:
            self.backend.release()


# --- macOS App Nap ---------------------------------------------------------------------------------------------
# League Remote mostly runs from the menu bar with its window hidden. After a while macOS puts such an app into App Nap:
# timers are deferred, the network listener thread is not woken. Result: the phone's requests wait in a queue,
# the computer looks "gone" on the network, the window opened from the menu bar (loaded from 127.0.0.1) stays blank.
# Declaring an "activity" prevents this. System sleep is still allowed (caffeinate handles it during the match flow).

# NSActivityUserInitiated (0x00FFFFFF) eksi NSActivityIdleSystemSleepDisabled (1 << 20)
NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP = 0x00FFFFFF & ~(1 << 20)

_app_nap_activity = None  # releasing it ends the activity: kept for the app's lifetime


def prevent_app_nap(process_info=None, platform=None):
    """Disables App Nap on macOS (once). True on success. False on other platforms or without PyObjC."""
    global _app_nap_activity
    if (platform or sys.platform) != "darwin":
        return False
    if _app_nap_activity is not None:
        return True
    try:
        if process_info is None:
            import Foundation
            process_info = Foundation.NSProcessInfo.processInfo()
            options = Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep
        else:
            options = NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP
        _app_nap_activity = process_info.beginActivityWithOptions_reason_(
            options, "League Remote serves the phone app on the local network")
    except Exception:  # noqa: BLE001 - the app still works if App Nap cannot be disabled
        return False
    return _app_nap_activity is not None

