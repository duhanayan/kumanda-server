"""League client event stream (LCU WebSocket, WAMP "OnJsonApiEvent").

The client pushes every change of its REST resources over a local WebSocket: `[8, "OnJsonApiEvent", {"uri": ...,
"eventType": "Create" | "Update" | "Delete", "data": ...}]`. Listening to it lets the server see a change the
moment it happens instead of asking the client again and again.

A small WebSocket client is written here on purpose (standard library only): no new package in the PyInstaller
builds. It only needs what the client uses: TLS to 127.0.0.1 with a self-signed certificate, Basic auth, text
frames, fragmentation, ping/pong and close.

`EventStream.run()` keeps one connection open while the client runs and reconnects after a drop. If the stream is
not available the rest of the server works exactly as before (it asks the client over HTTP).
"""

import base64
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import threading
import time

SUBSCRIBE = [5, "OnJsonApiEvent"]
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455
CONNECT_TIMEOUT = 5  # s
READ_TICK = 1.0  # s: how often a blocked read checks the stop flag
RETRY_SECONDS = (1, 2, 5, 10)  # waits between reconnects (the last one repeats)
MAX_MESSAGE = 32 * 1024 * 1024  # bytes: a larger message means a broken stream


class StreamClosed(Exception):
    pass


def _accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def frame(opcode, payload, mask=None):
    """One client frame (client frames are always masked, RFC 6455 5.3)."""
    mask = mask if mask is not None else os.urandom(4)
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + masked


class FrameReader:
    """Collects bytes and yields whole messages: (opcode, payload). Continuation frames are joined."""

    def __init__(self):
        self.buf = bytearray()
        self._parts = None  # (opcode, [payload, ...]) of a fragmented message
        self._size = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            item = self._next_frame()
            if item is None:
                return out
            fin, opcode, payload = item
            if opcode >= 0x8:  # control frames are never fragmented and may come between fragments
                out.append((opcode, payload))
                continue
            if opcode == 0x0:
                if self._parts is None:
                    raise StreamClosed("continuation without a start")
                self._parts[1].append(payload)
            else:
                self._parts = (opcode, [payload])
                self._size = 0
            self._size += len(payload)
            if self._size > MAX_MESSAGE:
                raise StreamClosed("message too large")
            if fin:
                op, parts = self._parts
                self._parts = None
                out.append((op, b"".join(parts)))

    def _next_frame(self):
        b = self.buf
        if len(b) < 2:
            return None
        fin = bool(b[0] & 0x80)
        opcode = b[0] & 0x0F
        masked = bool(b[1] & 0x80)
        n = b[1] & 0x7F
        i = 2
        if n == 126:
            if len(b) < 4:
                return None
            n = struct.unpack("!H", bytes(b[2:4]))[0]
            i = 4
        elif n == 127:
            if len(b) < 10:
                return None
            n = struct.unpack("!Q", bytes(b[2:10]))[0]
            i = 10
        if n > MAX_MESSAGE:
            raise StreamClosed("frame too large")
        mask = None
        if masked:  # servers do not mask, but accept it anyway
            if len(b) < i + 4:
                return None
            mask = bytes(b[i:i + 4])
            i += 4
        if len(b) < i + n:
            return None
        payload = bytes(b[i:i + n])
        del b[:i + n]
        if mask:
            payload = bytes(x ^ mask[k % 4] for k, x in enumerate(payload))
        return fin, opcode, payload


def parse_event(text):
    """`[8, "OnJsonApiEvent", {...}]` → (uri, eventType, data), or None for other messages."""
    try:
        msg = json.loads(text)
    except ValueError:
        return None
    if not (isinstance(msg, list) and len(msg) >= 3 and msg[0] == 8 and isinstance(msg[2], dict)):
        return None
    ev = msg[2]
    uri = ev.get("uri")
    if not isinstance(uri, str):
        return None
    return uri, ev.get("eventType"), ev.get("data")


_EVENT_HEAD = re.compile(rb'\s*\[\s*8\s*,\s*"OnJsonApiEvent"\s*,\s*\{')
_URI = re.compile(rb'"uri"\s*:\s*"((?:[^"\\]|\\.)*)"')


def event_uri(payload):
    """Only the `uri` of an event message (bytes), without parsing its data: the client sends big bursts (a whole
    friend list, champion select sessions) and the server only needs to know which resource changed.

    Returns (True, uri) for an event, (True, None) for another message, or (False, None) when it cannot tell cheaply
    (a second "uri" key somewhere in the data): then the caller parses the whole message."""
    if not _EVENT_HEAD.match(payload):
        return True, None
    if payload.count(b'"uri"') != 1:
        return False, None
    m = _URI.search(payload)
    if not m:
        return False, None
    try:
        uri = json.loads(b'"' + m.group(1) + b'"')
    except ValueError:
        return False, None
    return True, uri if isinstance(uri, str) else None


class EventStream:
    """Keeps the event stream open while the client runs.

    `credentials()` returns (port, password) or None (client closed). `on_event(uri, event_type, data)` runs on the
    stream thread for every event; `on_state(connected)` when the stream opens or drops. `connect` can be replaced in
    tests (it must return a socket-like object with `sendall`, `recv`, `settimeout` and `close`).
    with_data=False: only the uri is read (event_uri); `on_event` gets (uri, None, None). Far less CPU for listeners
    that read the data over HTTP anyway. `data_for`: uri prefixes whose events are still parsed in full (small
    resources the listener inspects)."""

    def __init__(self, credentials, on_event, on_state=lambda connected: None, log=lambda msg: None,
                 connect=None, sleep=time.sleep, with_data=True, data_for=()):
        self.credentials = credentials
        self.on_event = on_event
        self.on_state = on_state
        self.log = log
        self.connect = connect or self._connect
        self.sleep = sleep
        self.with_data = with_data
        self.data_for = tuple(data_for)
        self.connected = False
        self.events = 0  # total events received (diagnostics)
        self._stop = threading.Event()
        self._sock = None
        self._early = b""  # bytes read together with the handshake answer

    def stop(self):
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def run(self):
        failures = 0
        while not self._stop.is_set():
            found = self.credentials()
            if not found:
                self._wait(RETRY_SECONDS[-1])
                continue
            port, password = found
            try:
                sock = self.connect(port, password)
            except (OSError, StreamClosed) as e:
                failures += 1
                if failures in (1, 10):  # do not fill the log while the client starts
                    self.log(f"  event stream: cannot connect ({type(e).__name__})")
                self._wait(RETRY_SECONDS[min(failures, len(RETRY_SECONDS)) - 1])
                continue
            failures = 0
            self._sock = sock
            self._set_connected(True)
            try:
                self._read(sock)
            except (OSError, StreamClosed) as e:
                if not self._stop.is_set():
                    self.log(f"  event stream: closed ({type(e).__name__})")
            finally:
                self._sock = None
                try:
                    sock.close()
                except OSError:
                    pass
                self._set_connected(False)
            self._wait(RETRY_SECONDS[0])

    def _wait(self, seconds):
        if self.sleep is time.sleep:
            self._stop.wait(seconds)  # stop() ends the wait at once
        else:
            self.sleep(seconds)

    def _set_connected(self, value):
        if self.connected != value:
            self.connected = value
            if value:
                self.log("  event stream: connected")
            try:
                self.on_state(value)
            except Exception as e:  # noqa: BLE001 - a callback error must not kill the stream thread
                self.log(f"  event stream: state callback error: {type(e).__name__}: {e}")

    def _connect(self, port, password):
        ctx = ssl.create_default_context()
        # The client's certificate is self-signed; safe because the connection never leaves 127.0.0.1.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection(("127.0.0.1", port), timeout=CONNECT_TIMEOUT)
        try:
            sock = ctx.wrap_socket(raw, server_hostname="127.0.0.1")
            self._early = handshake(sock, port, password)
            sock.sendall(frame(0x1, json.dumps(SUBSCRIBE).encode()))
            return sock
        except BaseException:
            raw.close()
            raise

    def _read(self, sock):
        reader = FrameReader()
        sock.settimeout(READ_TICK)
        data, self._early = self._early, b""
        while not self._stop.is_set():
            try:
                data = data or sock.recv(65536)
            except (socket.timeout, TimeoutError):
                continue
            if not data:
                raise StreamClosed("closed by the client")
            msgs, data = reader.feed(data), b""
            for opcode, payload in msgs:
                if opcode == 0x9:  # ping
                    sock.sendall(frame(0xA, payload))
                elif opcode == 0x8:
                    raise StreamClosed("close frame")
                elif opcode == 0x1:
                    ev = self._event(payload)
                    if ev is None:
                        continue
                    self.events += 1
                    try:
                        self.on_event(*ev)
                    except Exception as e:  # noqa: BLE001 - one bad event must not drop the stream
                        self.log(f"  event stream: handler error on {ev[0]}: {type(e).__name__}: {e}")


    def _event(self, payload):
        if not self.with_data:
            sure, uri = event_uri(payload)
            if sure and not (uri and self.data_for and uri.startswith(self.data_for)):
                return (uri, None, None) if uri is not None else None
            if sure and uri:
                return parse_event(payload.decode("utf-8", "replace"))
            ev = parse_event(payload.decode("utf-8", "replace"))
            return (ev[0], None, None) if ev else None
        return parse_event(payload.decode("utf-8", "replace"))


def handshake(sock, port, password):
    """HTTP upgrade to WebSocket with Basic auth. Returns bytes already read past the answer (the first frames may
    come in the same packet); raises StreamClosed if the client refuses."""
    key = base64.b64encode(os.urandom(16)).decode()
    auth = base64.b64encode(f"riot:{password}".encode()).decode()
    sock.sendall((
        "GET / HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Protocol: wamp\r\n"
        f"Authorization: Basic {auth}\r\n"
        "\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            raise StreamClosed("no handshake answer")
        head += chunk
        if len(head) > 16384:
            raise StreamClosed("handshake answer too long")
    text, _, rest = head.partition(b"\r\n\r\n")
    lines = text.decode("latin-1").split("\r\n")
    if not lines[0].startswith("HTTP/1.1 101"):
        raise StreamClosed(f"handshake refused: {lines[0][:40]}")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    if headers.get("sec-websocket-accept") != _accept_key(key):
        raise StreamClosed("bad handshake key")
    return rest
