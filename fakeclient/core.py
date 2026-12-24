"""Core of the simulated League client: routing, error bodies, events, the request log and fault injection.

The areas of the client (lobby, queue, champion select, game, runes, chat) are mixin classes in their own modules;
`fakeclient.world.World` puts them together. Each area declares its endpoints with `@route`, which is also where the
endpoint table of the README comes from (`python -m fakeclient routes`).
"""

import copy
import json
import re
import threading
import time
import urllib.parse
import uuid

from fakeclient import clock as clock_mod

# How an endpoint's behavior is known. Shown in the README table.
RECORDED = "recorded"            # checked against the recordings by tests/test_fakeclient_conformance.py
DESCRIBED = "from the API description"  # never recorded: fields and types from the client's own API description
UNVERIFIED = "unverified"        # status or error body is a guess; nothing recorded tells

_PARAM = re.compile(r"\{(\w+)([?*])?\}")


def route(method, template, doc, source=DESCRIBED):
    """Declares a method of the world as the handler of an endpoint. `{name}` matches one path segment, `{name?}`
    also an empty one (the client has paths where an empty segment is an argument error, not "no such path"),
    `{name*}` the rest of the path."""
    def mark(fn):
        fn.__dict__.setdefault("_routes", []).append((method, template, doc, source))
        return fn
    return mark


def _compile(template):
    out, pos = "", 0
    for m in _PARAM.finditer(template):
        out += re.escape(template[pos:m.start()])
        out += f"(?P<{m.group(1)}>{'.+' if m.group(2) == '*' else '[^/]*' if m.group(2) else '[^/]+'})"
        pos = m.end()
    return re.compile(out + re.escape(template[pos:]) + r"/?$")


class Request:
    __slots__ = ("method", "path", "query", "body", "params")

    def __init__(self, method, path, query, body, params):
        self.method, self.path, self.query, self.body, self.params = method, path, query, body, params

    def int_param(self, name):
        try:
            return int(self.params[name])
        except (KeyError, ValueError):
            return None


class Raw:
    """An answer that is already encoded (recorded JSON text served as it was, or an image)."""
    __slots__ = ("status", "payload", "content_type")

    def __init__(self, status, payload, content_type="application/json"):
        self.status = status
        self.payload = payload.encode("utf-8") if isinstance(payload, str) else payload
        self.content_type = content_type


# -- the client's error bodies (exact shapes from the recordings) ------------------------------------------------------
def rpc_error(status, message):
    return status, {"errorCode": "RPC_ERROR", "httpStatus": status, "implementationDetails": {}, "message": message}


def bad_request(message):
    return 400, {"errorCode": "BAD_REQUEST", "httpStatus": 400, "message": message}


def not_found():
    """What the client answers on a path it does not have."""
    return 404, {"errorCode": "RESOURCE_NOT_FOUND", "httpStatus": 404, "message": "Invalid URI format"}


def wrong_method():
    return 405, {"errorCode": "WRONG_METHOD", "httpStatus": 405, "message": "Wrong HTTP method for this URI"}


NO_CONTENT = (204, None)
EVENT_LOG_MAX = 20000
REQUEST_LOG_MAX = 20000


class Core:
    """Routing, events, clock, logs. Areas reach each other through `self`."""

    _table = None  # [(method, regex, attribute name, template, doc, source)], built once per class

    def __init__(self, clock=None, rate=1.0):
        self.lock = threading.RLock()
        self.clock = clock or clock_mod.Clock(rate)
        self.events = []          # [(seq, uri, eventType, JSON text of data)]
        self.event_seq = 0
        self._listeners = []      # callables(uri, text of the whole event message)
        self._emitted = {}        # uri -> JSON text of the data last announced (for "only if it changed")
        self.requests = []        # [{"method", "path", "status", "known"}]
        self.unknown = []         # ["METHOD /path"] of requests no route knows
        self.errors = []          # tracebacks of handlers that raised (a bug of the fake; tests assert it is empty)
        self.faults = []          # [{"method", "pattern", "delay", "status", "body", "times"}]
        self._ids = 1000
        self._routes()

    # -- small helpers -------------------------------------------------------------------------------------------------
    def next_id(self):
        self._ids += 1
        return self._ids

    @staticmethod
    def new_uuid():
        return str(uuid.uuid4())

    @staticmethod
    def epoch_ms():
        """Real wall clock: the client stamps resources with it and the desktop compares with its own clock."""
        return int(time.time() * 1000)

    # -- routes --------------------------------------------------------------------------------------------------------
    @classmethod
    def _routes(cls):
        if cls.__dict__.get("_table") is None:
            table = []
            for name in dir(cls):
                fn = getattr(cls, name, None)
                for method, template, doc, source in getattr(fn, "_routes", ()):
                    table.append((method, _compile(template), name, template, doc, source))
            # Fixed paths before paths with arguments, so "/pages/validate" is not read as page "validate".
            table.sort(key=lambda r: (r[3].count("{"), -len(r[3]), r[3], r[0]))
            cls._table = table
        return cls._table

    @classmethod
    def route_table(cls):
        """[(method, template, doc, source)] sorted by path: the README table."""
        return sorted(((m, t, d, s) for m, _, _, t, d, s in cls._routes()), key=lambda r: (r[1], r[0]))

    def _find(self, method, path):
        """(attribute name, params) of the handler, "method" when the path exists for another method, else None."""
        other = False
        for m, regex, name, _, _, _ in self._table:
            hit = regex.match(path)
            if not hit:
                continue
            if m == method:
                return name, {k: urllib.parse.unquote(v) for k, v in hit.groupdict().items()}
            other = True
        return ("method", None) if other else (None, None)

    def call(self, method, target, body=None):
        """One request to the simulated client, without logging or faults: (status, data or Raw)."""
        path, _, qs = target.partition("?")
        name, params = self._find(method, path)
        if name is None:
            return None
        if name == "method":
            return wrong_method()
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(qs, keep_blank_values=True).items()}
        with self.lock:
            return getattr(self, name)(Request(method, path, query, body, params))

    def read(self, path):
        """Data of a resource as GET would give it, or None when it does not answer 200."""
        answer = self.call("GET", path)
        if answer is None or isinstance(answer, Raw):
            return json.loads(answer.payload) if isinstance(answer, Raw) and answer.status == 200 else None
        status, data = answer
        return data if status == 200 else None

    def handle(self, method, target, raw_body=b""):
        """A request from outside: (status, payload bytes, content type). Logged; faults apply."""
        path = target.partition("?")[0]
        fault = self._take_fault(method, path)
        if fault and fault.get("delay"):
            time.sleep(fault["delay"])  # real seconds: this is the client being slow
        body = None
        if raw_body:
            try:
                body = json.loads(raw_body)
            except ValueError:
                answer = bad_request("Invalid JSON body.")
                return self._finish(method, target, answer, True)
        if fault and fault.get("status"):
            known = self._find(method, path)[0] is not None
            return self._finish(method, target, (fault["status"], fault.get("body")), known)
        try:
            answer = self.call(method, target, body)
        except Exception:  # noqa: BLE001 - a bug of the fake: keep it visible for the test and answer like a crash
            import traceback
            with self.lock:
                self.errors.append(f"{method} {target}\n{traceback.format_exc()}")
            answer = rpc_error(500, "fakeclient: internal error, see World.errors")
        if answer is None:
            with self.lock:
                self.unknown.append(f"{method} {target}")
            return self._finish(method, target, not_found(), False)
        return self._finish(method, target, answer, True)

    def _finish(self, method, target, answer, known):
        if isinstance(answer, Raw):
            status, payload, ctype = answer.status, answer.payload, answer.content_type
        else:
            status, data = answer
            # The client sends no body with 201 and 204, and with a 200 that carries nothing.
            payload = b"" if data is None else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            ctype = "application/json"
        with self.lock:
            self.requests.append({"method": method, "path": target, "status": status, "known": known})
            if len(self.requests) > REQUEST_LOG_MAX:
                del self.requests[:REQUEST_LOG_MAX // 2]
        return status, payload, ctype

    # -- faults --------------------------------------------------------------------------------------------------------
    def add_fault(self, pattern=".*", method=None, delay=0.0, status=None, body=None, times=None):
        """Makes matching requests slow (`delay` real seconds) and/or answer `status` with `body`, `times` times
        (None: until clear_faults). `pattern` is a regular expression searched in the path."""
        with self.lock:
            self.faults.append({"method": method, "pattern": pattern, "delay": float(delay or 0), "status": status,
                                "body": body, "times": times})

    def clear_faults(self):
        with self.lock:
            self.faults.clear()

    def _take_fault(self, method, path):
        with self.lock:
            for f in self.faults:
                if (f["method"] in (None, method)) and re.search(f["pattern"], path):
                    if f["times"] is not None:
                        f["times"] -= 1
                        if f["times"] <= 0:
                            self.faults.remove(f)
                    return dict(f)
        return None

    # -- events --------------------------------------------------------------------------------------------------------
    def add_listener(self, fn):
        with self.lock:
            self._listeners.append(fn)

    def remove_listener(self, fn):
        with self.lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def emit(self, uri, kind="Update", data=None):
        """Announces a change of a resource to every listener, in order."""
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            self.event_seq += 1
            self.events.append((self.event_seq, uri, kind, text))
            if len(self.events) > EVENT_LOG_MAX:
                del self.events[:EVENT_LOG_MAX // 2]
            self._emitted[uri] = None if kind == "Delete" else text
            message = '[8,"OnJsonApiEvent",{"data":%s,"eventType":"%s","uri":%s}]' % (text, kind, json.dumps(uri))
            for fn in list(self._listeners):
                try:
                    fn(uri, message)
                except Exception:  # noqa: BLE001 - a broken listener must not stop the client
                    pass

    def announce(self, uri, kind="Update", only_if_changed=False):
        """Announces a resource with the data GET gives now. A resource that does not answer 200 is not announced
        (with kind "Delete" the data is null, as the client sends it)."""
        if kind == "Delete":
            self.emit(uri, "Delete", None)
            return
        answer = self.call("GET", uri)
        if answer is None:
            return
        if isinstance(answer, Raw):
            if answer.status != 200:
                return
            data = json.loads(answer.payload)
        else:
            status, data = answer
            if status != 200:
                return
        if only_if_changed:
            text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            if self._emitted.get(uri) == text:
                return
        self.emit(uri, kind, data)

    def events_since(self, seq=0):
        """[{"seq", "uri", "eventType", "data"}] of the events after `seq`."""
        with self.lock:
            return [{"seq": s, "uri": u, "eventType": k, "data": json.loads(t)} for s, u, k, t in self.events if s > seq]

    # -- logs ----------------------------------------------------------------------------------------------------------
    def request_log(self):
        with self.lock:
            return copy.deepcopy(self.requests)

    def unknown_paths(self):
        with self.lock:
            return list(self.unknown)

    def clear_logs(self):
        with self.lock:
            self.requests.clear()
            self.unknown.clear()

    def close(self):
        self.clock.close()
