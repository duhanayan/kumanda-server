"""The fake client's clock: world time that tests can speed up, freeze or step.

Every timer of the simulated client (queue time, ready check, champion select phases, loading, game clock) runs on
one Clock. `rate` is world seconds per real second: 1.0 is real time, 50 makes a 90 s champion select take under 2 s,
0 freezes the clock so that only `advance()` moves it. `advance(seconds)` steps the clock and runs every timer that
became due, in order, before it returns: a test can ask for the state right after.
"""

import heapq
import itertools
import threading
import time


class Timer:
    __slots__ = ("due", "fn", "args", "cancelled")

    def __init__(self, due, fn, args):
        self.due, self.fn, self.args, self.cancelled = due, fn, args, False

    def cancel(self):
        self.cancelled = True


class Clock:
    def __init__(self, rate=1.0):
        self._lock = threading.Condition()
        self._rate = float(rate)
        self._base = 0.0  # world seconds at `_anchor`
        self._anchor = time.monotonic()
        self._heap = []
        self._order = itertools.count()
        self._closed = False
        self._thread = None

    # -- reading ---------------------------------------------------------------------------------------------------
    def _now(self):
        return self._base + (time.monotonic() - self._anchor) * self._rate

    def now(self):
        """World seconds since the client started."""
        with self._lock:
            return self._now()

    @property
    def rate(self):
        return self._rate

    def set_rate(self, rate):
        with self._lock:
            self._base, self._anchor, self._rate = self._now(), time.monotonic(), max(0.0, float(rate))
            self._lock.notify_all()

    # -- timers ----------------------------------------------------------------------------------------------------
    def call_later(self, delay, fn, *args):
        """Runs fn(*args) once the clock has moved `delay` world seconds on. Returns a handle with cancel()."""
        with self._lock:
            timer = Timer(self._now() + max(0.0, delay), fn, args)
            heapq.heappush(self._heap, (timer.due, next(self._order), timer))
            if self._thread is None and not self._closed:
                self._thread = threading.Thread(target=self._run, name="fakeclient-clock", daemon=True)
                self._thread.start()
            self._lock.notify_all()
            return timer

    def _pop_due(self, limit):
        """The next timer due at or before `limit` (world seconds), or None. Lock held by the caller."""
        while self._heap:
            due, _, timer = self._heap[0]
            if timer.cancelled:
                heapq.heappop(self._heap)
                continue
            if due > limit:
                return None
            heapq.heappop(self._heap)
            return timer
        return None

    def _run(self):
        while True:
            with self._lock:
                if self._closed:
                    return
                timer = self._pop_due(self._now())
                if timer is None:
                    wait = None
                    if self._heap and self._rate > 0:
                        wait = max(0.0, (self._heap[0][0] - self._now()) / self._rate)
                    self._lock.wait(wait if wait is None else min(wait, 1.0))
                    continue
            self._fire(timer)

    @staticmethod
    def _fire(timer):
        try:
            timer.fn(*timer.args)
        except Exception:  # noqa: BLE001 - one broken timer must not stop the clock
            import traceback
            traceback.print_exc()

    def advance(self, seconds):
        """Moves the clock `seconds` on and runs the timers that became due, each at its own time, in this thread."""
        with self._lock:
            target = self._now() + max(0.0, float(seconds))
        while True:
            with self._lock:
                timer = self._pop_due(target)
                if timer is None:
                    self._base, self._anchor = max(target, self._now()), time.monotonic()
                    self._lock.notify_all()
                    return
                # The timer sees the clock at its own due time (timers it starts are measured from there).
                if timer.due > self._now():
                    self._base, self._anchor = timer.due, time.monotonic()
            self._fire(timer)

    def close(self):
        with self._lock:
            self._closed = True
            self._heap.clear()
            self._lock.notify_all()
