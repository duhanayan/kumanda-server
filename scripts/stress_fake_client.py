#!/usr/bin/env python3
"""Stress run: the desktop's real HTTP server and background loops against a fake League client that misbehaves.

    python scripts/stress_fake_client.py [--seconds 120] [--seed 1] [--phones 5] [--commanders 3] [--auto]

Several "phones" read every GET route and send commands (sensible ones and nonsense) at the same time, while a
"director" moves the fake client through its phases out of order, makes it answer errors, stall and send odd
bodies, and the client closes and another one opens every few seconds. Nothing of `server` is stubbed besides what
`fakeclient.testing.Desktop` sets (where the client is) and the keep-awake loop, which is turned off so the run
never touches this computer's sleep settings.

The rule checked: whatever the client does, the phone API never answers 500, no request handler raises and the
background loops (auto mode, analysis) catch no exception. Any of these is printed with its count and the run exits
with 1. `--auto` turns auto mode on (auto accept, picks and bans for every role), so the loop acts by itself.

Requests are random, so a run does not prove there is no such bug; it found one on 2026-12-25 (two state builds
disagreeing about the phase at the end of a match, see `_game_lock` in server.py) in two of four runs of four
minutes. The seed makes the choices repeatable, not the thread timing.

Not part of the unit tests (it takes minutes and its value grows with time): run it after changes to state
building, caching, locks or the request handler.
"""

import argparse
import collections
import http.client
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

GETS = [
    "/api/state", "/api/state", "/api/state", "/api/changes?topics=friends,chat&wait=1", "/api/friends",
    "/api/conversations", "/api/runes", "/api/runes?champion=103&position=MIDDLE", "/api/skins", "/api/analysis",
    "/api/autopilot", "/api/champions", "/api/queues", "/api/spells", "/api/spells?mode=ARAM", "/api/rune-tree",
    "/api/bots", "/api/recent-players", "/api/messages?id=nope", "/api/game-version", "/icon/103", "/icon/999999",
    "/asset?p=/lol-game-data/assets/v1/profile-icons/29.jpg", "/api/hello", "/api/hello/icon", "/api/pair-info",
    "/api/push/status", "/api/nope",
]
TYPES = [
    "create_lobby", "create_custom", "change_pick_type", "start_custom", "leave_lobby", "quit_champselect",
    "positions", "set_slot", "search_start", "search_cancel", "accept", "decline", "hover", "lock", "bench_swap",
    "reroll", "spells", "rune_page", "apply_runes", "save_page", "skin", "bot_add", "bot_remove", "bot_update",
    "send_message", "invite", "invite_answer", "swap", "custom_switch_team", "member_kick", "member_promote",
    "member_invite", "play_again", "nonsense", None,
]
FIELDS = [
    "actionId", "championId", "conversationId", "first", "second", "id", "invitationId", "kind", "op", "pageId",
    "preset", "queueId", "skinId", "spell1", "spell2", "summonerId", "body", "group", "pickType", "settings", "slot",
    "position", "perks", "name", "botUuid", "team", "puuid", "runes", "page",
]
JUNK = [None, 0, -1, 1, 7, 103, 3100, 420, 99999999999, "", "x", "MIDDLE", "blind", [], {}, True, 1.5, "1",
        {"a": 1}, [1, 2]]
GOOD = [
    {"type": "create_lobby", "queueId": 420}, {"type": "create_lobby", "queueId": 450},
    {"type": "create_lobby", "queueId": 480}, {"type": "create_custom", "preset": "sr"},
    {"type": "create_custom", "preset": "aram"}, {"type": "search_start"}, {"type": "search_cancel"},
    {"type": "accept"}, {"type": "decline"}, {"type": "leave_lobby"},
    {"type": "positions", "first": "MIDDLE", "second": "TOP"}, {"type": "hover", "actionId": 1, "championId": 103},
    {"type": "lock", "actionId": 1, "championId": 103}, {"type": "spells", "spell1": 4, "spell2": 14},
    {"type": "start_custom"}, {"type": "play_again"}, {"type": "bot_add", "championId": 1, "team": 200},
    {"type": "reroll"}, {"type": "quit_champselect"}, {"type": "apply_runes"},
]
PHASES = ["None", "Lobby", "Matchmaking", "ReadyCheck", "ChampSelect", "GameStart", "InProgress", "Reconnect",
          "WaitingForStats", "PreEndOfGame", "EndOfGame", "TerminatedInError", "CheckedIntoTournament", "Weird"]
PENALTIES = ["queue_lockout", "low_priority", "ranked_restriction", "ban", "warning", "none"]
FAULT_PATHS = [".*", "gameflow", "champ-select", "lobby", "chat", "summoner", "perks", "matchmaking"]
FAULT_BODIES = [None, {}, [], "x", {"errorCode": "RPC_ERROR", "message": "boom", "httpStatus": 500}]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--phones", type=int, default=5)
    ap.add_argument("--commanders", type=int, default=3)
    ap.add_argument("--auto", action="store_true", help="auto mode on: auto accept, picks and bans for every role")
    args = ap.parse_args(argv)

    os.environ["KUMANDA_DATA_DIR"] = tempfile.mkdtemp(prefix="league-remote-stress-")
    os.environ["KUMANDA_TELEMETRY"] = "off"
    import server
    from fakeclient.httpd import FakeClient
    from fakeclient.testing import Desktop
    from fakeclient.world import World

    out = sys.stdout  # the real one: make_server hooks stdout for the diagnostic log
    rnd = random.Random(args.seed)
    box = {"world": World(mode="real", rate=1.0)}
    box["fake"] = FakeClient(world=box["world"]).start()
    desk = Desktop(server, box["fake"]).start()

    problems, samples, statuses = collections.Counter(), {}, collections.Counter()

    def handler_error(method, path):
        tb = traceback.format_exc()
        key = tb.strip().splitlines()[-1][:160] + " @ " + path
        problems[key] += 1
        samples.setdefault(key, tb)
    server.log_handler_error = handler_error

    loop_errors = collections.Counter()
    auto_log = server.auto_log

    def auto_log_spy(text, code, **params):
        if code == "error":  # the auto mode loop caught an exception
            loop_errors["auto mode: " + str(text)[:200]] += 1
        return auto_log(text, code, **params)
    server.auto_log = auto_log_spy

    def print_spy(*a, **k):
        if a and str(a[0]).startswith("analysis loop:"):  # the analysis loop caught an exception
            loop_errors[str(a[0])[:200]] += 1
        return print(*a, **k)
    server.print = print_spy
    server.KEEP_AWAKE.run = lambda *a, **k: None  # never touch this computer's sleep settings

    # A port of its own, chosen here: `make_server(port=0)` means "the default port", and binding that on loopback
    # next to a running League Remote would take the loopback requests meant for it.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    httpd = server.make_server(port=port, host="127.0.0.1", background=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    server.build_state()
    desk.wait_stream()
    headers = {"X-Key": server.ACCESS_KEY, "X-Kumanda-Device": "stress", "Content-Type": "application/json"}
    stop = threading.Event()
    if args.auto:
        role = {"picks": [{"id": 103, "spells": [4, 14], "runes": "recommended"},
                          {"id": 1, "spells": [], "runes": "none"}], "bans": [238, 157]}
        jungle = {"picks": [{"id": 64, "spells": [4, 11], "runes": "recommended"}], "bans": [238]}
        roles = {r: (jungle if r == "JUNGLE" else role) for r in ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")}
        status, body = server.do_action({"type": "autopilot_save", "settings": {
            "version": 3, "enabled": True, "autoAccept": True, "roles": roles}})
        assert status == 200, body

    def call(method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
        route = path.split("?")[0]
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
            r = conn.getresponse()
            data = r.read()
            statuses[r.status] += 1
            if r.status == 500:
                problems[f"HTTP 500 {method} {route} {data[:120]!r}"] += 1
            return r.status, data
        except Exception as e:  # noqa: BLE001 - a dropped or timed out request is a finding too
            problems[f"no answer {method} {route}: {type(e).__name__}"] += 1
            return 0, b""
        finally:
            conn.close()

    def phone(r):
        rev = ""
        while not stop.is_set():
            path = r.choice(GETS)
            if path == "/api/state" and rev and r.random() < 0.5:
                path = f"/api/state?since={rev}&wait=2"
            status, data = call("GET", path)
            if path.startswith("/api/state") and status == 200:
                try:
                    rev = json.loads(data).get("rev", "")
                except ValueError:
                    problems["state is not JSON"] += 1

    def commander(r):
        while not stop.is_set():
            if r.random() < 0.6:
                body = dict(r.choice(GOOD))
            else:
                body = {"type": r.choice(TYPES)}
                for field in r.sample(FIELDS, r.randint(0, 6)):
                    body[field] = r.choice(JUNK)
            call("POST", "/api/action", body)
            time.sleep(r.random() * 0.05)

    misuse = collections.Counter()

    def director(r):
        def w():
            return box["world"]
        steps = [
            lambda: w().match_found(), lambda: w().ready_check_others("accept"),
            lambda: w().ready_check_others("decline"), lambda: w().advance(r.choice([1, 5, 12, 40])),
            lambda: w().champ_select_others_act(), lambda: w().champ_select_finish(),
            lambda: w().champ_select_someone_dodges(), lambda: w().force_phase(r.choice(PHASES)),
            lambda: w().receive_invitation(), lambda: w().lobby_add_member(),
            lambda: w().set_penalty(r.choice(PENALTIES), seconds=r.choice([0, 60])),
            lambda: w().add_fault(pattern=r.choice(FAULT_PATHS), status=r.choice([None, 500, 404, 503, 400, 204]),
                                  body=r.choice(FAULT_BODIES), delay=r.choice([0, 0, 0.05, 0.3]),
                                  times=r.randint(1, 12)),
            lambda: w().clear_faults(), lambda: w().slow_start(seconds=0.5, requests=5),
        ]
        while not stop.is_set():
            try:
                r.choice(steps)()
            except Exception as e:  # noqa: BLE001 - the fake refusing a step that does not fit its state
                misuse[f"{type(e).__name__}: {str(e)[:80]}"] += 1
            time.sleep(r.random() * 0.25)

    threads = ([threading.Thread(target=phone, args=(random.Random(rnd.random()),), daemon=True)
                for _ in range(args.phones)]
               + [threading.Thread(target=commander, args=(random.Random(rnd.random()),), daemon=True)
                  for _ in range(args.commanders)]
               + [threading.Thread(target=director, args=(random.Random(rnd.random()),), daemon=True)])
    for t in threads:
        t.start()
    started, restarts = time.time(), 0
    while time.time() - started < args.seconds:
        time.sleep(min(rnd.uniform(4, 9), max(0.1, args.seconds - (time.time() - started))))
        if rnd.random() < 0.35:  # the client closes and another one opens
            old = box["fake"]
            desk.point_at(None)
            old.stop()
            time.sleep(rnd.uniform(0.2, 1.5))
            box["world"] = World(mode=rnd.choice(["real", "fixed"]), rate=1.0)
            box["fake"] = FakeClient(world=box["world"]).start()
            desk.point_at(box["fake"])
            restarts += 1
    stop.set()
    for t in threads:
        t.join(timeout=45)
    stuck = sum(t.is_alive() for t in threads)
    if stuck:
        problems[f"{stuck} request threads never finished"] += 1

    def say(text=""):
        out.write(text + "\n")
    say(f"\nseed {args.seed}: {sum(statuses.values())} requests in {args.seconds:.0f} s, the client was replaced "
        f"{restarts} times, {threading.active_count()} threads at the end")
    say(f"answers by status: {dict(sorted(statuses.items()))}")
    for key, n in loop_errors.most_common():
        problems["background loop error, " + key] += n
    if misuse:
        say(f"steps the fake refused (not findings): {dict(misuse.most_common(5))}")
    for key, n in problems.most_common():
        say(f"  {n:5} x {key}")
    for key, tb in list(samples.items())[:10]:
        say(f"----- {key}\n{tb}")
    say("OK: no 500, no handler error, no loop error" if not problems else f"FAILED: {len(problems)} kinds of problem")
    out.flush()
    os._exit(1 if problems else 0)  # the loops and held requests are daemon threads; do not wait for them


if __name__ == "__main__":
    main()
