"""Helpers for tests that use the fake client.

- `Api`: talks to a fake over HTTPS on one kept connection, like the desktop does.
- `Desktop`: points the desktop's own `server` module at a fake for one test and puts everything back afterwards.
  The module's code is not changed; only what a test may set is set (where the client is, timing constants, a
  fresh event stream object).
"""

import base64
import http.client
import json
import ssl
import threading
import time
from unittest import mock


def _context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class Api:
    def __init__(self, port, token, timeout=10):
        self.port, self.timeout = port, timeout
        self.auth = "Basic " + base64.b64encode(f"riot:{token}".encode()).decode()
        self._ctx = _context()
        self._conn = None

    def request(self, method, path, body=None, auth=True):
        """(status, data): parsed JSON, bytes for anything else, None for an empty body."""
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = self.auth if auth is True else auth
        if payload is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(2):
            if self._conn is None:
                self._conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self._ctx, timeout=self.timeout)
            try:
                self._conn.request(method, path, body=payload, headers=headers)
                r = self._conn.getresponse()
                raw = r.read()
            except (OSError, http.client.HTTPException):
                self.close()
                if attempt:
                    raise
                continue
            if r.will_close:
                self.close()
            if not raw:
                return r.status, None
            if "json" in (r.getheader("Content-Type") or ""):
                return r.status, json.loads(raw)
            return r.status, raw
        raise OSError("unreachable")

    def get(self, path):
        return self.request("GET", path)

    def control(self, name, **args):
        status, data = self.request("POST", f"/__fake/{name}", args)
        if status != 200:
            raise RuntimeError(f"control {name}: {status} {data}")
        return data["result"]

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()


class Desktop:
    """The desktop app's server module, looking at `fake` (a FakeClient or a FakeProcess: anything with `port`,
    `token` and `live_port`).

    discovery "arguments" (default): the desktop's real discovery code runs, and only the operating system's
    process list is replaced by one line that looks like the fake were a League client process. "real": nothing is
    replaced; the fake must really run as a process the desktop can find (tests/test_fakeclient_process.py)."""

    def __init__(self, server, fake=None, discovery="arguments", events=True):
        self.server = server
        self.fake = fake
        self.discovery = discovery
        self.with_events = events
        self._patches = []
        self._saved = {}
        self._thread = None
        self.calls = []  # every request the desktop sent: (method, path, status)

    # -- where the client is -------------------------------------------------------------------------------------------
    def command_lines(self):
        fake = self.fake
        if fake is None or fake.port is None:
            return ""  # the client is closed
        return (f'"C:/Riot Games/League of Legends/LeagueClientUx.exe" "--remoting-auth-token={fake.token}" '
                f'"--app-port={fake.port}" "--ux-name=LeagueClientUx"\n')

    def point_at(self, fake):
        """Another client process (or None: closed) is what the process list shows from now on."""
        self.fake = fake
        if fake is not None and getattr(fake, "live_port", None):
            self.server.LIVE_CLIENT.port = fake.live_port

    def start(self):
        s = self.server
        patch = mock.patch.object
        self._patches = [
            patch(s, "DISCOVER_RETRY_SECONDS", 0.05), patch(s, "DISCOVER_IDLE_RETRY_SECONDS", 0.05),
            patch(s, "LOCKFILE_FALLBACKS", []), patch(s, "_client_exe_dirs", []),
            patch(s, "record_snapshot", lambda session, extra: None),
            # Auto mode as on a fresh installation, whatever earlier tests in this process left behind.
            patch(s, "_auto", s.autopilot.defaults()), patch(s, "_auto_events", type(s._auto_events)(maxlen=30)),
        ]
        if self.discovery == "arguments":
            self._patches += [patch(s, "WINDOWS_FAST_SCAN", False),
                              patch(s, "client_command_lines", self.command_lines)]
        for p in self._patches:
            p.start()
        self._saved = {"live_port": s.LIVE_CLIENT.port, "events": s.EVENTS, "request": s.lcu.request}
        if self.fake is not None and getattr(self.fake, "live_port", None):
            s.LIVE_CLIENT.port = self.fake.live_port
        self.reset()
        original = s.lcu.request

        def logged(method, path, body=None, **kw):
            result = original(method, path, body, **kw)
            self.calls.append((method, path, result[0]))
            return result
        s.lcu.request = logged
        if self.with_events:
            self.start_events()
        return self

    def reset(self):
        """Forgets everything the module remembers about a client (a test starts from nothing)."""
        s = self.server
        s.lcu._forget()
        s.lcu._discover_retry_at = 0
        s.lcu._client_id = None
        s.forget_static_data()
        s._static_misses.clear()
        s._mode_features.update(key=None, value=None)
        s._own_page["id"] = None
        s._qp_owned.update(at=0.0, ids=[])
        s._names.clear()
        s._summoners.clear()
        s._ticking_seen.clear()
        s._last_bans.update(mine=[], theirs=[])
        s.reset_loading_timer()
        s.LIVE_CLIENT.close()

    def start_events(self):
        """A new event stream object like the module's own, with short waits between its attempts."""
        s = self.server
        stop = threading.Event()
        stream = s.lcu_events.EventStream(
            lambda: (s.lcu.port, s.lcu.token) if s.lcu.port and s.lcu.token else None,
            s._on_lcu_event, s._on_stream_state, with_data=False, data_for=s.TICKING_URIS,
            sleep=lambda seconds: stop.wait(min(seconds, 0.03)))
        self._stream_stop = stop
        s.EVENTS = stream
        self._thread = threading.Thread(target=stream.run, name="test-lcu-events", daemon=True)
        self._thread.start()

    def wait_stream(self, connected=True, timeout=3.0):
        """Waits until the event stream is up (or down). The stream connects once a request found the client."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.EVENTS.connected == connected:
                return True
            time.sleep(0.005)
        return False

    def stop(self):
        s = self.server
        if self._thread is not None:
            # EventStream.stop() closes the socket under its reader, which then notices only at its next one second
            # tick. Quicker: raise the stop flag first and let the fake hang up, which wakes the reader at once.
            s.EVENTS._stop.set()
            self._stream_stop.set()
            drop = getattr(self.fake, "drop_listeners", None)
            if drop is not None:
                drop()
            self._thread.join(timeout=0.3)
            s.EVENTS.stop()
            self._thread.join(timeout=3)
            self._thread = None
        if self._saved:
            s.lcu.request = self._saved["request"]
            s.EVENTS = self._saved["events"]
            s.LIVE_CLIENT.close()
            s.LIVE_CLIENT.port = self._saved["live_port"]
            self._saved = {}
        self.reset()
        for p in reversed(self._patches):
            p.stop()
        self._patches = []

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def wait_until(condition, timeout=3.0, step=0.005):
    """True as soon as condition() is true; False after `timeout` real seconds."""
    deadline = time.monotonic() + timeout
    while True:
        if condition():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
