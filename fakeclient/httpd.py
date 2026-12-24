"""The fake client's servers: the client API over HTTPS with its event stream, and the in-game data service.

    fake = FakeClient().start()         # picks a free port and a password, like the real client at every start
    fake.port, fake.token               # what the desktop finds in the client's process arguments or lockfile
    fake.world.match_found()            # the simulation itself (fakeclient.world.World)
    fake.stop()

Like the real client: HTTPS on 127.0.0.1 with a certificate nobody can verify, HTTP/1.1 with keep-alive, Basic
auth with user `riot`, JSON bodies, and a WebSocket on `/` that speaks the small part of WAMP the client uses.
"""

import base64
import datetime
import hashlib
import json
import os
import queue
import secrets
import socket
import ssl
import struct
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fakeclient import control, live
from fakeclient.world import World

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455
EVENT_TOPIC = "OnJsonApiEvent"
MAX_BODY = 4 * 1024 * 1024
_certificate = None  # (certificate PEM, key PEM): made once per process
_certificate_lock = threading.Lock()


def certificate():
    """A self-signed certificate for 127.0.0.1. Nothing verifies it (the desktop cannot verify the real one
    either); an elliptic curve key because making one is quick."""
    global _certificate
    with _certificate_lock:
        if _certificate is None:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.x509.oid import NameOID
            import ipaddress
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fakeclient")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                    .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=3650))
                    .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                   critical=False)
                    .sign(key, hashes.SHA256()))
            _certificate = (cert.public_bytes(serialization.Encoding.PEM),
                            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        return _certificate


def server_context():
    cert, key = certificate()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # load_cert_chain only takes files.
    folder = tempfile.mkdtemp(prefix="fakeclient-cert-")
    try:
        cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
        with open(cert_path, "wb") as f:
            f.write(cert)
        with open(key_path, "wb") as f:
            f.write(key)
        ctx.load_cert_chain(cert_path, key_path)
    finally:
        for name in ("cert.pem", "key.pem"):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
        os.rmdir(folder)
    return ctx


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ws_frame(opcode, payload=b""):
    """One server frame (servers do not mask)."""
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | opcode, n])
    elif n < 1 << 16:
        head = bytes([0x80 | opcode, 126]) + struct.pack("!H", n)
    else:
        head = bytes([0x80 | opcode, 127]) + struct.pack("!Q", n)
    return head + payload


class TLSServer(ThreadingHTTPServer):
    """An HTTPS server on 127.0.0.1 with one thread per connection."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address, handler, ctx):
        super().__init__(address, handler)
        self.ctx = ctx
        self.connections = set()
        self.connections_lock = threading.Lock()

    def finish_request(self, request, client_address):
        # The TLS handshake runs here, in the connection's own thread: a slow or broken client blocks nobody.
        try:
            request.settimeout(10)
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        with self.connections_lock:
            self.connections.add(tls)
        try:
            self.RequestHandlerClass(tls, client_address, self)
        finally:
            with self.connections_lock:
                self.connections.discard(tls)
            try:
                tls.close()
            except OSError:
                pass

    def handle_error(self, request, client_address):
        pass  # a client that hangs up mid request is normal here

    def close_connections(self):
        with self.connections_lock:
            open_now = list(self.connections)
        for conn in open_now:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LeagueClient"
    sys_version = ""
    timeout = 60  # an idle kept connection is closed after this (the desktop drops its own after 20 s)

    def log_message(self, *args):
        pass

    @property
    def fake(self):
        return self.server.fake

    def _send(self, status, payload=b"", content_type="application/json", extra=()):
        self.send_response(status)
        if payload:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        if payload and self.command != "HEAD":
            self.wfile.write(payload)

    def _authorized(self):
        return secrets.compare_digest(self.headers.get("Authorization", ""), self.fake.auth_header)

    def _serve(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True
            return self._send(400)
        body = self.rfile.read(length) if length else b""
        if not self._authorized():
            # Not in the recordings. 401 is what the desktop treats as "the client restarted with a new password".
            return self._send(401, extra=(("WWW-Authenticate", 'Basic realm="LeagueClient"'),))
        if self.path.startswith(control.PREFIX):
            status, payload = control.handle(self.fake, self.command, self.path, body)
            return self._send(status, payload)
        status, payload, ctype = self.fake.world.handle(self.command, self.path, body)
        self._send(status, payload, ctype)

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self._websocket()
        self._serve()

    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _serve

    # -- event stream --------------------------------------------------------------------------------------------------
    def _websocket(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not self._authorized():
            self.close_connection = True
            return self._send(401, extra=(("WWW-Authenticate", 'Basic realm="LeagueClient"'),))
        if not key or self.path.partition("?")[0] != "/":
            self.close_connection = True
            return self._send(400)
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        if "wamp" in self.headers.get("Sec-WebSocket-Protocol", ""):
            self.send_header("Sec-WebSocket-Protocol", "wamp")
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        _Listener(self.fake, self.connection).run()


class _Listener:
    """One WebSocket connection: reads the client's frames in this thread, sends events from another."""

    def __init__(self, fake, sock):
        self.fake, self.sock = fake, sock
        self.out = queue.Queue()
        self.topics = set()   # WAMP topics subscribed to
        self.open = True
        self.closing = False
        self.pongs = 0

    def on_event(self, uri, message):
        for topic in self.topics:
            if topic == EVENT_TOPIC:
                self.out.put(ws_frame(0x1, message.encode("utf-8")))
            elif topic == EVENT_TOPIC + "_" + uri.strip("/").replace("/", "_"):
                # A subscription to one resource: the same message under that topic's name.
                self.out.put(ws_frame(0x1, message.replace(f'"{EVENT_TOPIC}"', json.dumps(topic), 1).encode("utf-8")))

    def _writer(self):
        while True:
            frame = self.out.get()
            if frame is None:
                if self.closing:
                    # The close frame is out: hang up, so a reader that is blocked on the other side wakes.
                    try:
                        self.sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                return
            try:
                self.sock.sendall(frame)
            except OSError:
                self.open = False
                return

    def close(self, code=1000):
        self.closing = True
        self.out.put(ws_frame(0x8, struct.pack("!H", code)))
        self.out.put(None)

    def ping(self, payload=b"fakeclient"):
        self.out.put(ws_frame(0x9, payload))

    def run(self):
        fake = self.fake
        writer = threading.Thread(target=self._writer, name="fakeclient-ws-writer", daemon=True)
        writer.start()
        fake.world.add_listener(self.on_event)
        with fake.listeners_lock:
            fake.listeners.append(self)
        try:
            self.sock.settimeout(None)
            buf = bytearray()
            parts = None
            while self.open:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while True:
                    frame = self._take(buf)
                    if frame is None:
                        break
                    fin, opcode, payload = frame
                    if opcode == 0x8:
                        self.out.put(ws_frame(0x8, payload[:2]))
                        self.open = False
                        break
                    if opcode == 0x9:
                        self.out.put(ws_frame(0xA, payload))
                    elif opcode == 0xA:
                        self.pongs += 1
                    elif opcode in (0x0, 0x1):
                        parts = (parts or b"") + payload if opcode == 0x0 else payload
                        if fin:
                            self._message(parts)
                            parts = None
        except (OSError, ValueError):
            pass
        finally:
            self.open = False
            fake.world.remove_listener(self.on_event)
            with fake.listeners_lock:
                if self in fake.listeners:
                    fake.listeners.remove(self)
            self.out.put(None)
            writer.join(timeout=2)

    @staticmethod
    def _take(buf):
        """(fin, opcode, payload) of the next whole frame in `buf` (removed from it), or None."""
        if len(buf) < 2:
            return None
        n, i = buf[1] & 0x7F, 2
        if n == 126:
            if len(buf) < 4:
                return None
            n, i = struct.unpack("!H", bytes(buf[2:4]))[0], 4
        elif n == 127:
            if len(buf) < 10:
                return None
            n, i = struct.unpack("!Q", bytes(buf[2:10]))[0], 10
        if n > MAX_BODY:
            raise ValueError("frame too large")
        masked = bool(buf[1] & 0x80)
        if len(buf) < i + (4 if masked else 0) + n:
            return None
        mask = bytes(buf[i:i + 4]) if masked else None
        i += 4 if masked else 0
        payload = bytes(buf[i:i + n])
        if mask:
            payload = bytes(b ^ mask[k % 4] for k, b in enumerate(payload))
        fin, opcode = bool(buf[0] & 0x80), buf[0] & 0x0F
        del buf[:i + n]
        return fin, opcode, payload

    def _message(self, payload):
        """WAMP 1: [5, topic] subscribes, [6, topic] unsubscribes. Everything else is ignored, like the client."""
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        if isinstance(msg, list) and len(msg) >= 2 and isinstance(msg[1], str):
            if msg[0] == 5:
                self.topics.add(msg[1])
            elif msg[0] == 6:
                self.topics.discard(msg[1])


class FakeClient:
    """A world served like the League client serves itself.

    port 0: a free port is chosen (the real client also uses a new port at every start). token None: a random
    password. live_port: port of the in-game data service (0: a free one, None: no such service); the service only
    listens while a game runs, like the real one. Tests must not use the real ports 2999 and 8765."""

    def __init__(self, world=None, port=0, token=None, live_port=0, mode="real", rate=1.0):
        self.world = world or World(mode=mode, rate=rate)
        self.token = token or secrets.token_urlsafe(16).replace("_", "a").replace("-", "b")
        self.auth_header = "Basic " + base64.b64encode(f"riot:{self.token}".encode()).decode()
        self._port = port
        self.port = None
        self.live_port = free_port() if live_port == 0 else live_port
        self.listeners = []
        self.listeners_lock = threading.Lock()
        self._ctx = server_context()
        self._server = None
        self._live = live.LiveService(self.world, self._ctx, self.live_port) if self.live_port is not None else None
        self.stopped = threading.Event()

    # -- life ----------------------------------------------------------------------------------------------------------
    def start(self):
        self._server = TLSServer(("127.0.0.1", self._port), _Handler, self._ctx)
        self._server.fake = self
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, name="fakeclient-http",
                         daemon=True).start()
        if self._live is not None:
            self.world.on_live = self._live.set_up
            self._live.set_up(self.world.live_up())
        return self

    def stop(self, close_world=True):
        """The client closes: nothing listens any more and every open connection drops."""
        self.world.on_live = None
        if self._live is not None:
            self._live.set_up(False)
        for listener in list(self.listeners):
            listener.close(1001)
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.close_connections()
            server.server_close()
        if close_world:
            self.world.close()
        self.stopped.set()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # -- what the desktop looks for ------------------------------------------------------------------------------------
    def credentials(self):
        return self.port, self.token

    def command_line(self):
        """Process arguments like the real client's, as the desktop's process scan reads them."""
        return f'"C:/Riot Games/League of Legends/LeagueClientUx.exe" "--remoting-auth-token={self.token}" ' \
               f'"--app-port={self.port}" "--ux-name=LeagueClientUx"'

    def lockfile_text(self, pid=None):
        return f"LeagueClient:{pid if pid is not None else os.getpid()}:{self.port}:{self.token}:https"

    # -- the event stream, from the server's side ----------------------------------------------------------------------
    def listener_count(self):
        with self.listeners_lock:
            return sum(1 for listener in self.listeners if listener.topics)

    def ping_listeners(self):
        with self.listeners_lock:
            for listener in self.listeners:
                listener.ping()

    def pongs(self):
        with self.listeners_lock:
            return sum(listener.pongs for listener in self.listeners)

    def drop_listeners(self):
        """Closes every event stream (the client does that when it restarts its own services)."""
        with self.listeners_lock:
            for listener in self.listeners:
                listener.close(1001)
