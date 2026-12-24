"""The fake League client against recordings of the real one (fakeclient/data/recorded).

Run 1 is replayed write by write: every answer to a write must have the recorded status and body, and at every
step of the walk every recorded read endpoint must answer what the real client answered there. Everything is
compared for equality, except the places listed in TOLERATED, each with its reason. Run 2 is replayed for the
event stream: for every command the fake must announce the same resources, with the same kind of event, as the
real client did, and nothing else under the prefixes that were recorded.

No real client and no network: the fake is served on 127.0.0.1 and asked over HTTPS like the desktop asks.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fakeclient import compare, record, recorded, replay  # noqa: E402
from fakeclient.compare import IGNORE, SHAPE, Rule  # noqa: E402
from fakeclient.httpd import FakeClient  # noqa: E402
from fakeclient.testing import Api  # noqa: E402
from fakeclient.world import World  # noqa: E402

# Every place where the fake's answer may differ from the recorded one. The template part is matched against
# "<endpoint template>@<step>" (for the answer to a write: "<METHOD> <path>@write").
# SHAPE: the value must have the same type and structure, but is a made-up id, a name or a time.
# IGNORE: a real difference that is accepted, with the reason.
# The desktop reads none of the IGNORE places (it reads only `pid` of /lol-chat/v1/me, and the bannable list only
# when the player has a ban to make).
TOLERATED = [
    # -- ids the client makes up per lobby, bot, page or champion select -----------------------------------------------
    Rule(SHAPE, r"\.(partyId|multiUserChatId)", "a new id for every lobby", r"/lol-lobby/v2/lobby"),
    Rule(SHAPE, r"\.mucJwtDto\.channelClaim", "a new id for every lobby", r"/lol-lobby/v2/lobby"),
    Rule(SHAPE, r".*\.(botId|botUuid)", "a new id for every bot", r"/lol-lobby/v2/lobby"),
    Rule(SHAPE, r"(\[\])?\.id", "the client's temporary rune pages get a random id",
         r"/lol-perks/v1/(pages|currentpage)"),
    Rule(SHAPE, r"\.(id|gameId|chatDetails\.multiUserChatId|chatDetails\.mucJwtDto\.channelClaim)",
         "a new id for every champion select", r"/lol-champ-select/v1/session@"),
    Rule(SHAPE, r"\.gameData\.gameId", "the game's id", r"/lol-gameflow/v1/session@"),
    Rule(SHAPE, r"\.lol\.gameId", "the game's id", r"/lol-chat/v1/me@"),
    # -- times -------------------------------------------------------------------------------------------------------
    Rule(SHAPE, r"(\[\])?\.lastModified", "when the page was written", r"/lol-perks/v1/(pages|currentpage)"),
    Rule(SHAPE, r"(\.timer)?\.(internalNowInEpochMs|adjustedTimeLeftInPhase)", "the wall clock and the time left",
         r"/lol-champ-select/v1/session(/timer)?@"),
    Rule(SHAPE, r"\.lol\.timeStamp", "when the status last changed", r"/lol-chat/v1/me@"),
    # -- values the game servers choose ---------------------------------------------------------------------------------
    Rule(SHAPE, r"\.scarcePositions", "which roles are in short supply changes from lobby to lobby",
         r"/lol-lobby/v2/lobby"),
    Rule(SHAPE, r"\.gameConfig\.customLobbyName", "the recording replaced the lobby name (it holds the player's "
         "name) with a made-up one that differs from the player's made-up name", r"/lol-lobby/v2/lobby"),
    # -- accepted differences ---------------------------------------------------------------------------------------------
    Rule(IGNORE, r"\.lol\.(pty|ptyType)", "party data appears in the chat presence some seconds after a lobby was "
         "opened and stays behind the lobby; not simulated", r"/lol-chat/v1/me@"),
    Rule(IGNORE, r"\.lol\.queueId", "in the practice tool lobby the real presence still showed the queue of the "
         "lobby before", r"/lol-chat/v1/me@(16-custom-practice-blind|17-after-custom)"),
    Rule(IGNORE, r"\.lol\.(bannerIdSelected|challengeCrystalLevel|challengePoints|challengeTokensSelected|gameMode|"
         r"isObservable|playerTitleSelected|queueId|regalia)", "right after its start the real client had not "
         "loaded the player's profile into the chat presence yet", r"/lol-chat/v1/me@none"),
    Rule(IGNORE, r"", "the real client answered [] right after the blind pick started (it had not loaded the "
         "list yet)", r"/lol-champ-select/v1/bannable-champion-ids@05-champselect-sr-blind"),
    Rule(SHAPE, r"", "the order of the real list follows no rule I could find; the test checks that the same "
         "champions are in it", r"/lol-champ-select/v1/bannable-champion-ids@06-champselect-sr-blind-hover"),
]
EVENT_PREFIXES = ("/lol-lobby/", "/lol-gameflow/", "/lol-perks/")  # what the recording of the event stream kept


class Recorded(unittest.TestCase):
    """A fake client served over HTTPS and a connection to it."""

    def setUp(self):
        self.fake = FakeClient(world=World(rate=0), live_port=None).start()
        self.addCleanup(self.fake.stop)
        self.api = Api(self.fake.port, self.fake.token)
        self.addCleanup(self.api.close)
        self.world = self.fake.world
        self.problems = []
        self.compared = 0

    def request(self, method, path, body):
        return self.api.request(method, replay.quote_path(path), body)

    def check(self, where, want, got):
        """Status first; the body only when the status is right."""
        self.compared += 1
        (want_status, want_body), (status, body) = want, got
        if status != want_status:
            self.problems.append(f"{where}: status {want_status} expected, got {status} {str(body)[:120]}")
            return
        if want_body == body:
            return
        for d in compare.differences(want_body, body, TOLERATED, where):
            self.problems.append(f"{where}: {d}")

    def check_step(self, step, reads):
        for template, path, want, got in reads:
            if want is not None:
                self.check(f"{template}@{step}", want, got)
                if template.endswith("bannable-champion-ids") and want[0] == 200 and want[1]:
                    self.assertEqual(sorted(want[1]), sorted(got[1]), "the same champions are bannable")

    def assert_no_problems(self):
        self.assertEqual(self.world.unknown_paths(), [], "every path asked is one the fake knows")
        if self.problems:
            self.fail(f"{len(self.problems)} differences from the real client:\n" + "\n".join(self.problems[:60]))


class ReplayOfTheRecordedWalk(Recorded):
    def test_every_write_and_every_read_of_run1_answers_like_the_real_client(self):
        walk = replay.Replay(self.request, "run1")
        # A client that just started, before anything was done with it.
        self.check_step("none", walk.read_all("none"))
        first_start = True
        for kind, what, items in walk.walk():
            if kind == "action":
                for entry, got in items:
                    self.check(f"{entry['method']} {entry['path']}@write", (entry["status"], entry["answer"]), got)
            elif what == "01-start" and first_start:
                # The walk was two runs of the tool; only the second one's "01-start" recording was kept. The reads
                # are still made: on the real client they have side effects (see fakeclient/perks.py).
                first_start = False
                for _ in items:
                    pass
            else:
                self.check_step(what, items)
        self.assertEqual(walk._next, len(walk.trace), "every recorded write was sent")

        # What the real client did after the walk (the League client's own behavior, see the notes: findings, "Behavior of the League client itself"): the custom game whose champion select was "left"
        # started when its timer ran out, with the champion that was hovered. The game program was then closed.
        self.assertEqual(self.world.phase, "None")
        self.world.advance(self.world.timings["blind"] + self.world.timings["custom_finalization"] + 5)
        self.assertIn(self.world.phase, ("GameStart", "InProgress"), "the game the player left has started")
        self.world.game_loaded()
        self.world.game_process_gone()
        self.check_step("ingame-reconnect", walk.read_all("ingame-reconnect"))
        # About four minutes later the game ended by itself.
        self.world.advance(self.world.timings["reconnect_until_end"] + 1)
        self.check_step("end-02-None", walk.read_all("end-02-None"))
        self.assertGreater(self.compared, 2000)
        self.assert_no_problems()

    def test_every_tolerated_difference_is_still_needed(self):
        walk = replay.Replay(self.request, "run1")
        self.check_step("none", walk.read_all("none"))
        for kind, what, items in walk.walk():
            if kind == "action":
                for entry, got in items:
                    self.check(f"{entry['method']} {entry['path']}@write", (entry["status"], entry["answer"]), got)
            else:
                self.check_step(what, items)
        self.world.advance(200)
        self.world.game_process_gone()
        self.check_step("ingame-reconnect", walk.read_all("ingame-reconnect"))
        self.assertEqual(compare.unused(TOLERATED), [], "a rule nothing needs must be removed from TOLERATED")

    def test_binary_assets_are_images(self):
        status, png = self.request("GET", "/lol-game-data/assets/v1/champion-icons/1.png", None)
        self.assertEqual((status, png[:8]), (200, b"\x89PNG\r\n\x1a\n"))
        status, jpg = self.request("GET", "/lol-game-data/assets/v1/profile-icons/29.jpg", None)
        self.assertEqual((status, jpg[:3]), (200, b"\xff\xd8\xff"))
        status, body = self.request("GET", "/lol-game-data/assets/v1/champion-icons/999999.png", None)
        self.assertEqual((status, body["errorCode"]), (404, "RESOURCE_NOT_FOUND"))

    def test_every_recorded_read_endpoint_is_a_known_route(self):
        known = {(m, t.split("?")[0]) for m, t, _, _ in World.route_table()}
        for template in record.READS:
            path = record.fill(template, {"summonerId": 1, "puuid": "p", "summonerIds": "[1]", "conversationId": "c",
                                          "gameId": 1, "championId": 1})
            self.assertIsNotNone(self.world._find("GET", path.split("?")[0])[0], template)
        self.assertGreater(len(known), 90)


class EventStreamOfTheRecordedWalk(Recorded):
    def events_of(self, since):
        return {(e["uri"], e["eventType"]) for e in self.world.events_since(since) if e["uri"].startswith(EVENT_PREFIXES)}

    def test_every_command_of_run2_announces_what_the_real_client_announced(self):
        # The state run 2 started from: the role preferences of the recorded first lobby, and the temporary rune
        # page the client had already made for the recorder's reads.
        self.world.configure(position_prefs=["FILL", "UNSELECTED"])
        self.request("GET", "/lol-perks/v1/quick-play-selections/champion/1/position/MIDDLE", None)
        walk = replay.Replay(self.request, "run2")
        segments = replay.segment_events("run2")
        self.assertEqual(sum(len(events) for _, _, events in segments), len(recorded.events("run2")))
        index = 0
        before = self.world.event_seq  # the writes of a command are sent before the walk hands it over
        for kind, what, items in walk.walk():
            if kind == "action":
                for entry, got in items:
                    self.check(f"{entry['method']} {entry['path']}@write", (entry["status"], entry["answer"]), got)
            else:
                # The reads are made for their side effects. Their answers are compared in run 1 (run 2 was recorded
                # on another day: its match history and the like differ).
                for _ in items:
                    pass
            seg_kind, seg_what, events = segments[index]
            index += 1
            self.assertEqual((seg_kind, seg_what), (kind, what))
            want = {(e["uri"], e["eventType"]) for e in events if e["uri"].startswith(EVENT_PREFIXES)}
            got = self.events_of(before)
            before = self.world.event_seq
            label = what if kind == "step" else f"{what.get('type')} {what.get('queueId') or what.get('first') or ''}"
            for uri, event_type in sorted(want - got):
                self.problems.append(f"events of {label}: missing {event_type} {uri}")
            for uri, event_type in sorted(got - want):
                self.problems.append(f"events of {label}: the real client did not send {event_type} {uri}")
        self.assert_no_problems()

    def test_the_order_of_a_lobby_being_made_and_left(self):
        """Order matters to a listener that reads on the first event: the phase is announced before the lobby
        exists, and when leaving the phase changes before the lobby is deleted (as recorded)."""
        self.world.configure(position_prefs=["FILL", "UNSELECTED"])
        self.request("POST", "/lol-lobby/v2/lobby", {"queueId": 420})
        uris = [(e["uri"], e["eventType"]) for e in self.world.events_since(0)]
        real = [(e["uri"], e["eventType"]) for e in replay.segment_events("run2")[1][2]]
        for seq in (uris, real):
            self.assertLess(seq.index(("/lol-gameflow/v1/gameflow-phase", "Update")),
                            seq.index(("/lol-lobby/v2/lobby", "Create")))
            self.assertLess(seq.index(("/lol-lobby/v2/lobby", "Create")),
                            seq.index(("/lol-lobby/v2/lobby/members", "Create")))
        self.assertEqual([u for u in uris if u[1] == "Create"], [u for u in real if u[1] == "Create"])
        before = self.world.event_seq
        self.request("DELETE", "/lol-lobby/v2/lobby", None)
        left = [(e["uri"], e["eventType"]) for e in self.world.events_since(before) if e["uri"].startswith(EVENT_PREFIXES)]
        leave = next(events for kind, what, events in replay.segment_events("run2")
                     if kind == "action" and what["type"] == "leave_lobby")
        real_left = [(e["uri"], e["eventType"]) for e in leave]
        self.assertEqual(left, real_left, "leaving a lobby announces exactly the recorded sequence")
        self.assertEqual(self.world.events_since(before)[-1]["uri"].startswith("/lol-"), True)

    def test_recorded_event_payloads_have_the_same_shape(self):
        """The data inside the events of the first lobby: same fields and types as the real client sent."""
        self.world.configure(position_prefs=["FILL", "UNSELECTED"])
        self.request("POST", "/lol-lobby/v2/lobby", {"queueId": 420})
        real = {}
        for e in replay.segment_events("run2")[1][2]:
            real.setdefault((e["uri"], e["eventType"]), e["data"])
        seen = set()
        for e in self.world.events_since(0):
            key = (e["uri"], e["eventType"])
            if key in real and key not in seen:
                seen.add(key)
                everything = [Rule(SHAPE, r"", "payloads are compared by shape here")]
                for d in compare.differences(real[key], e["data"], everything, e["uri"]):
                    self.problems.append(f"event {key}: {d}")
        self.assertEqual(seen, set(real))
        self.assert_no_problems()


# Every write the desktop sends (server.py and kumanda_outcome.py: `lcu.request(` with a method other than GET),
# with an example path. A new one in the desktop must be added here and to the fake.
DESKTOP_WRITES = [
    ("POST", "/lol-lobby/v2/lobby"), ("DELETE", "/lol-lobby/v2/lobby"),
    ("PUT", "/lol-lobby/v2/lobby/members/localMember/position-preferences"),
    ("PUT", "/lol-lobby/v1/lobby/members/localMember/player-slots"),
    ("POST", "/lol-lobby/v2/lobby/matchmaking/search"), ("DELETE", "/lol-lobby/v2/lobby/matchmaking/search"),
    ("POST", "/lol-lobby/v1/lobby/custom/bots"), ("POST", "/lol-lobby/v1/lobby/custom/bots/bot/some-uuid"),
    ("POST", "/lol-lobby/v1/lobby/custom/bots//some-uuid"),
    ("DELETE", "/lol-lobby/v1/lobby/custom/bots/bot/some-uuid/200"),
    ("POST", "/lol-lobby/v1/lobby/custom/start-champ-select"),
    ("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select"),
    ("POST", "/lol-lobby/v2/lobby/team/TEAM1"), ("POST", "/lol-lobby/v2/lobby/invitations"),
    ("POST", "/lol-lobby/v2/lobby/members/1002/kick"), ("POST", "/lol-lobby/v2/lobby/members/1002/promote"),
    ("POST", "/lol-lobby/v2/lobby/members/1002/grant-invite"),
    ("POST", "/lol-lobby/v2/lobby/members/1002/revoke-invite"),
    ("POST", "/lol-lobby/v2/received-invitations/some-id/accept"),
    ("POST", "/lol-lobby/v2/received-invitations/some-id/decline"), ("POST", "/lol-lobby/v2/play-again"),
    ("POST", "/lol-matchmaking/v1/ready-check/accept"), ("POST", "/lol-matchmaking/v1/ready-check/decline"),
    ("PATCH", "/lol-champ-select/v1/session/actions/3"), ("PATCH", "/lol-champ-select/v1/session/my-selection"),
    ("POST", "/lol-champ-select/v1/session/bench/swap/22"),
    ("POST", "/lol-champ-select/v1/session/my-selection/reroll"),
    ("POST", "/lol-champ-select/v1/session/champion-swaps/7/request"),
    ("POST", "/lol-champ-select/v1/session/pick-order-swaps/7/accept"),
    ("POST", "/lol-champ-select/v1/session/position-swaps/7/decline"),
    ("POST", "/lol-champ-select/v1/session/trades/7/request"),
    ("PUT", "/lol-perks/v1/currentpage"), ("POST", "/lol-perks/v1/pages"), ("PUT", "/lol-perks/v1/pages/123"),
    ("PUT", "/lol-chat/v1/conversations/active"), ("DELETE", "/lol-chat/v1/conversations/active"),
    ("POST", "/lol-chat/v1/conversations/some-id/messages"),
]


class Coverage(unittest.TestCase):
    def test_every_write_the_desktop_sends_has_a_route(self):
        world = World(rate=0)
        self.addCleanup(world.close)
        for method, path in DESKTOP_WRITES:
            name, _ = world._find(method, path)
            self.assertNotIn(name, (None, "method"), f"{method} {path}")

    def test_the_readme_lists_every_route(self):
        from fakeclient.world import routes_markdown
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fakeclient", "README.md"),
                  encoding="utf-8") as f:
            readme = f.read()
        self.assertIn(routes_markdown(), readme, "run `python -m fakeclient routes` and paste the table into the README")


class NeverRecordedResources(Recorded):
    """Resources no recording holds are built from the client's API description: same field names and types."""

    def assert_type(self, type_name, value, path=""):
        from fakeclient import schema
        fields = {f["name"]: f for f in schema.types()[type_name]["fields"]}
        self.assertEqual(set(value), set(fields), f"{type_name}{path}: field names")
        numbers = ("int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64")
        for name, field in fields.items():
            kind, item = field["type"]["type"], value[name]
            where = f"{type_name}{path}.{name}"
            if item is None:
                continue
            if kind == "bool":
                self.assertIsInstance(item, bool, where)
            elif kind in numbers:
                self.assertTrue(isinstance(item, int) and not isinstance(item, bool), where)
            elif kind in ("float", "double"):
                self.assertIsInstance(item, float, where)
            elif kind == "string":
                self.assertIsInstance(item, str, where)
            elif kind == "vector":
                self.assertIsInstance(item, list, where)
                if schema.has_type(field["type"]["elementType"]) and schema.types()[field["type"]["elementType"]]["fields"]:
                    for element in item:
                        self.assert_type(field["type"]["elementType"], element, f"{path}.{name}[]")
            elif schema.has_type(kind) and schema.types()[kind]["values"]:
                self.assertIn(item, schema.enum_values(kind), where)
            elif schema.has_type(kind) and schema.types()[kind]["fields"]:
                self.assert_type(kind, item, f"{path}.{name}")

    def get(self, path):
        status, data = self.request("GET", path, None)
        self.assertEqual(status, 200, path)
        return data

    def test_queue_ready_check_draft_and_end_of_game(self):
        w = self.world
        self.request("POST", "/lol-lobby/v2/lobby", {"queueId": 420})
        self.assertEqual(self.request("POST", "/lol-lobby/v2/lobby/matchmaking/search", None)[0], 204)
        w.advance(3)
        search = self.get("/lol-matchmaking/v1/search")
        self.assert_type("LolMatchmakingMatchmakingSearchResource", search)
        self.assertEqual((search["searchState"], search["timeInQueue"], search["isCurrentlyInQueue"]),
                         ("Searching", 3.0, True))
        self.assertEqual(self.get("/lol-gameflow/v1/gameflow-phase"), "Matchmaking")
        w.match_found()
        w.advance(2)
        ready = self.get("/lol-matchmaking/v1/ready-check")
        self.assert_type("LolMatchmakingMatchmakingReadyCheckResource", ready)
        self.assertEqual((ready["state"], ready["playerResponse"], ready["timer"]), ("InProgress", "None", 2.0))
        self.assert_type("LolLobbyLobbyMatchmakingSearchResource", self.get("/lol-lobby/v2/lobby/matchmaking/search-state"))
        self.request("POST", "/lol-matchmaking/v1/ready-check/accept", None)
        w.advance(1)
        w.advance(1)
        session = self.get("/lol-champ-select/v1/session")
        self.assert_type("TeamBuilderDirect-ChampSelectSession", session)
        self.assertEqual((len(session["myTeam"]), len(session["theirTeam"]), session["timer"]["phase"]), (5, 5, "PLANNING"))
        self.assertEqual([len(group) for group in session["actions"]], [10, 1, 1, 2, 2, 2, 2, 1])
        self.assertEqual({a["type"] for a in session["actions"][0]}, {"ban"})
        for group in session["actions"]:
            for action in group:
                self.assert_type("TeamBuilderDirect-ChampSelectAction", action)
        self.assertFalse(session["showQuitButton"])
        for swap in session["pickOrderSwaps"] + session["positionSwaps"]:
            self.assert_type("TeamBuilderDirect-ChampSelectSwapContract", swap)
        self.assertEqual(len(session["pickOrderSwaps"]), 4)
        # To the end of the game
        mine = next(a for group in session["actions"] for a in group
                    if a["type"] == "pick" and a["actorCellId"] == session["localPlayerCellId"])
        self.assertEqual(self.request("PATCH", f"/lol-champ-select/v1/session/actions/{mine['id']}",
                                      {"championId": 103})[0], 204)
        self.assertEqual(self.get("/lol-champ-select/v1/session/my-selection")["championPickIntent"], 103)
        w.champ_select_finish()
        w.game_loaded()
        w.advance(100)
        w.game_end(win=False)
        w.advance(10)
        self.assertEqual(self.get("/lol-gameflow/v1/gameflow-phase"), "EndOfGame")
        stats = self.get("/lol-end-of-game/v1/eog-stats-block")
        self.assert_type("LolEndOfGameEndOfGameStats", stats)
        self.assertEqual((stats["gameLength"], len(stats["teams"]), stats["localPlayer"]["championId"]), (100, 2, 103))
        self.assertEqual([t["isWinningTeam"] for t in stats["teams"] if t["isPlayerTeam"]], [False])
        self.assertEqual(self.request("POST", "/lol-end-of-game/v1/state/dismiss-stats", None)[0], 204)
        self.assertEqual(self.get("/lol-gameflow/v1/gameflow-phase"), "None")
        self.assert_no_problems()

    def test_penalties_and_invitations(self):
        w = self.world
        w.set_penalty("queue_lockout", seconds=60)
        w.set_penalty("ranked_restriction", games=2)
        w.set_penalty("warning", games=1)
        w.set_penalty("ban", permanent=True)
        state = self.get("/lol-lobby/v2/lobby/matchmaking/search-state")
        self.assert_type("LolMatchmakingMatchmakingSearchErrorResource", state["errors"][0])
        self.assert_type("LolLeaverBusterRankedRestrictionInfo", self.get("/lol-leaver-buster/v1/ranked-restriction"))
        self.assert_type("LolLeaverBusterLeaverBusterNotificationResource",
                         self.get("/lol-leaver-buster/v1/notifications")[0])
        self.assert_type("LolPlayerBehaviorBanNotification", self.get("/lol-player-behavior/v1/ban"))
        w.receive_invitation()
        self.assert_type("LolLobbyReceivedInvitationDto", self.get("/lol-lobby/v2/received-invitations")[0])
        self.assert_no_problems()


class Transport(Recorded):
    """The server itself: password, kept connections, unknown paths, the event stream, the control API, the clock."""

    def test_password_is_needed(self):
        self.assertEqual(self.api.request("GET", "/lol-gameflow/v1/gameflow-phase", auth=False)[0], 401)
        self.assertEqual(self.api.request("GET", "/lol-gameflow/v1/gameflow-phase", auth="Basic cmlvdDp3cm9uZw==")[0], 401)
        self.assertEqual(self.api.request("GET", "/__fake/state", auth=False)[0], 401)
        self.assertEqual(self.api.get("/lol-gameflow/v1/gameflow-phase"), (200, "None"))
        self.assertEqual(self.world.request_log(), [{"method": "GET", "path": "/lol-gameflow/v1/gameflow-phase",
                                                     "status": 200, "known": True}])

    def test_one_connection_serves_many_requests(self):
        self.api.get("/lol-gameflow/v1/gameflow-phase")
        sock = self.api._conn.sock
        for _ in range(20):
            self.assertEqual(self.api.get("/lol-gameflow/v1/gameflow-phase")[0], 200)
        self.assertEqual(self.api.request("PUT", "/lol-perks/v1/currentpage", 593359566), (201, None))
        self.assertEqual(self.api.request("DELETE", "/lol-lobby/v2/lobby")[0], 204)
        self.assertIs(self.api._conn.sock, sock, "the connection was kept (HTTP/1.1 keep-alive)")

    def test_unknown_paths_answer_like_the_client_and_are_counted(self):
        status, body = self.api.get("/lol-something/v1/that-does-not-exist?x=1")
        self.assertEqual((status, body), (404, {"errorCode": "RESOURCE_NOT_FOUND", "httpStatus": 404,
                                                "message": "Invalid URI format"}))
        self.assertEqual(self.api.request("POST", "/lol-gameflow/v1/gameflow-phase")[1]["errorCode"], "WRONG_METHOD")
        self.assertEqual(self.world.unknown_paths(), ["GET /lol-something/v1/that-does-not-exist?x=1"])
        self.assertEqual(self.api.get("/__fake/unknown")[1], ["GET /lol-something/v1/that-does-not-exist?x=1"])

    def test_control_api(self):
        self.assertEqual(self.api.control("configure", mode="fixed", timings={"ready_check": 5}), None)
        self.api.request("POST", "/lol-lobby/v2/lobby", {"queueId": 400})
        self.api.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
        self.api.control("match_found", delay=2)
        self.api.control("advance", seconds=2)
        state = self.api.get("/__fake/state")[1]
        self.assertEqual((state["mode"], state["phase"], state["timings"]["ready_check"]), ("fixed", "ReadyCheck", 5.0))
        self.assertEqual(state["search"]["readyCheck"]["state"], "InProgress")
        self.api.control("force_phase", phase="TerminatedInError")
        self.assertEqual(self.api.get("/lol-gameflow/v1/gameflow-phase")[1], "TerminatedInError")
        events = self.api.get("/__fake/events?since=0")[1]
        self.assertEqual(events[-1]["uri"], "/lol-gameflow/v1/gameflow-phase")
        self.assertEqual(self.api.request("POST", "/__fake/no_such_function", {})[0], 404)
        status, body = self.api.request("POST", "/__fake/advance", {"minutes": 1})
        self.assertEqual((status, body["ok"]), (400, False))
        # Faults: an error for one path, once.
        self.api.control("add_fault", pattern="/lol-perks/v1/pages$", status=503, body={"message": "busy"}, times=1)
        self.assertEqual(self.api.get("/lol-perks/v1/pages"), (503, {"message": "busy"}))
        self.assertEqual(self.api.get("/lol-perks/v1/pages")[0], 200)

    def test_event_stream_with_two_listeners_and_a_single_resource_subscription(self):
        import kumanda_lcu_events as lcu_events
        import threading
        got = {"all": [], "phase": []}
        streams = []
        for name, topic in (("all", "OnJsonApiEvent"), ("phase", "OnJsonApiEvent_lol-gameflow_v1_gameflow-phase")):
            stream = lcu_events.EventStream(lambda: self.fake.credentials(),
                                            lambda uri, kind, data, name=name: got[name].append((uri, kind, data)))
            streams.append(stream)
            original = stream._connect

            def connect(port, password, stream=stream, topic=topic, original=original):
                sock = original(port, password)
                if topic != "OnJsonApiEvent":
                    sock.sendall(lcu_events.frame(0x1, b'[6, "OnJsonApiEvent"]'))
                    sock.sendall(lcu_events.frame(0x1, ('[5, "%s"]' % topic).encode()))
                return sock
            stream.connect = connect
            threading.Thread(target=stream.run, daemon=True).start()
        self.addCleanup(lambda: [s.stop() for s in streams])
        self.addCleanup(self.fake.drop_listeners)
        from fakeclient.testing import wait_until
        self.assertTrue(wait_until(lambda: self.fake.listener_count() == 2 and all(
            listener.topics in ({"OnJsonApiEvent"}, {"OnJsonApiEvent_lol-gameflow_v1_gameflow-phase"})
            for listener in self.fake.listeners)))
        self.request("POST", "/lol-lobby/v2/lobby", {"queueId": 450})
        announced = [(e["uri"], e["eventType"], e["data"]) for e in self.world.events_since(0)]
        self.assertTrue(wait_until(lambda: len(got["all"]) == len(announced) and got["phase"]))
        self.assertEqual(got["all"], announced, "every event, in order, with its data")
        self.assertEqual(got["phase"], [("/lol-gameflow/v1/gameflow-phase", "Update", "Lobby")])
        self.fake.ping_listeners()
        self.assertTrue(wait_until(lambda: self.fake.pongs() == 2))

    def test_a_fast_clock_runs_the_timers_in_milliseconds(self):
        import time
        w = self.world
        self.request("POST", "/lol-lobby/v2/lobby", {"queueId": 400})
        self.request("POST", "/lol-lobby/v2/lobby/matchmaking/search", None)
        w.configure(match_found_after=None, others_ready="wait", rate=400)  # 400 world seconds per real second
        w.match_found(4)  # 10 ms
        t0 = time.monotonic()
        from fakeclient.testing import wait_until
        self.assertTrue(wait_until(lambda: w.phase == "ReadyCheck", timeout=2))
        # Nobody answers: 12 world seconds later the player is back in the lobby.
        self.assertTrue(wait_until(lambda: w.phase == "Lobby", timeout=2))
        self.assertLess(time.monotonic() - t0, 1.0)
        w.configure(rate=0)

    def test_the_in_game_service_listens_only_while_a_game_runs(self):
        import http.client
        import json
        import ssl
        from fakeclient.testing import wait_until
        fake = FakeClient(world=World(rate=0)).start()
        self.addCleanup(fake.stop)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        def live(name):
            conn = http.client.HTTPSConnection("127.0.0.1", fake.live_port, context=ctx, timeout=2)
            try:
                conn.request("GET", f"/liveclientdata/{name}")
                r = conn.getresponse()
                return r.status, json.loads(r.read())
            finally:
                conn.close()

        def refused():
            try:
                live("gamestats")
            except OSError:
                return True
            return False
        w = fake.world
        self.assertTrue(refused(), "no game: nothing listens")
        w.call("POST", "/lol-lobby/v2/lobby", {"queueId": 3100, "isCustom": True, "customGameLobby": {
            "lobbyName": "x", "configuration": {"teamSize": 5, "mapId": 11, "gameMode": "CLASSIC"}}})
        w.call("POST", "/lol-lobby/v1/lobby/custom/start-champ-select")
        w.call("PATCH", "/lol-champ-select/v1/session/actions/0", {"championId": 1, "completed": True})
        w.advance(w.timings["custom_finalization"] + w.timings["game_starting"])
        self.assertEqual(w.phase, "GameStart")
        self.assertTrue(wait_until(lambda: not refused()), "the game program runs: the service answers")
        self.assertEqual(live("gamestats")[1]["gameTime"], 0.0)
        self.assertEqual(live("eventdata")[1], {"Events": []}, "loading: no GameStart event yet")
        w.advance(w.timings["game_launch"])
        self.assertEqual((w.phase, live("eventdata")[1]["Events"]), ("InProgress", []))
        w.game_loaded()
        w.advance(40)
        self.assertEqual(live("gamestats")[1]["gameTime"], 40.0)
        self.assertEqual([e["EventName"] for e in live("eventdata")[1]["Events"]], ["GameStart", "MinionsSpawning"])
        for name in ("allgamedata", "activeplayer", "activeplayername", "activeplayerabilities", "activeplayerrunes",
                     "playerlist"):
            status, data = live(name)
            self.assertEqual(status, 200, name)
            self.assertEqual(compare.differences(recorded.live(name + ".json"), data,
                                                 [Rule(SHAPE, r"", "live data is compared by shape")]), [], name)
        me = live("activeplayername")[1]
        from urllib.parse import quote
        for name in ("playerscores", "playersummonerspells", "playermainrunes", "playeritems"):
            status, data = live(f"{name}?riotId={quote(me)}")
            self.assertEqual(status, 200, name)
            self.assertEqual(compare.kind(data), compare.kind(recorded.live(name + ".json")), name)
        w.game_process_gone()
        self.assertTrue(wait_until(refused), "the game program closed: the port is closed too")
        self.assertEqual(w.phase, "Reconnect")
        w.call("POST", "/lol-gameflow/v1/reconnect")
        self.assertTrue(wait_until(lambda: not refused()), "reconnected: it listens again")
        w.game_end()
        self.assertTrue(wait_until(refused))


if __name__ == "__main__":
    unittest.main()
