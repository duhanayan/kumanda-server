"""League client event stream: WebSocket frames, handshake, reconnects, and held phone state requests."""
import base64
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_lcu_events as ev  # noqa: E402
import server  # noqa: E402


def server_frame(opcode, payload, fin=True):
    """A frame as the client sends it (not masked)."""
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 1 << 16:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + payload


def event_msg(uri, event_type="Update", data=None):
    return json.dumps([8, "OnJsonApiEvent", {"uri": uri, "eventType": event_type, "data": data}]).encode()


class FrameTest(unittest.TestCase):
    def test_client_frame_is_masked_and_decodes(self):
        f = ev.frame(0x1, b"hello", mask=b"\x01\x02\x03\x04")
        self.assertEqual(f[0], 0x81)
        self.assertEqual(f[1], 0x80 | 5)
        self.assertEqual(f[2:6], b"\x01\x02\x03\x04")
        self.assertEqual(bytes(b ^ f[2 + (i % 4)] for i, b in enumerate(f[6:])), b"hello")
        self.assertEqual(ev.FrameReader().feed(f), [(0x1, b"hello")])  # masked frames are accepted too

    def test_lengths_16_and_64_bit(self):
        for n in (125, 126, 65535, 65536):
            payload = b"x" * n
            self.assertEqual(ev.FrameReader().feed(server_frame(0x1, payload)), [(0x1, payload)])
            self.assertEqual(len(ev.frame(0x2, payload)) - n, {125: 6, 126: 8, 65535: 8, 65536: 14}[n])

    def test_split_reads_and_several_frames_in_one_read(self):
        data = server_frame(0x1, b"one") + server_frame(0x1, b"two" * 100)
        r = ev.FrameReader()
        out = []
        for i in range(0, len(data), 7):
            out += r.feed(data[i:i + 7])
        self.assertEqual(out, [(0x1, b"one"), (0x1, b"two" * 100)])

    def test_fragmented_message_with_ping_between(self):
        r = ev.FrameReader()
        data = server_frame(0x1, b"ab", fin=False) + server_frame(0x9, b"p") + server_frame(0x0, b"cd")
        self.assertEqual(r.feed(data), [(0x9, b"p"), (0x1, b"abcd")])

    def test_continuation_without_start_closes(self):
        with self.assertRaises(ev.StreamClosed):
            ev.FrameReader().feed(server_frame(0x0, b"x"))

    def test_too_large_frame_closes(self):
        head = bytes([0x81, 127]) + struct.pack("!Q", ev.MAX_MESSAGE + 1)
        with self.assertRaises(ev.StreamClosed):
            ev.FrameReader().feed(head)

    def test_accept_key_rfc_example(self):
        self.assertEqual(ev._accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")


class ParseEventTest(unittest.TestCase):
    def test_event(self):
        self.assertEqual(ev.parse_event(event_msg("/lol-lobby/v2/lobby", "Delete").decode()),
                         ("/lol-lobby/v2/lobby", "Delete", None))

    def test_other_messages(self):
        for text in ("[0, \"session\", 1, \"x\"]", "not json", "{}", "[8, \"OnJsonApiEvent\", {\"uri\": 5}]"):
            self.assertIsNone(ev.parse_event(text))

    def test_uri_without_parsing_the_data(self):
        for order in ("uri-first", "uri-last"):
            body = {"uri": "/lol-chat/v1/friends", "eventType": "Update", "data": [{"name": 'x "uri" in text'}]}
            if order == "uri-last":
                body = {"data": body["data"], "eventType": "Update", "uri": body["uri"]}
            msg = json.dumps([8, "OnJsonApiEvent", body], separators=(",", ":")).encode()
            with self.subTest(order=order):
                self.assertEqual(ev.event_uri(msg), (True, "/lol-chat/v1/friends"))
        self.assertEqual(ev.event_uri(b'[0,"session",1,"x"]'), (True, None))
        self.assertEqual(ev.event_uri(event_msg("/a/\u00e7 \\\"q\\\"")), (True, "/a/\u00e7 \\\"q\\\""))  # escapes decoded
        # A second "uri" key in the data: unsure, the caller parses the whole message.
        two = event_msg("/lol-x", data={"uri": "/other"})
        self.assertEqual(ev.event_uri(two), (False, None))
        stream = ev.EventStream(lambda: None, lambda *e: None, with_data=False)
        self.assertEqual(stream._event(two), ("/lol-x", None, None))
        self.assertEqual(stream._event(b"not json"), None)

    def test_uri_only_reading_uses_much_less_cpu_on_a_big_burst(self):
        data = [{"puuid": f"p{i}", "gameName": f"Friend {i}", "lol": {"gameStatus": "inGame", "championId": str(i)},
                 "availability": "chat", "statusMessage": "hello " * 5} for i in range(4000)]
        msg = event_msg("/lol-chat/v1/friends", data=data)  # about 1 MB, like a full friend list update
        full = ev.EventStream(lambda: None, lambda *e: None)
        light = ev.EventStream(lambda: None, lambda *e: None, with_data=False)
        self.assertEqual(light._event(msg)[0], full._event(msg)[0])

        def cost(stream, n=5):
            # perf_counter, best of 3: process_time counts in 15.6 ms steps on Windows, a few steps for both sides
            # made the comparison random; the best run also leaves out other tests' background threads.
            best = float("inf")
            for _ in range(3):
                t0 = time.perf_counter()
                for _ in range(n):
                    stream._event(msg)
                best = min(best, time.perf_counter() - t0)
            return best

        heavy, cheap = cost(full), cost(light)
        print(f"\n  event of {len(msg) // 1024} KiB: full parse {heavy * 200:.2f} ms, uri only {cheap * 200:.2f} ms")
        self.assertLess(cheap * 3, heavy, "reading only the uri should cost a fraction of the full parse")


class FakeSocket:
    """Plays back the client's side: the handshake answer, then the given chunks, then EOF (or blocks)."""

    def __init__(self, chunks, block_at_end=False, accept=None):
        self.chunks = list(chunks)
        self.sent = []
        self.block_at_end = block_at_end
        self.accept = accept
        self.closed = False

    def sendall(self, data):
        self.sent.append(data)
        if data.startswith(b"GET / HTTP/1.1") and self.accept is not None:
            key = [ln.split(": ")[1] for ln in data.decode().split("\r\n") if ln.startswith("Sec-WebSocket-Key")][0]
            answer = self.accept(key)
            self.chunks.insert(0, answer)

    def recv(self, _n):
        if self.closed:
            raise OSError("closed")
        if self.chunks:
            return self.chunks.pop(0)
        if self.block_at_end:
            time.sleep(0.01)
            raise TimeoutError
        return b""

    def settimeout(self, _t):
        pass

    def close(self):
        self.closed = True


def ok_answer(key, extra=b""):
    return (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + ev._accept_key(key).encode() + b"\r\n\r\n" + extra)


class HandshakeTest(unittest.TestCase):
    def test_sends_auth_and_returns_early_bytes(self):
        early = server_frame(0x1, b"[0]")
        sock = FakeSocket([], accept=lambda k: ok_answer(k, early))
        rest = ev.handshake(sock, 1234, "pw")
        self.assertEqual(rest, early)
        req = sock.sent[0].decode()
        self.assertIn("Authorization: Basic " + base64.b64encode(b"riot:pw").decode(), req)
        self.assertIn("Sec-WebSocket-Protocol: wamp", req)

    def test_refused_and_bad_key(self):
        sock = FakeSocket([], accept=lambda k: b"HTTP/1.1 401 Unauthorized\r\n\r\n")
        with self.assertRaises(ev.StreamClosed):
            ev.handshake(sock, 1, "pw")
        sock = FakeSocket([], accept=lambda k: ok_answer("other"))
        with self.assertRaises(ev.StreamClosed):
            ev.handshake(sock, 1, "pw")


class StreamTest(unittest.TestCase):
    def run_stream(self, sockets, creds=(1, "pw"), stop_after=None):
        events, states, logs = [], [], []
        stream = None

        def connect(port, password):
            if not sockets:
                stream.stop()
                raise OSError("no more")
            item = sockets.pop(0)
            if isinstance(item, Exception):
                raise item
            stream._early = b""
            return item

        def sleep(_s):
            if not sockets:
                stream.stop()

        stream = ev.EventStream(lambda: creds, lambda *e: events.append(e), states.append, logs.append,
                                connect=connect, sleep=sleep)
        stream.run()
        return events, states, logs, stream

    def test_events_ping_and_reconnect(self):
        first = FakeSocket([server_frame(0x1, event_msg("/lol-gameflow/v1/gameflow-phase", data="Lobby")),
                            server_frame(0x9, b"hi")])
        second = FakeSocket([server_frame(0x1, event_msg("/lol-lobby/v2/lobby", "Delete"))])
        events, states, _, stream = self.run_stream([first, second])
        self.assertEqual(events, [("/lol-gameflow/v1/gameflow-phase", "Update", "Lobby"),
                                  ("/lol-lobby/v2/lobby", "Delete", None)])
        self.assertEqual(states, [True, False, True, False])
        self.assertEqual(stream.events, 2)
        self.assertTrue(any(s.startswith(bytes([0x8A])) for s in first.sent))  # pong
        self.assertTrue(first.closed and second.closed)

    def test_handler_error_keeps_stream(self):
        sock = FakeSocket([server_frame(0x1, event_msg("/a")), server_frame(0x1, event_msg("/b"))])
        seen = []

        def on_event(uri, *_):
            seen.append(uri)
            if uri == "/a":
                raise ValueError("boom")

        stream = ev.EventStream(lambda: (1, "pw"), on_event, connect=lambda p, pw: sock,
                                sleep=lambda s: stream.stop())
        stream.run()
        self.assertEqual(seen, ["/a", "/b"])

    def test_close_frame_and_connect_failure(self):
        sock = FakeSocket([server_frame(0x8, b""), server_frame(0x1, event_msg("/never"))])
        events, states, logs, _ = self.run_stream([OSError("refused"), sock])
        self.assertEqual(events, [])
        self.assertEqual(states, [True, False])
        self.assertIn("  event stream: cannot connect (OSError)", logs)

    def test_no_client_waits(self):
        calls = []
        stream = None

        def sleep(s):
            calls.append(s)
            stream.stop()

        stream = ev.EventStream(lambda: None, lambda *e: None, connect=mock.Mock(), sleep=sleep)
        stream.run()
        self.assertEqual(calls, [ev.RETRY_SECONDS[-1]])
        stream.connect.assert_not_called()


class WaitForStateTest(unittest.TestCase):
    def setUp(self):
        self.states = [{"phase": "Lobby", "n": 0}]
        patches = [
            mock.patch.object(server, "phone_state", side_effect=lambda: dict(self.states[-1])),
            mock.patch.object(server, "STATE_SETTLE", 0),
            mock.patch.object(server.EVENTS, "connected", True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_answers_at_once_without_since_or_with_a_different_rev(self):
        st = server.wait_for_state("", 6)
        self.assertTrue(st["live"])
        self.assertEqual(st["rev"], server.state_rev({"phase": "Lobby", "n": 0}))
        t0 = time.monotonic()
        self.assertEqual(server.wait_for_state("old", 6)["n"], 0)
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_holds_until_a_change(self):
        rev = server.wait_for_state("", 0)["rev"]

        def change():
            time.sleep(0.2)
            self.states.append({"phase": "Lobby", "n": 1})
            server.notify_change()

        threading.Thread(target=change).start()
        t0 = time.monotonic()
        st = server.wait_for_state(rev, 5)
        self.assertEqual(st["n"], 1)
        self.assertGreater(time.monotonic() - t0, 0.15)
        self.assertLess(time.monotonic() - t0, 2)

    def test_wait_is_capped_and_ends_unchanged(self):
        rev = server.wait_for_state("", 0)["rev"]
        clock = iter([0.0, 0.0, 100.0, 100.0, 100.0])
        with mock.patch.object(server, "phone_state_recheck", lambda st: 0.01):
            st = server.wait_for_state(rev, 999, clock=lambda: next(clock))
        self.assertEqual(st["rev"], rev)

    def test_no_rebuilds_while_held_outside_a_game(self):
        builds = []
        real = server.phone_state.side_effect
        server.phone_state.side_effect = lambda: builds.append(1) or real()
        rev = server.wait_for_state("", 0)["rev"]
        builds.clear()
        with mock.patch.object(server, "STATE_RECHECK", 0.02):
            server.wait_for_state(rev, 0.3)
        self.assertEqual(len(builds), 2, "built at the start and once when the hold ends")
        self.states.append({"phase": "InProgress", "n": 0})
        rev = server.wait_for_state("", 0)["rev"]
        builds.clear()
        with mock.patch.object(server, "STATE_RECHECK", 0.02):
            server.wait_for_state(rev, 0.3)
        # Several rebuilds, not a fixed count: a slow CI runner gets fewer 0.02 s ticks into 0.3 s.
        self.assertGreater(len(builds), 2, "in game the state is rebuilt every STATE_RECHECK")

    def test_ticking_fields_do_not_end_the_wait(self):
        self.assertEqual(server.state_rev({"search": {"timeInQueue": 1, "estimate": 60}}),
                         server.state_rev({"search": {"timeInQueue": 9, "estimate": 60}}))
        self.assertEqual(server.state_rev({"champSelect": {"timeLeft": 30, "x": [1]}}),
                         server.state_rev({"champSelect": {"timeLeft": 12, "x": [1]}}))
        self.assertEqual(server.state_rev({"game": {"loaded": True, "gameTime": 61}}),
                         server.state_rev({"game": {"loaded": True, "gameTime": 75}}))
        self.assertNotEqual(server.state_rev({"game": {"loaded": False, "loadingSeconds": 3}}),
                            server.state_rev({"game": {"loaded": True, "gameTime": 1}}))
        self.assertNotEqual(server.state_rev({"champSelect": {"timeLeft": 30, "x": [1]}}),
                            server.state_rev({"champSelect": {"timeLeft": 30, "x": [2]}}))
        lp = {"penalty": {"lowPriority": {"seconds": 300, "total": 600, "mine": True}}}
        self.assertEqual(server.state_rev(lp), server.state_rev(
            {"penalty": {"lowPriority": {"seconds": 290, "total": 600, "mine": True}}}))
        self.assertNotEqual(server.state_rev(lp), server.state_rev({"penalty": {}}))

    def test_without_stream_answers_at_once(self):
        rev = server.wait_for_state("", 0)["rev"]
        with mock.patch.object(server.EVENTS, "connected", False):
            t0 = time.monotonic()
            st = server.wait_for_state(rev, 6)
        self.assertFalse(st["live"])
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_stream_drop_ends_the_wait(self):
        rev = server.wait_for_state("", 0)["rev"]

        def drop():
            time.sleep(0.2)
            server.EVENTS.connected = False
            server.notify_change()

        threading.Thread(target=drop).start()
        t0 = time.monotonic()
        st = server.wait_for_state(rev, 5)
        self.assertFalse(st["live"])
        self.assertLess(time.monotonic() - t0, 2)

    def test_events_wake_only_their_topics(self):
        before = dict(server._topic_seq)
        server._on_lcu_event("/lol-clash/v1/time", "Update", None)
        server._on_lcu_event("/lol-hovercard/v1/friend-info/x", "Update", None)
        self.assertEqual(server._topic_seq, before)
        server._on_lcu_event("/lol-champ-select/v1/session", "Update", {})
        server._on_lcu_event("/lol-chat/v1/friends/abc", "Update", {})
        server._on_lcu_event("/lol-chat/v1/conversations/x/messages", "Create", {})
        server._on_lcu_event("/lol-chat/v1/conversations/x/messages/m1", "Create", {})
        server._on_lcu_event("/lol-chat/v1/conversations/x", "Update", {"unreadMessageCount": 1})
        after = server._topic_seq
        # champ select + the conversation (unread count); messages themselves do not change the phone state
        self.assertEqual(after["state"] - before["state"], 2)
        self.assertEqual(after["friends"] - before["friends"], 1)
        self.assertEqual(after["chat"] - before["chat"], 3)
        self.assertEqual(after["desktop"], before["desktop"])
        server.notify_change()
        self.assertTrue(all(server._topic_seq[t] > after[t] - 1 for t in server.TOPICS))

    def test_ticking_counters_alone_do_not_wake(self):
        server._ticking_seen.clear()
        search = "/lol-matchmaking/v1/search"
        before = server._topic_seq["state"]
        server._on_lcu_event(search, "Update", {"timeInQueue": 1.0, "estimatedQueueTime": 90, "searchState": "Searching"})
        server._on_lcu_event(search, "Update", {"timeInQueue": 2.0, "estimatedQueueTime": 90, "searchState": "Searching"})
        server._on_lcu_event(search, "Update", {"timeInQueue": 3.0, "estimatedQueueTime": 90, "searchState": "Searching"})
        self.assertEqual(server._topic_seq["state"] - before, 1, "only the first one")
        server._on_lcu_event(search, "Update", {"timeInQueue": 4.0, "estimatedQueueTime": 120, "searchState": "Searching"})
        self.assertEqual(server._topic_seq["state"] - before, 2, "a new estimate is shown")
        server._on_lcu_event(search, "Delete", None)
        self.assertEqual(server._topic_seq["state"] - before, 3)
        rc = "/lol-matchmaking/v1/ready-check"
        server._on_lcu_event(rc, "Update", {"timer": 1, "playerResponse": "None"})
        server._on_lcu_event(rc, "Update", {"timer": 2, "playerResponse": "None"})
        server._on_lcu_event(rc, "Update", {"timer": 3, "playerResponse": "Accepted"})
        self.assertEqual(server._topic_seq["state"] - before, 5)

    def test_ticking_resources_are_read_with_their_data(self):
        stream = ev.EventStream(lambda: None, lambda *e: None, with_data=False, data_for=server.TICKING_URIS)
        self.assertEqual(stream._event(event_msg("/lol-matchmaking/v1/search", data={"timeInQueue": 3})),
                         ("/lol-matchmaking/v1/search", "Update", {"timeInQueue": 3}))
        self.assertEqual(stream._event(event_msg("/lol-lobby/v2/lobby", data={"x": 1})), ("/lol-lobby/v2/lobby", None, None))


class ChangesTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(server.EVENTS, "connected", True)
        p.start()
        self.addCleanup(p.stop)
        mock.patch.object(server, "STATE_SETTLE", 0).start()
        self.addCleanup(mock.patch.stopall)

    def test_unknown_token_reports_everything(self):
        r = server.wait_for_changes(["friends", "chat", "bogus"], "", 6)
        self.assertEqual(r["changed"], ["friends", "chat"])
        self.assertTrue(r["live"])
        self.assertTrue(r["token"].startswith(server.BOOT_ID + "."))
        self.assertEqual(server.wait_for_changes(["friends"], "old.1", 0)["changed"], ["friends"])

    def test_holds_until_its_topic_changes(self):
        token = server.wait_for_changes(["chat"], "", 0)["token"]

        def later():
            time.sleep(0.1)
            server.notify_change("friends")  # another topic: does not end the wait
            time.sleep(0.2)
            server.notify_change("chat")

        threading.Thread(target=later).start()
        t0 = time.monotonic()
        r = server.wait_for_changes(["chat"], token, 5)
        self.assertEqual(r["changed"], ["chat"])
        self.assertGreater(time.monotonic() - t0, 0.25)
        self.assertLess(time.monotonic() - t0, 2)

    def test_times_out_unchanged_and_without_stream_answers_at_once(self):
        token = server.wait_for_changes(["friends"], "", 0)["token"]
        clock = iter([0.0, 100.0, 100.0])
        r = server.wait_for_changes(["friends"], token, 6, clock=lambda: next(clock))
        self.assertEqual((r["changed"], r["token"]), ([], token))
        with mock.patch.object(server.EVENTS, "connected", False):
            t0 = time.monotonic()
            r = server.wait_for_changes(["friends"], token, 6)
        self.assertEqual(r["changed"], [])
        self.assertFalse(r["live"])
        self.assertLess(time.monotonic() - t0, 0.5)


class LoopWaitTest(unittest.TestCase):
    def test_without_stream_sleeps_the_old_interval(self):
        with mock.patch.object(server.EVENTS, "connected", False), mock.patch.object(server.time, "sleep") as sl:
            server.loop_wait(1, 5, seqs=(0,))
        sl.assert_called_once_with(1)

    def test_with_stream_wakes_on_an_event(self):
        with mock.patch.object(server.EVENTS, "connected", True), mock.patch.object(server, "STATE_SETTLE", 0):
            seqs = server.loop_wait(1, 5)  # first call: no counters yet, plain sleep
            threading.Timer(0.1, lambda: server.notify_change("state")).start()
            t0 = time.monotonic()
            server.loop_wait(1, 5, seqs=seqs)
            self.assertLess(time.monotonic() - t0, 1)


if __name__ == "__main__":
    unittest.main()
