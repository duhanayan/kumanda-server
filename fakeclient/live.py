"""The game's own data service ("live client data"), which a running match serves on port 2999.

The real service exists only while the game program runs: before and after, nothing listens on the port. On the
loading screen it already answers, with a game time of 0 and no events; the `GameStart` event and a running clock
come when the match really starts. That difference is what the desktop uses to tell "loading" from "started".

`LiveService` listens while `World.live_up()` says a game program runs and closes the port otherwise. The answers
are built in `fakeclient.game` from the recorded ones (`recorded.live`). No password, GET only, HTTPS with the same
kind of certificate as the client.
"""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler

from fakeclient import recorded

DEFAULT_PORT = 2999
NOT_FOUND = (404, {"errorCode": "RESOURCE_NOT_FOUND", "httpStatus": 404, "message": "Invalid URI format"})


class LiveHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *args):
        pass

    def do_GET(self):
        path, _, qs = self.path.partition("?")
        world = self.server.world
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(qs).items()}
        with world.lock:
            world.live_requests.append(path)
        if path in ("/swagger/v3/openapi.json", "/swagger/v2/swagger.json"):
            answer = (200, recorded.live("swagger_v3_openapi.json" if "v3" in path else "swagger_v2_swagger.json"))
        elif path.startswith("/liveclientdata/"):
            with world.lock:
                answer = world.live_answer(path[len("/liveclientdata/"):], query)
        else:
            answer = NOT_FOUND
        if answer is None:  # the game closed while this request was on its way
            self.close_connection = True
            answer = NOT_FOUND
        payload = json.dumps(answer[1], ensure_ascii=False).encode()
        self.send_response(answer[0])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class LiveService:
    def __init__(self, world, ctx, port=DEFAULT_PORT):
        self.world, self.ctx, self.port = world, ctx, port
        self.world.live_requests = getattr(world, "live_requests", [])
        self._server = None
        self._wanted = False
        self._lock = threading.Lock()

    def listening(self):
        return self._server is not None

    def set_up(self, up, tries=40):
        """Opens or closes the port. Called by the world whenever the game phase changes."""
        from fakeclient.httpd import TLSServer
        with self._lock:
            self._wanted = up
            if up and self._server is None:
                try:
                    self._server = TLSServer(("127.0.0.1", self.port), LiveHandler, self.ctx)
                except OSError:
                    # The port is still closing from the last game: try again shortly.
                    if tries > 0:
                        retry = threading.Timer(0.05, lambda: self._wanted and self.set_up(True, tries - 1))
                        retry.daemon = True
                        retry.start()
                    return
                self._server.world = self.world
                threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                 name="fakeclient-live", daemon=True).start()
            elif not up and self._server is not None:
                server, self._server = self._server, None

                # From another thread: this may run inside a request of the client API, which must not wait for it.
                def close():
                    server.shutdown()
                    server.close_connections()
                    server.server_close()
                threading.Thread(target=close, name="fakeclient-live-stop", daemon=True).start()
