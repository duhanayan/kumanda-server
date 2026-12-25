"""Server combination tests (fake LCU only; never the real client or network).

- /api/state for every gameflow phase × every LCU endpoint the state builder reads being missing, null,
  empty or an error status, plus null fields inside the objects. It must never raise and must keep the
  shape documented in docs/API.md.
- Every POST /api/action type: valid args, missing args, wrong types, out-of-range values and LCU error
  statuses. Never 500; documented error codes.
- Lobby shapes (custom/queue, leader/not, empty/full teams, bots), pick type changes, ready restrictions.
- Champion select (not autopilot): ARAM bench/subset, blind, draft, swaps, timers, missing cell id.
- Game status and penalties with partial data.
- Auth, desktop-only endpoints and the single phone rule over HTTP.
"""
import copy
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402


class ServerTime:
    """The `time` server.py sees: only sleep is replaced, the rest is the real time module. server.time is the
    global time module, so mock.patch.object(server.time, "sleep") would affect every thread in the process."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


CHAMPS = [{"id": 1, "name": "Annie", "positions": []}, {"id": 22, "name": "Ashe", "positions": []},
          {"id": 103, "name": "Ahri", "positions": []}]
PHASES = ["None", "Lobby", "Matchmaking", "ReadyCheck", "ChampSelect", "GameStart", "InProgress",
          "Reconnect", "WaitingForStats", "PreEndOfGame", "EndOfGame", "CheckedIntoTournament", None, ""]
ROLES = {"TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY", "FILL", "UNSELECTED", ""}


class FakeLCU:
    """Routes: path -> value (200) | (status, data). Unknown GET → 404. Writes return `write` (status, data)."""

    def __init__(self, routes=None, write=(204, None), writes=None, offline=False):
        self.routes = routes or {}
        self.write = write
        self.writes = writes or {}  # (method, path) -> (status, data)
        self.offline = offline
        self.calls = []

    def get(self, path, timeout=5):
        status, data = self.request("GET", path, timeout=timeout)
        return data if 200 <= status < 300 else None

    def request(self, method, path, body=None, raw=False, timeout=5):
        if self.offline:
            raise server.LCUOffline()
        if method != "GET":
            self.calls.append((method, path, body))
            return self.writes.get((method, path), self.write)
        v = self.routes.get(path, (404, {"message": "not found"}))
        if isinstance(v, tuple):
            return v
        return 200, copy.deepcopy(v)

    def written(self):
        return [(m, p) for m, p, _ in self.calls]


def lobby(custom=False, leader=True, queue_id=420, team100=None, team200=None, members=None, ready=True, **gc):
    me = {"puuid": "me", "summonerId": 1, "gameName": "Me", "isLeader": leader, "ready": ready,
          "firstPositionPreference": "TOP", "secondPositionPreference": "MIDDLE"}
    config = {"queueId": queue_id, "isCustom": custom, "showPositionSelector": not custom, "maxLobbySize": 5,
              "maxTeamSize": 5, "gameMode": "CLASSIC", "mapId": 11,
              "customTeam100": team100 if team100 is not None else ([me] if custom else []),
              "customTeam200": team200 if team200 is not None else []}
    config.update(gc)
    return {"gameConfig": config, "localMember": me, "members": members if members is not None else [me],
            "restrictions": [], "multiUserChatId": "lobby-1"}


def cs_session(**over):
    s = {"localPlayerCellId": 0, "gameId": 7, "queueId": 420,
         "timer": {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 20000, "totalTimeInPhase": 30000},
         "actions": [[{"id": 1, "type": "pick", "actorCellId": 0, "isInProgress": True, "completed": False,
                       "championId": 0}]],
         "myTeam": [{"cellId": 0, "assignedPosition": "middle", "championId": 0, "championPickIntent": 0,
                     "gameName": "Me", "summonerId": 1, "team": 1, "spell1Id": 4, "spell2Id": 14}],
         "theirTeam": [{"cellId": 5, "championId": 0, "nameVisibilityType": "HIDDEN"}]}
    s.update(over)
    return s


def base_routes(phase="Lobby"):
    return {
        "/lol-gameflow/v1/gameflow-phase": phase,
        "/riotclient/region-locale": {"locale": "tr_TR"},
        "/lol-summoner/v1/current-summoner": {"gameName": "Me", "tagLine": "TR1", "profileIconId": 5,
                                              "summonerId": 1, "puuid": "me"},
        "/lol-chat/v1/conversations": [{"unreadMessageCount": 2}, {"unreadMessageCount": None}],
        "/lol-lobby/v2/received-invitations": [{"state": "Pending", "invitationId": "i1", "fromSummonerId": 9,
                                                "fromSummonerName": "Friend", "gameConfig": {"queueId": 420}}],
        "/lol-lobby/v2/lobby": lobby(),
        "/lol-matchmaking/v1/search": {"timeInQueue": 3.5, "estimatedQueueTime": 100.2},
        "/lol-lobby/v2/lobby/matchmaking/search-state": {
            "errors": [{"penaltyTimeRemaining": 30.4, "penalizedSummonerId": 1, "errorType": "QUEUE_DODGER"}],
            "lowPriorityData": {"penaltyTimeRemaining": 10, "penaltyTime": 300, "penalizedSummonerIds": [1],
                                "reason": "LEAVER_BUSTED"}},
        "/lol-leaver-buster/v1/ranked-restriction": {"punishedGamesRemaining": 2},
        "/lol-leaver-buster/v1/notifications": [{"type": "PunishmentIncurred", "punishedGamesRemaining": 3}],
        "/lol-player-behavior/v1/ban": {"isPermaBan": False, "timeUntilBanExpires": 0},
        "/lol-matchmaking/v1/ready-check": {"playerResponse": "None", "timer": 3.2},
        "/lol-champ-select/v1/session": cs_session(),
        "/lol-champ-select/v1/pickable-champion-ids": [1, 22],
        "/lol-champ-select/v1/bannable-champion-ids": [1, 22],
        "/lol-champ-select/v1/skin-carousel-skins": [],
        "/lol-gameflow/v1/session": {"map": {"gameMode": "CLASSIC", "id": 11}},
        "/lol-game-data/assets/v1/summoner-spells.json": [
            {"id": 4, "name": "Flash", "gameModes": ["CLASSIC", "ARAM"]},
            {"id": 14, "name": "Ignite", "gameModes": ["CLASSIC", "ARAM"]},
            {"id": 11, "name": "Smite", "gameModes": ["CLASSIC"]}],
        "/lol-game-queues/v1/queues": [{"id": 420, "queueAvailability": "Available", "category": "PvP",
                                        "gameMode": "CLASSIC", "description": "Ranked Solo/Duo", "isRanked": True}],
        "/lol-summoner/v1/summoners/9": {"summonerId": 9, "puuid": "f", "gameName": "Friend", "profileIconId": 7},
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved_lcu = server.lcu
        self.patches = [
            mock.patch.object(server, "champions", lambda: CHAMPS),
            mock.patch.object(server, "record_snapshot", lambda s, extra: None),
            mock.patch.object(server, "_live_json", side_effect=OSError("no game")),
            mock.patch.object(server, "AUTO_FILE", os.path.join(self.tmp.name, "autopilot.json")),
            mock.patch.object(server, "DATA_DIR", self.tmp.name),
            # Only server.py's sleep is shortened (not the global time.sleep); short waits are kept
            mock.patch.object(server, "time", ServerTime(lambda s: time.sleep(min(s, 0.01)))),
        ]
        for p in self.patches:
            p.start()
        self.reset_caches()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        server.lcu = self.saved_lcu
        server.reset_loading_timer()
        self.reset_caches()
        self.tmp.cleanup()

    @staticmethod
    def reset_caches():
        server._cache.update(queues=None, locale=None)
        for k in ("queue_names", "spells", "perks", "tree"):
            server._cache.pop(k, None)
        server._mode_features.update(key=None, value=None)
        server._static_misses.clear()  # a short "empty answer" memory must not leak into the next test
        server._own_page["id"] = None

    def use(self, routes=None, **kw):
        self.reset_caches()
        server.lcu = FakeLCU(routes, **kw)
        return server.lcu


# ---------------------------------------------------------------------------
# 1. /api/state
# ---------------------------------------------------------------------------
class StateShape:
    """Assertions for the /api/state shape in docs/API.md."""

    def check_state(self, st, phase):
        self.assertIs(st["connected"], True)
        self.assertEqual(st["phase"], phase or "None")
        self.assertIn(type(st["locale"]), (str, type(None)))
        sm = st["summoner"]
        self.assertIsInstance(sm["name"], str)
        self.assertIsInstance(sm["tag"], str)
        self.assertIsInstance(sm["icon"], int)
        self.assertIsInstance(st["social"]["unread"], int)
        for inv in st["social"]["invites"]:
            self.assertEqual(set(inv) >= {"id", "from", "fromId", "fromCode", "fromIcon", "queue",
                                          "queueNameCode", "queueNameParams"}, True)
            self.assertIsInstance(inv["from"], str)
            self.assertIn(inv["fromCode"], (None, "unknown_friend"))
            self.assertIsInstance(inv["fromIcon"], int)
        self.assertEqual(set(st["autopilot"]), {"enabled", "last", "firstPicks"})

        lobby_phase = phase in ("Lobby", "Matchmaking", "ReadyCheck")
        if "lobby" in st:
            self.assertTrue(lobby_phase)
            self.check_lobby(st["lobby"])
        self.assertEqual("search" in st, phase == "Matchmaking")
        if phase == "Matchmaking":
            self.assertIsInstance(st["search"]["timeInQueue"], int)
            self.assertIsInstance(st["search"]["estimate"], int)
        if "penalty" in st:
            self.assertIn(phase, ("None", "Lobby", "Matchmaking"))
            self.check_penalty(st["penalty"])
        self.assertEqual("readyCheck" in st, phase == "ReadyCheck")
        if phase == "ReadyCheck":
            self.assertIn(st["readyCheck"]["response"], ("None", "Accepted", "Declined"))
            self.assertIsInstance(st["readyCheck"]["timer"], int)
        self.assertEqual("champSelect" in st, phase == "ChampSelect")
        if st.get("champSelect") is not None:
            self.check_champ_select(st["champSelect"])
        self.assertEqual("game" in st, phase in ("GameStart", "InProgress", "Reconnect"))
        if "game" in st:
            self.assertIsInstance(st["game"]["loaded"], bool)
        json.dumps(st)  # JSON-serializable

    def check_lobby(self, lb):
        for k in ("queueId", "queueName", "queueNameCode", "queueNameParams", "isCustom", "pickType", "pickTypes",
                  "showPositions", "pos1", "pos2", "isLeader", "maxSize", "maxTeam", "chatId", "restrictions",
                  "members"):
            self.assertIn(k, lb)
        self.assertIsInstance(lb["queueName"], str)
        self.assertIsInstance(lb["isCustom"], bool)
        self.assertIsInstance(lb["isLeader"], bool)
        self.assertIsInstance(lb["showPositions"], bool)
        self.assertIn(lb["pos1"], ROLES)
        self.assertIn(lb["pos2"], ROLES)
        self.assertIsInstance(lb["maxSize"], int)
        self.assertIsInstance(lb["maxTeam"], int)
        self.assertIsInstance(lb["chatId"], str)
        self.assertIn(lb["pickType"], (None, "blind", "draft", "allRandom", "tournament"))
        self.assertIsInstance(lb["pickTypes"], list)
        if not lb["isCustom"]:
            self.assertIsNone(lb["pickType"])
            self.assertEqual(lb["pickTypes"], [])
        for r in lb["restrictions"]:
            self.assertIsInstance(r["code"], str)
            self.assertIsInstance(r["puuids"], list)
            self.assertIsInstance(r["args"], dict)
        for m in lb["members"]:
            for k in ("name", "icon", "puuid", "isMe", "isLeader", "pos1", "pos2", "team", "bot", "champion",
                      "botUuid", "internalName", "difficulty", "botPosition"):
                self.assertIn(k, m)
            self.assertIsInstance(m["name"], str)
            self.assertIn(m["team"], (100, 200, None))
            self.assertIsInstance(m["bot"], bool)
            self.assertIsInstance(m["isMe"], bool)
            self.assertIsInstance(m["isLeader"], bool)

    def check_penalty(self, pen):
        self.assertTrue(set(pen) <= {"queueLockout", "lowPriority", "rankedRestriction", "warnings", "ban"})
        if "queueLockout" in pen:
            self.assertEqual(set(pen["queueLockout"]), {"seconds", "reason", "mine", "name"})
            self.assertIsInstance(pen["queueLockout"]["seconds"], int)
        if "lowPriority" in pen:
            self.assertEqual(set(pen["lowPriority"]), {"seconds", "total", "reason", "mine", "names"})
        if "ban" in pen:
            self.assertEqual(set(pen["ban"]), {"permanent", "seconds", "reason"})

    def check_champ_select(self, cs):
        for k in ("myAction", "allowed", "myTeam", "theirTeam", "bans", "bansMine", "bansTheirs", "myChampionId",
                  "myPosition", "spells", "skinId", "skinSelectable", "timerPhase", "timeLeft", "timeTotal",
                  "currentActionType", "canQuit", "side", "queueName", "queueNameCode", "queueNameParams",
                  "hasBans", "hasRunes", "hasSpells", "bench", "subset", "rerollsRemaining"):
            self.assertIn(k, cs)
        if cs["myAction"] is None:
            self.assertIsNone(cs["allowed"])
        else:
            self.assertEqual(set(cs["myAction"]), {"id", "type", "championId", "intent"})
            self.assertIsInstance(cs["allowed"], list)
        self.assertIn(cs["side"], ("blue", "red"))
        self.assertIn(cs["currentActionType"], ("ban", "pick", None))
        self.assertIsInstance(cs["timeLeft"], int)
        self.assertIsInstance(cs["timeTotal"], int)
        self.assertIsInstance(cs["canQuit"], bool)
        self.assertIsInstance(cs["skinSelectable"], bool)
        self.assertIn(cs["myPosition"], ROLES)
        self.assertEqual(len(cs["spells"]), 2)
        self.assertIn(type(cs["bench"]), (list, type(None)))
        self.assertIn(type(cs["subset"]), (list, type(None)))
        self.assertIsInstance(cs["rerollsRemaining"], int)
        for p in cs["myTeam"]:
            self.assertEqual(set(p), {"cellId", "swaps", "championId", "locked", "acting", "position", "isMe",
                                      "name", "bot", "spells"})
            self.assertIn(p["position"], ROLES)
        for p in cs["theirTeam"]:
            self.assertEqual(set(p), {"championId", "locked", "acting", "position", "name", "bot"})
            self.assertIsInstance(p["name"], str)


VARIANTS = {
    "missing": None,           # route absent → 404
    "null": (200, None),
    "empty_dict": (200, {}),
    "empty_list": (200, []),
    "error_500": (500, {"httpStatus": 500, "message": "boom"}),
    "error_400": (400, {"message": "bad"}),
    "timeout_504": (504, None),
}


class StateCombosTest(Base, StateShape):
    def build(self, routes, phase):
        self.use(routes)
        st = server.build_state()
        self.check_state(st, phase)
        return st

    def test_every_phase_with_full_data(self):
        for phase in PHASES:
            with self.subTest(phase=phase):
                self.build(base_routes(phase), phase)

    def test_every_phase_x_endpoint_missing_null_empty_error(self):
        for phase in PHASES:
            for ep in base_routes():
                if ep == "/lol-gameflow/v1/gameflow-phase":
                    continue
                for name, value in VARIANTS.items():
                    with self.subTest(phase=phase, endpoint=ep, variant=name):
                        routes = base_routes(phase)
                        if value is None:
                            routes.pop(ep)
                        else:
                            routes[ep] = value
                        self.build(routes, phase)

    def test_every_phase_x_null_field(self):
        for phase in PHASES:
            for ep, v in base_routes().items():
                obj = v[0] if isinstance(v, list) and v and isinstance(v[0], dict) else v
                if not isinstance(obj, dict):
                    continue
                for field in obj:
                    with self.subTest(phase=phase, endpoint=ep, field=field):
                        routes = base_routes(phase)
                        target = routes[ep][0] if isinstance(routes[ep], list) else routes[ep]
                        target[field] = None
                        self.build(routes, phase)

    def test_lobby_nested_null_fields(self):
        lb = lobby()
        for sub in ("gameConfig", "localMember"):
            for field in list(lb[sub]):
                for phase in ("Lobby", "Matchmaking", "ReadyCheck"):
                    with self.subTest(sub=sub, field=field, phase=phase):
                        routes = base_routes(phase)
                        routes["/lol-lobby/v2/lobby"][sub][field] = None
                        self.build(routes, phase)

    def test_lobby_null_fields_keep_documented_defaults(self):
        routes = base_routes("Lobby")
        routes["/lol-lobby/v2/lobby"]["localMember"].update(firstPositionPreference=None,
                                                             secondPositionPreference=None, isLeader=None)
        lb = self.build(routes, "Lobby")["lobby"]
        self.assertEqual((lb["pos1"], lb["pos2"], lb["isLeader"]), ("", "", True))
        routes["/lol-lobby/v2/lobby"]["localMember"] = None
        routes["/lol-lobby/v2/lobby"]["gameConfig"] = None
        lb = self.build(routes, "Lobby")["lobby"]
        self.assertEqual((lb["pos1"], lb["isLeader"], lb["maxSize"], lb["maxTeam"]), ("", True, 5, 5))

    def test_null_strings_stay_strings(self):
        routes = base_routes("ReadyCheck")
        routes["/lol-summoner/v1/current-summoner"]["tagLine"] = None
        routes["/lol-matchmaking/v1/ready-check"]["playerResponse"] = None
        st = self.build(routes, "ReadyCheck")
        self.assertEqual(st["summoner"]["tag"], "")
        self.assertEqual(st["readyCheck"]["response"], "None")

    def test_champ_select_nested_null_and_missing(self):
        s = cs_session()
        cases = [("null", k) for k in s] + [("missing", k) for k in s]
        cases += [("timer_null", k) for k in s["timer"]]
        cases += [("action_missing", k) for k in s["actions"][0][0]]
        for kind, key in cases:
            with self.subTest(kind=kind, key=key):
                routes = base_routes("ChampSelect")
                cs = routes["/lol-champ-select/v1/session"]
                if kind == "null":
                    cs[key] = None
                elif kind == "missing":
                    del cs[key]
                elif kind == "timer_null":
                    cs["timer"][key] = None
                else:
                    del cs["actions"][0][0][key]
                self.build(routes, "ChampSelect")

    def test_champ_select_broken_action_groups(self):
        for actions in ([None], [[None]], [[]], [], [[{"type": "ban"}]], [["x"]], "nope", {"a": 1}):
            with self.subTest(actions=actions):
                routes = base_routes("ChampSelect")
                routes["/lol-champ-select/v1/session"]["actions"] = actions
                self.build(routes, "ChampSelect")

    def test_custom_lobby_null_team(self):
        for t100, t200 in ((None, [{"isBot": True, "botChampionId": 1}]), ([{"puuid": "me"}], None),
                           (None, None), ([], [])):
            with self.subTest(t100=t100, t200=t200):
                routes = base_routes("Lobby")
                routes["/lol-lobby/v2/lobby"] = lobby(custom=True, team100=t100, team200=t200, queue_id=3100)
                self.build(routes, "Lobby")

    def test_offline_at_first_request(self):
        self.use(offline=True)
        self.assertEqual(set(server.build_state()), {"connected"})

    def test_client_closing_mid_build_reads_as_disconnected(self):
        lcu = self.use(base_routes("Lobby"))
        real = lcu.request

        def flaky(method, path, *a, **k):
            if path == "/lol-lobby/v2/lobby":
                raise server.LCUOffline()
            return real(method, path, *a, **k)

        lcu.request = flaky
        self.assertEqual(server.build_state(), {"connected": False},
                         "the same answer as a closed client, not a 503 the app shows as an error")


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------
class HttpBase(Base):
    client_ip = "127.0.0.1"

    @classmethod
    def setUpClass(cls):
        test = cls

        class H(server.Handler):
            def setup(self):
                super().setup()
                self.client_address = (test.client_ip, 0)

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        type(self).client_ip = "127.0.0.1"
        self.saved_hosts = dict(server._hosts_cache)
        server._hosts_cache.update(at=10 ** 12, hosts=[])
        server._phone.update(ip=None, seen=0.0, name=None, web=False)
        server._kicked.clear()

    def tearDown(self):
        server._hosts_cache.update(self.saved_hosts)
        server._phone.update(ip=None, seen=0.0, name=None, web=False)
        server._kicked.clear()
        super().tearDown()

    def call(self, method, path, body=None, headers=None, key=True, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        if key is True:
            h["X-Key"] = server.ACCESS_KEY
        elif key is not None:
            h["X-Key"] = key
        h.update(headers or {})
        data = raw_body if raw_body is not None else (None if body is None else json.dumps(body).encode())
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            conn.putheader(k, v.encode("latin-1", "replace") if isinstance(v, str) else v)
        if data is not None and "Content-Length" not in h:
            conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def action(self, body, **kw):
        return self.call("POST", "/api/action", body, **kw)


# ---------------------------------------------------------------------------
# 2. POST /api/action
# ---------------------------------------------------------------------------
def action_routes():
    r = base_routes("ChampSelect")
    r["/lol-champ-select/v1/session"] = cs_session(
        showQuitButton=True, benchEnabled=True, benchChampions=[{"championId": 22, "isPriority": True}],
        allowRerolling=True, rerollsRemaining=1,
        myTeam=[{"cellId": 0, "championId": 1, "assignedPosition": "middle", "spell1Id": 4, "spell2Id": 14}])
    r["/lol-lobby/v2/lobby"] = lobby(custom=True, queue_id=3100, pickType="SimulPickStrategy",
                                     team100=[{"puuid": "me", "isLeader": True},
                                              {"isBot": True, "botChampionId": 1, "botPosition": "TOP",
                                               "botUuid": "u1", "botDifficulty": "RSINTRO"}])
    r["/lol-champ-select/v1/skin-carousel-skins"] = [
        {"id": 1001, "unlocked": True, "childSkins": [{"id": 1002, "unlocked": True}]},
        {"id": 1003, "unlocked": False}]
    r["/lol-perks/v1/pages"] = [{"id": 5, "name": "Kumanda: Annie", "isEditable": True},
                                {"id": 6, "name": "Default", "isEditable": False}]
    r["/lol-perks/v1/inventory"] = {"canAddCustomPage": True}
    r["/lol-lobby/v1/lobby/members/localMember/player-slots"] = [
        {"championId": 1, "skinId": 1000, "positionPreference": "MIDDLE", "perks": "", "spell1": 14, "spell2": 4},
        {"championId": 0, "skinId": 0, "positionPreference": "TOP", "perks": "", "spell1": 0, "spell2": 0}]
    r["/lol-champions/v1/owned-champions-minimal"] = [{"id": 1, "ownership": {"owned": True}},
                                                      {"id": 22, "ownership": {"owned": True}},
                                                      {"id": 103, "freeToPlay": True, "ownership": {}}]
    r["/lol-perks/v1/recommended-pages/champion/1/position/MIDDLE/map/11"] = [
        {"primaryPerkStyleId": 8000, "secondaryPerkStyleId": 8100, "perks": [{"id": i} for i in range(9)],
         "summonerSpellIds": [4, 14]}]
    return r


ACTIONS = {
    # type: (valid args, expected LCU write (method, path) or None, required fields)
    "create_lobby": ({"queueId": 420}, ("POST", "/lol-lobby/v2/lobby"), ["queueId"]),
    "quit_champselect": ({}, ("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select"), []),
    "create_custom": ({"preset": "sr", "pickType": "draft"}, ("POST", "/lol-lobby/v2/lobby"), []),
    "change_pick_type": ({"pickType": "draft"}, ("DELETE", "/lol-lobby/v2/lobby"), []),
    "start_custom": ({}, ("POST", "/lol-lobby/v1/lobby/custom/start-champ-select"), []),
    "leave_lobby": ({}, ("DELETE", "/lol-lobby/v2/lobby"), []),
    "positions": ({"first": "TOP", "second": "MIDDLE"},
                  ("PUT", "/lol-lobby/v2/lobby/members/localMember/position-preferences"), []),
    "set_slot": ({"index": 1, "position": "JUNGLE", "championId": 103},
                 ("PUT", "/lol-lobby/v1/lobby/members/localMember/player-slots"), ["index"]),
    "search_start": ({}, ("POST", "/lol-lobby/v2/lobby/matchmaking/search"), []),
    "search_cancel": ({}, ("DELETE", "/lol-lobby/v2/lobby/matchmaking/search"), []),
    "accept": ({}, ("POST", "/lol-matchmaking/v1/ready-check/accept"), []),
    "decline": ({}, ("POST", "/lol-matchmaking/v1/ready-check/decline"), []),
    "hover": ({"actionId": 1, "championId": 103}, ("PATCH", "/lol-champ-select/v1/session/actions/1"),
              ["actionId", "championId"]),
    "lock": ({"actionId": 1, "championId": 103}, ("PATCH", "/lol-champ-select/v1/session/actions/1"),
             ["actionId", "championId"]),
    "spells": ({"spell1": 4, "spell2": 14}, ("PATCH", "/lol-champ-select/v1/session/my-selection"),
               ["spell1", "spell2"]),
    "rune_page": ({"pageId": 5}, ("PUT", "/lol-perks/v1/currentpage"), ["pageId"]),
    "apply_runes": ({"index": 0, "withSpells": False}, ("POST", "/lol-perks/v1/pages"), []),
    "save_page": ({"pageId": 5, "name": "x", "primaryStyleId": 8000, "subStyleId": 8100,
                   "selectedPerkIds": list(range(9))}, ("PUT", "/lol-perks/v1/pages/5"),
                  ["primaryStyleId", "subStyleId", "selectedPerkIds"]),
    "skin": ({"skinId": 1002}, ("PATCH", "/lol-champ-select/v1/session/my-selection"), ["skinId"]),
    "swap": ({"kind": "trade", "id": 3, "op": "accept"}, ("POST", "/lol-champ-select/v1/session/champion-swaps/3/accept"),
             ["id"]),
    "bench_swap": ({"championId": 22}, ("POST", "/lol-champ-select/v1/session/bench/swap/22"), ["championId"]),
    "reroll": ({}, ("POST", "/lol-champ-select/v1/session/my-selection/reroll"), []),
    "send_message": ({"conversationId": "c1@x", "body": "hi", "group": True},
                     ("POST", "/lol-chat/v1/conversations/c1%40x/messages"), ["conversationId"]),
    "invite": ({"summonerId": 9}, ("POST", "/lol-lobby/v2/lobby/invitations"), ["summonerId"]),
    "invite_answer": ({"invitationId": "i1", "op": "decline"},
                      ("POST", "/lol-lobby/v2/received-invitations/i1/decline"), ["invitationId"]),
    "bot_add": ({"team": "200", "championId": 1, "difficulty": "RSINTRO", "position": "TOP"},
                ("POST", "/lol-lobby/v1/lobby/custom/bots"), ["championId"]),
    "bot_update": ({"botUuid": "u1", "internalName": "n", "team": "100", "championId": 22,
                    "difficulty": "RSBEGINNER", "position": "TOP"},
                   ("POST", "/lol-lobby/v1/lobby/custom/bots/n/u1"), ["botUuid", "championId"]),
    "bot_remove": ({"botUuid": "u1", "internalName": "n", "team": "100"},
                   ("DELETE", "/lol-lobby/v1/lobby/custom/bots/n/u1/100"), ["botUuid"]),
    "autopilot_save": ({"settings": {"enabled": False, "autoAccept": True, "roles": {}}}, None, []),
    "play_again": ({}, ("POST", "/lol-lobby/v2/play-again"), []),
}
BAD_VALUES = [None, "", "abc", "5", 5, -1, 0, 10 ** 30, 1.5, True, False, [], [1], {}, {"a": 1}]


class ActionCombosTest(HttpBase):
    def setUp(self):
        super().setUp()
        self.validate = mock.patch.object(server, "validate_page", lambda p, s, ids: len(ids) == 9)
        self.validate.start()

    def tearDown(self):
        self.validate.stop()
        super().tearDown()

    def assert_response_shape(self, status, body):
        self.assertNotEqual(status, 500, body)
        if status == 200:
            self.assertEqual(set(body) >= {"ok", "status", "message", "spells", "code"}, True, body)
            self.assertIsInstance(body["ok"], bool)
            self.assertIsInstance(body["status"], int)
        else:
            self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)

    def test_docs_table_covers_every_action(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "API.md"),
                  encoding="utf-8") as f:
            doc = f.read()
        for t in ACTIONS:
            self.assertIn(f"`{t}`", doc)

    def test_valid_args_reach_the_client(self):
        for t, (args, write, _) in ACTIONS.items():
            with self.subTest(type=t):
                lcu = self.use(action_routes())
                status, body = self.action({"type": t, **args})
                self.assertEqual((status, body["ok"]), (200, True), body)
                if write:
                    self.assertIn(write, lcu.written())

    def test_missing_required_field_is_bad_request(self):
        for t, (args, _, required) in ACTIONS.items():
            for field in required:
                with self.subTest(type=t, field=field):
                    lcu = self.use(action_routes())
                    a = dict(args)
                    del a[field]
                    status, body = self.action({"type": t, **a})
                    self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)
                    self.assertEqual(lcu.written(), [])

    def test_wrong_types_and_ranges_never_500(self):
        for t, (args, _, _) in ACTIONS.items():
            for field in args:
                for bad in BAD_VALUES:
                    with self.subTest(type=t, field=field, value=bad):
                        self.use(action_routes())
                        status, body = self.action({"type": t, **args, field: bad})
                        self.assert_response_shape(status, body)

    def test_client_error_statuses_pass_through(self):
        for t, (args, write, _) in ACTIONS.items():
            if not write:
                continue
            for code, data in ((400, {"message": "INVALID_LOBBY"}), (404, {"message": "LOBBY_NOT_FOUND"}),
                               (500, {"message": "boom"}), (500, None), (504, None), (403, "text")):
                with self.subTest(type=t, status=code, data=data):
                    self.use(action_routes(), write=(code, data))
                    status, body = self.action({"type": t, **args})
                    self.assertEqual(status, 200)
                    want_code = "CLIENT_TIMEOUT" if (code, data) == (504, None) else None
                    self.assertEqual((body["ok"], body["status"], body["code"]), (False, code, want_code), body)
                    self.assertEqual(body["message"], data.get("message") if isinstance(data, dict) else None)

    def test_client_offline_is_503(self):
        for t, (args, _, _) in ACTIONS.items():
            if t == "autopilot_save":
                continue
            with self.subTest(type=t):
                self.use(offline=True)
                status, body = self.action({"type": t, **args})
                self.assertEqual((status, body["code"]), (503, "CLIENT_NOT_FOUND"), body)

    def test_malformed_bodies(self):
        cases = [(b"[]", 400, "BAD_REQUEST"), (b"[1]", 400, "BAD_REQUEST"), (b'"x"', 400, "BAD_REQUEST"),
                 (b"5", 400, "BAD_REQUEST"), (b"null", 400, "BAD_REQUEST"), (b"{", 400, "BAD_REQUEST"),
                 (b"\xff\xfe", 400, "BAD_REQUEST"), (b"", 200, "UNKNOWN_COMMAND"), (b"{}", 200, "UNKNOWN_COMMAND"),
                 (b'{"type": null}', 200, "UNKNOWN_COMMAND"), (b'{"type": []}', 200, "UNKNOWN_COMMAND"),
                 (b'{"type": {}}', 200, "UNKNOWN_COMMAND"), (b'{"type": 5}', 200, "UNKNOWN_COMMAND"),
                 (b'{"type": "nope"}', 200, "UNKNOWN_COMMAND")]
        for raw, want_status, want_code in cases:
            with self.subTest(raw=raw):
                self.use(action_routes())
                status, body = self.action(None, raw_body=raw)
                self.assertEqual((status, body["code"]), (want_status, want_code), body)
                if want_code == "UNKNOWN_COMMAND":
                    self.assertEqual((body["ok"], body["status"]), (False, 400))
                    self.assertIn("type", body["params"])

    def test_bad_content_length_answers_400(self):
        status, body = self.call("POST", "/api/action", headers={"Content-Length": "abc"}, raw_body=b"")
        self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))

    def expect(self, a, code, http_status=400, routes=None, **kw):
        lcu = self.use(routes or action_routes(), **kw)
        status, body = self.action(a)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["ok"], body["status"], body["code"]), (False, http_status, code), body)
        return lcu, body

    def test_documented_validation_codes(self):
        cs_no_quit = action_routes()
        cs_no_quit["/lol-champ-select/v1/session"].update(showQuitButton=False, benchEnabled=False,
                                                          allowRerolling=False)
        no_champ = action_routes()
        no_champ["/lol-champ-select/v1/session"]["myTeam"][0]["championId"] = 0
        no_free_page = action_routes()
        no_free_page["/lol-perks/v1/pages"] = [{"id": 6, "name": "Default", "isEditable": True}]
        no_free_page["/lol-perks/v1/inventory"] = {"canAddCustomPage": False}
        cases = [
            ({"type": "create_custom", "preset": "nope"}, "UNKNOWN_CUSTOM_MODE", 400, None),
            ({"type": "create_custom", "preset": "aram", "pickType": "draft"}, "UNKNOWN_PICK_TYPE", 400, None),
            ({"type": "create_custom", "preset": "sr", "pickType": "nope"}, "UNKNOWN_PICK_TYPE", 400, None),
            ({"type": "change_pick_type", "pickType": "nope"}, "UNKNOWN_PICK_TYPE", 400, None),
            ({"type": "set_slot", "index": 2, "position": "TOP"}, "INVALID_SLOT", 400, None),
            ({"type": "set_slot", "index": 0, "position": "FILL"}, "INVALID_POSITION", 400, None),
            ({"type": "set_slot", "index": 0, "championId": 0}, "INVALID_CHAMPION", 400, None),
            ({"type": "set_slot", "index": 1, "championId": 1}, "SLOT_CHAMPION_TAKEN", 400, None),
            ({"type": "set_slot", "index": 1, "championId": 24}, "CHAMPION_NOT_OWNED", 400, None),
            ({"type": "set_slot", "index": 1}, "BAD_REQUEST", 400, None),
            ({"type": "positions", "first": "MID", "second": "TOP"}, "INVALID_POSITION", 400, None),
            ({"type": "positions", "first": "top", "second": "TOP"}, "INVALID_POSITION", 400, None),
            ({"type": "spells", "spell1": 4, "spell2": 4}, "SPELLS_NOT_ALLOWED", 400, None),
            ({"type": "spells", "spell1": 4, "spell2": 99}, "SPELLS_NOT_ALLOWED", 400, None),
            ({"type": "skin", "skinId": 1003}, "SKIN_NOT_SELECTABLE", 400, None),
            ({"type": "swap", "kind": "nope", "id": 1, "op": "accept"}, "INVALID_SWAP", 400, None),
            ({"type": "swap", "kind": "trade", "id": 1, "op": "nope"}, "INVALID_SWAP", 400, None),
            ({"type": "invite_answer", "invitationId": "i", "op": "maybe"}, "INVALID_OP", 400, None),
            ({"type": "send_message", "conversationId": "c", "body": "   "}, "EMPTY_MESSAGE", 400, None),
            ({"type": "send_message", "conversationId": "c", "body": "x" * 501}, "MESSAGE_TOO_LONG", 400, None),
            ({"type": "bench_swap", "championId": 103}, "BENCH_CHAMPION_UNAVAILABLE", 409, None),
            ({"type": "bench_swap", "championId": 22}, "BENCH_CHAMPION_UNAVAILABLE", 409, cs_no_quit),
            ({"type": "reroll"}, "REROLL_NOT_ALLOWED", 409, cs_no_quit),
            ({"type": "quit_champselect"}, "QUIT_NOT_ALLOWED", 409, cs_no_quit),
            ({"type": "apply_runes", "index": 0}, "PICK_CHAMPION_FIRST", 400, no_champ),
            ({"type": "apply_runes", "index": 3}, "RECOMMENDATION_NOT_FOUND", 400, None),
            ({"type": "apply_runes", "index": -1}, "RECOMMENDATION_NOT_FOUND", 400, None),
            ({"type": "apply_runes", "index": 0}, "NEED_OVERWRITE", 409, no_free_page),
            ({"type": "apply_runes", "index": 0, "overwritePageId": 99}, "PAGE_NOT_EDITABLE", 400, no_free_page),
            ({"type": "save_page", "pageId": 6, "primaryStyleId": 1, "subStyleId": 2,
              "selectedPerkIds": list(range(9))}, "PAGE_NOT_EDITABLE", 400, None),
            ({"type": "save_page", "pageId": 5, "primaryStyleId": 1, "subStyleId": 2,
              "selectedPerkIds": [1]}, "RUNES_INVALID", 400, None),
            ({"type": "save_page", "pageId": "new", "primaryStyleId": 1, "subStyleId": 2,
              "selectedPerkIds": list(range(9))}, "CANNOT_ADD_PAGE", 400, no_free_page),
            ({"type": "autopilot_save", "settings": {"enabled": True, "picks": [1]}}, "AUTOPILOT_OLD_APP", 400, None),
            ({"type": "autopilot_save", "settings": {"enabled": True, "roles": {"JUNGLE": {
                "picks": [{"id": 1, "spells": [4, 14]}]}}}}, "AUTOPILOT_JUNGLE_NEEDS_SMITE", 400, None),
            ({"type": "autopilot_save", "settings": {"enabled": True, "roles": {"TOP": {
                "picks": [{"id": 1, "spells": [4]}]}}}}, "AUTOPILOT_NEED_TWO_SPELLS", 400, None),
        ]
        no_temp = {("POST", "/lol-perks/v1/pages"): (400, {"message": "temporary pages not supported"})}
        for a, code, http_status, routes in cases:
            with self.subTest(action=a):
                kw = {"writes": no_temp} if code in ("NEED_OVERWRITE", "PAGE_NOT_EDITABLE") else {}
                lcu, body = self.expect(a, code, http_status, routes, **kw)
                if a["type"] not in ("apply_runes",):
                    self.assertEqual([w for w in lcu.written() if w[0] != "GET"], [])
                if code == "MESSAGE_TOO_LONG":
                    self.assertEqual(body["params"], {"max": 500})
                if code == "BENCH_CHAMPION_UNAVAILABLE":
                    self.assertEqual(body["params"], {"championId": a["championId"]})

    def test_garbage_ids_are_rejected_not_sent(self):
        """Identifiers that end up in client URLs: None/''/list must not be sent as "None" or "[]"."""
        for t, field in (("send_message", "conversationId"), ("invite_answer", "invitationId"),
                         ("bot_remove", "botUuid"), ("bot_update", "botUuid")):
            args = ACTIONS[t][0]
            for bad in (None, "", [], [1], {}, True):
                with self.subTest(type=t, value=bad):
                    lcu = self.use(action_routes())
                    status, body = self.action({"type": t, **args, field: bad})
                    self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)
                    self.assertEqual(lcu.written(), [])

    def test_send_message_body_types(self):
        for bad in (5, 1.5, True, [1], {"a": 1}):
            with self.subTest(body=bad):
                lcu = self.use(action_routes())
                status, body = self.action({"type": "send_message", "conversationId": "c", "body": bad})
                self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)
                self.assertEqual(lcu.written(), [])
        lcu = self.use(action_routes())
        self.action({"type": "send_message", "conversationId": 42, "body": "  hi  ", "group": False})
        self.assertEqual(lcu.calls, [("POST", "/lol-chat/v1/conversations/42/messages",
                                      {"body": "hi", "type": "chat"})])

    def test_positions_defaults_to_unselected(self):
        lcu = self.use(action_routes())
        self.action({"type": "positions"})
        self.assertEqual(lcu.calls[0][2], {"firstPreference": "UNSELECTED", "secondPreference": "UNSELECTED"})

    def test_bot_params_combinations(self):
        cases = [
            ({"team": "300"}, None),
            ({"team": 300}, None),
            ({"difficulty": "HARD"}, None),
            ({"team": 200}, {"teamId": "200"}),
            ({"position": "jungle"}, {"position": "JUNGLE"}),
            ({"position": None}, {"position": "JUNGLE"}),  # first free lane in team 100 (TOP is taken)
            ({"position": 5}, {"position": "JUNGLE"}),
            ({"position": ["TOP"]}, {"position": "JUNGLE"}),
            ({"difficulty": None}, {"botDifficulty": "RSINTERMEDIATE"}),
            ({"championId": "22"}, {"championId": 22}),
        ]
        for over, want in cases:
            with self.subTest(over=over):
                lcu = self.use(action_routes())
                a = {"type": "bot_add", "team": "100", "championId": 1, "difficulty": "RSINTRO", **over}
                status, body = self.action(a)
                if want is None:
                    self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)
                    self.assertEqual(lcu.written(), [])
                else:
                    self.assertEqual(body["ok"], True, body)
                    sent = lcu.calls[0][2]
                    for k, v in want.items():
                        self.assertEqual(sent[k], v)

    def test_bot_remove_team_validation(self):
        for team, ok in (("100", True), ("200", True), (200, True), (None, True), ("300", False), ("x", False)):
            with self.subTest(team=team):
                lcu = self.use(action_routes())
                status, body = self.action({"type": "bot_remove", "botUuid": "u1", "team": team})
                if ok:
                    self.assertEqual(body["ok"], True, body)
                else:
                    self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))
                    self.assertEqual(lcu.written(), [])

    def test_bot_update_falls_back_to_remove_and_add(self):
        writes = {("POST", f"/lol-lobby/v1/lobby/custom/bots/{n}/u1"): (404, {"message": "no"})
                  for n in ("bot", "u1", "n")}
        lcu = self.use(action_routes(), writes=writes)
        status, body = self.action({**ACTIONS["bot_update"][0], "type": "bot_update", "internalName": "n"})
        self.assertEqual(body["ok"], True, body)
        self.assertIn(("DELETE", "/lol-lobby/v1/lobby/custom/bots/n/u1/100"), lcu.written())
        self.assertEqual(lcu.written()[-1], ("POST", "/lol-lobby/v1/lobby/custom/bots"))
        self.assertEqual(lcu.calls[-1][2]["botUuid"], "")

    def test_lock_and_hover_bodies(self):
        for t, body in (("hover", {"championId": 103}), ("lock", {"championId": 103, "completed": True})):
            with self.subTest(type=t):
                lcu = self.use(action_routes())
                self.action({"type": t, "actionId": "1", "championId": "103"})
                self.assertEqual(lcu.calls, [("PATCH", "/lol-champ-select/v1/session/actions/1", body)])
        lcu = self.use(action_routes())
        self.action({"type": "lock", "actionId": 1, "championId": -1})  # -1 = no ban
        self.assertEqual(lcu.calls[0][2], {"championId": -1, "completed": True})

    def test_apply_runes_with_spells_notes(self):
        cases = [([4, 14], [4, 14], None), ([], None, "SPELLS_NO_DATA"), ([4, 99], None, "SPELLS_NOT_IN_MODE"),
                 ([4, 14], [1, 2], "SPELLS_REJECTED")]
        for rec_spells, after, code in cases:
            with self.subTest(spells=rec_spells, after=after):
                routes = action_routes()
                routes["/lol-perks/v1/recommended-pages/champion/1/position/MIDDLE/map/11"][0][
                    "summonerSpellIds"] = rec_spells
                if after:
                    routes["/lol-champ-select/v1/session"]["myTeam"][0].update(spell1Id=after[0], spell2Id=after[1])
                self.use(routes)
                status, body = self.action({"type": "apply_runes", "index": 0, "withSpells": True})
                self.assertEqual(body["ok"], True, body)
                self.assertEqual(body.get("spellsCode"), code)
                if code:
                    self.assertIsInstance(body["spells"], str)
                    self.assertIsInstance(body["spellsParams"], dict)

    def test_apply_runes_uses_a_temporary_page_like_the_client(self):
        lcu = self.use(action_routes(), writes={("POST", "/lol-perks/v1/pages"): (200, {"id": 42})})
        status, body = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual(body["ok"], True, body)
        self.assertEqual(lcu.written(), [("POST", "/lol-perks/v1/pages"), ("PUT", "/lol-perks/v1/currentpage")])
        sent = lcu.calls[0][2]
        self.assertEqual(sent["isTemporary"], True)
        self.assertEqual(sent["isRecommendationOverride"], False)
        self.assertEqual((sent["recommendationChampionId"], sent["recommendationIndex"]), (1, 0))
        self.assertEqual((sent["primaryStyleId"], sent["subStyleId"], sent["selectedPerkIds"]),
                         (8000, 8100, list(range(9))))
        self.assertTrue(sent["name"].startswith("Annie"), sent["name"])
        self.assertEqual(lcu.calls[1][2], 42)
        # The user's own pages (and an old "Kumanda" page) are left alone.
        self.assertNotIn(("PUT", "/lol-perks/v1/pages/5"), lcu.written())

    def test_apply_runes_reuses_the_temporary_page(self):
        routes = action_routes()
        routes["/lol-perks/v1/pages"].append({"id": 9, "name": "Ahri", "isTemporary": True, "isEditable": True,
                                              "order": 0, "recommendationIndex": 1})
        routes["/lol-perks/v1/inventory"] = {"canAddCustomPage": False}
        lcu = self.use(routes)
        status, body = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual(body["ok"], True, body)
        self.assertEqual(lcu.written(), [("PUT", "/lol-perks/v1/pages/9"), ("PUT", "/lol-perks/v1/currentpage")])
        sent = lcu.calls[0][2]
        self.assertEqual((sent["id"], sent["order"], sent["isTemporary"], sent["recommendationIndex"]), (9, 0, True, 0))
        self.assertTrue(sent["name"].startswith("Annie"), sent["name"])

    def test_apply_runes_falls_back_when_the_client_rejects_temporary_pages(self):
        lcu = self.use(action_routes(), writes={("POST", "/lol-perks/v1/pages"): (400, {"message": "nope"})})
        status, body = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual(body["ok"], True, body)
        self.assertEqual(lcu.written(), [("POST", "/lol-perks/v1/pages"), ("PUT", "/lol-perks/v1/pages/5"),
                                         ("PUT", "/lol-perks/v1/currentpage")])
        self.assertNotIn("isTemporary", lcu.calls[1][2])
        # The "Kumanda: Annie" page an earlier version created is reused, and keeps its name: pages are not renamed.
        self.assertEqual(lcu.calls[1][2]["name"], "Kumanda: Annie")

    def fallback_write(self, pages, action=None, can_add=True):
        """apply_runes when the client rejects the temporary page: (reply, the writes to normal pages)."""
        class RejectsTemporary(FakeLCU):
            def request(self, method, path, body=None, raw=False, timeout=5):
                if method == "POST" and path == "/lol-perks/v1/pages" and (body or {}).get("isTemporary"):
                    return 400, {"message": "nope"}
                return super().request(method, path, body, raw=raw, timeout=timeout)

        routes = action_routes()
        routes["/lol-perks/v1/pages"] = pages
        routes["/lol-perks/v1/inventory"] = {"canAddCustomPage": can_add}
        self.reset_caches()
        server.lcu = RejectsTemporary(routes, write=(200, {"id": 42}))
        status, reply = self.action({"type": "apply_runes", "index": 0, **(action or {})})
        return reply, [c for c in server.lcu.calls if c[1].startswith("/lol-perks/v1/pages")]

    def test_apply_runes_does_not_rename_the_page_it_writes_to(self):
        own = {"id": 5, "name": "League Remote: Annie", "isEditable": True}
        mine = {"id": 7, "name": "My AP page", "isEditable": True}
        # A page an earlier version created keeps the name it has.
        reply, writes = self.fallback_write([own, mine])
        self.assertEqual(reply["ok"], True, reply)
        self.assertEqual((writes[0][0], writes[0][1], writes[0][2]["name"]),
                         ("PUT", "/lol-perks/v1/pages/5", "League Remote: Annie"))
        # A page the user chose to overwrite keeps the user's name for it.
        reply, writes = self.fallback_write([mine], action={"overwritePageId": 7}, can_add=False)
        self.assertEqual(reply["ok"], True, reply)
        self.assertEqual((writes[0][1], writes[0][2]["name"]), ("/lol-perks/v1/pages/7", "My AP page"))
        # ... and is used again next time without asking, found by id since its name says nothing.
        status, reply = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual(reply["ok"], True, reply)
        again = [c for c in server.lcu.calls if c[1].startswith("/lol-perks/v1/pages")][-1]
        self.assertEqual((again[0], again[1], again[2]["name"]), ("PUT", "/lol-perks/v1/pages/7", "My AP page"))

    def test_a_new_rune_page_is_named_like_the_client_does_not_after_the_app(self):
        mine = {"id": 7, "name": "My AP page", "isEditable": True}
        reply, writes = self.fallback_write([mine])
        self.assertEqual(reply["ok"], True, reply)
        method, path, body = writes[0]
        self.assertEqual((method, path), ("POST", "/lol-perks/v1/pages"))
        self.assertTrue(body["name"].startswith("Annie"), body["name"])
        self.assertNotIn("League Remote", body["name"])
        self.assertNotIn("Kumanda", body["name"])
        # The page it just made (id 42) is reused, under the same name.
        server.lcu.routes["/lol-perks/v1/pages"] = [mine, {"id": 42, "name": body["name"], "isEditable": True}]
        status, reply = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual(reply["ok"], True, reply)
        again = [c for c in server.lcu.calls if c[1].startswith("/lol-perks/v1/pages")][-1]
        self.assertEqual((again[0], again[1], again[2]["name"]), ("PUT", "/lol-perks/v1/pages/42", body["name"]))

    def test_save_page_keeps_the_name_of_an_existing_page(self):
        pages = [{"id": 5, "name": "My AP page", "isEditable": True},
                 {"id": 8, "name": "Kumanda: Annie", "isEditable": True}]
        base = {k: v for k, v in ACTIONS["save_page"][0].items() if k != "name"}
        cases = (
            (5, None, "My AP page"),             # no name given: the page keeps its own
            (5, "", "My AP page"),
            (5, "Kumanda: Ahri", "My AP page"),  # what apps up to 1.7.2 fill in by themselves is not a choice
            (5, "Poke build", "Poke build"),     # a name the user typed is used
            (8, None, "Kumanda: Annie"),         # whatever the name is, it stays
            (8, "Kumanda: Ahri", "Kumanda: Annie"),
            ("new", "Poke build", "Poke build"),
        )
        for page_id, name, expected in cases:
            with self.subTest(pageId=page_id, name=name):
                routes = action_routes()
                routes["/lol-perks/v1/pages"] = pages
                lcu = self.use(routes, write=(200, {"id": 77}))
                action = {**base, "type": "save_page", "pageId": page_id}
                if name is not None:
                    action["name"] = name
                status, body = self.action(action)
                self.assertEqual(body["ok"], True, body)
                self.assertEqual(lcu.calls[0][2]["name"], expected)
        for name in (None, "", "Kumanda", "Kumanda: Ahri"):  # a new page with no name of the user's
            with self.subTest(new=name):
                lcu = self.use(action_routes(), write=(200, {"id": 77}))
                action = {**base, "type": "save_page", "pageId": "new"}
                if name is not None:
                    action["name"] = name
                status, body = self.action(action)
                self.assertEqual(body["ok"], True, body)
                given = lcu.calls[0][2]["name"]
                self.assertTrue(given)
                self.assertNotIn("Kumanda", given)
                self.assertNotIn("League Remote", given)

    def test_rune_page_not_made_current_is_an_error(self):
        writes = {("POST", "/lol-perks/v1/pages"): (200, {"id": 42}),
                  ("PUT", "/lol-perks/v1/currentpage"): (500, {"message": "nope"})}
        self.use(action_routes(), writes=dict(writes))
        status, body = self.action({"type": "apply_runes", "index": 0})
        self.assertEqual((body["ok"], body["status"]), (False, 500), body)
        self.use(action_routes(), write=(200, {"id": 77}),
                 writes={("PUT", "/lol-perks/v1/currentpage"): (500, {"message": "nope"})})
        status, body = self.action({**ACTIONS["save_page"][0], "type": "save_page", "pageId": "new"})
        self.assertEqual((body["ok"], body["status"]), (False, 500), body)

    def test_save_page_new_and_existing(self):
        for page_id, write in (("new", ("POST", "/lol-perks/v1/pages")), (5, ("PUT", "/lol-perks/v1/pages/5")),
                               ("5", ("PUT", "/lol-perks/v1/pages/5"))):
            with self.subTest(pageId=page_id):
                lcu = self.use(action_routes(), write=(200, {"id": 77}))
                status, body = self.action({**ACTIONS["save_page"][0], "type": "save_page", "pageId": page_id})
                self.assertEqual(body["ok"], True, body)
                self.assertEqual(lcu.written()[0], write)
                self.assertEqual(lcu.written()[-1], ("PUT", "/lol-perks/v1/currentpage"))
        for bad in (None, "abc", [], {}):
            with self.subTest(pageId=bad):
                self.use(action_routes())
                status, body = self.action({**ACTIONS["save_page"][0], "type": "save_page", "pageId": bad})
                self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"), body)


# ---------------------------------------------------------------------------
# 3. Lobby shapes, pick type, bots, invites
# ---------------------------------------------------------------------------
def human(n, team_leader=False):
    return {"puuid": f"p{n}", "summonerId": 100 + n, "gameName": f"P{n}", "isLeader": team_leader, "ready": True,
            "firstPositionPreference": "", "secondPositionPreference": ""}


def bot(n, champ=1, position="TOP"):
    return {"isBot": True, "botChampionId": champ, "botUuid": f"b{n}", "botDifficulty": "RSINTRO",
            "botPosition": position, "summonerInternalName": ""}


class LobbyCombosTest(Base, StateShape):
    def state(self, lb, phase="Lobby"):
        routes = base_routes(phase)
        routes["/lol-lobby/v2/lobby"] = lb
        self.use(routes)
        st = server.build_state()
        self.check_state(st, phase)
        return st["lobby"]

    def test_queue_lobby_shapes(self):
        for leader in (True, False):
            for others in (0, 1, 4):
                with self.subTest(leader=leader, others=others):
                    me = {**human(0, leader), "puuid": "me"}
                    members = [me] + [human(i, not leader and i == 1) for i in range(1, others + 1)]
                    lb = lobby(leader=leader, members=members)
                    lb["localMember"] = me
                    out = self.state(lb)
                    self.assertEqual((out["isCustom"], out["isLeader"], out["pickType"], out["pickTypes"]),
                                     (False, leader, None, []))
                    self.assertEqual(len(out["members"]), others + 1)
                    self.assertTrue(all(m["team"] is None for m in out["members"]))
                    self.assertEqual([m["isMe"] for m in out["members"]], [True] + [False] * others)
                    self.assertEqual(out["queueName"], "Ranked Solo/Duo")

    def test_custom_lobby_shapes(self):
        presets = [("CLASSIC", 11, 3100, "custom_sr", ["blind", "draft", "allRandom", "tournament"]),
                   ("ARAM", 12, 3200, "custom_aram", []), ("PRACTICETOOL", 11, 3140, "practice", [])]
        teams = {"empty": ([], []), "me_only": (None, []), "bots": (None, [bot(1), bot(2, 22, "MIDDLE")]),
                 "full": (None, [bot(i) for i in range(5)])}
        for mode, map_id, qid, code, picks in presets:
            for team_name, (t100, t200) in teams.items():
                for leader in (True, False):
                    with self.subTest(mode=mode, teams=team_name, leader=leader):
                        me = {**human(0, leader), "puuid": "me"}
                        if t100 is None:
                            t100 = [me] + ([bot(9 + i) for i in range(4)] if team_name == "full" else [])
                        lb = lobby(custom=True, leader=leader, queue_id=qid, team100=t100, team200=t200,
                                   gameMode=mode, mapId=map_id, pickType="SimulPickStrategy")
                        lb["localMember"] = me
                        out = self.state(lb)
                        self.assertEqual((out["isCustom"], out["queueNameCode"], out["pickTypes"], out["isLeader"]),
                                         (True, code, picks, leader))
                        self.assertEqual(out["pickType"], "blind")
                        if t100 or t200:
                            self.assertEqual(len(out["members"]), len(t100) + len(t200))
                            self.assertEqual({m["team"] for m in out["members"]},
                                             {100} | ({200} if t200 else set()))
                        for m in out["members"]:
                            if m["bot"]:
                                self.assertIn(m["name"], {"Annie", "Ashe"})
                                self.assertTrue(m["botUuid"])

    def test_custom_pick_type_sources(self):
        cases = [({"pickType": "DraftModeSinglePickStrategy"}, None, "draft"),
                 ({"customMutatorName": "GAME_CFG_TEAM_BUILDER_RANDOM"}, None, "allRandom"),
                 ({"pickType": "TournamentPickStrategy"}, None, "tournament"),
                 ({}, 2, "draft"), ({}, 6, "tournament"), ({}, None, None), ({}, 99, None)]
        cases += [({"pickType": "SimulPickStrategy"}, None, "blind")]
        for gc, config_id, want in cases:
            with self.subTest(gc=gc, config_id=config_id):
                routes = base_routes("Lobby")
                # If the queue does not decide the type (unknown custom queue), lobby fields and the session are used
                routes["/lol-lobby/v2/lobby"] = lobby(custom=True, queue_id=3999, **gc)
                routes["/lol-gameflow/v1/session"] = {"gameData": {"queue": {"gameTypeConfig": {"id": config_id}}}}
                self.use(routes)
                self.assertEqual(server.build_state()["lobby"]["pickType"], want)

    def test_unknown_queue_names(self):
        for qid, code in ((420, None), (3110, "custom_draft"), (77777, "queue_unknown"), (None, "queue_unknown")):
            with self.subTest(queue=qid):
                out = self.state(lobby(queue_id=qid))
                self.assertEqual(out["queueNameCode"], code)
                if code == "queue_unknown":
                    self.assertEqual(out["queueNameParams"], {"id": qid})

    def test_not_ready_restriction(self):
        for phase in ("Lobby", "Matchmaking", "ReadyCheck"):
            for me_ready in (True, False):
                for other_ready in (True, False, None):
                    with self.subTest(phase=phase, me_ready=me_ready, other_ready=other_ready):
                        me = {**human(0, True), "puuid": "me", "ready": me_ready}
                        other = {**human(1), "ready": other_ready}
                        lb = lobby(members=[me, other, bot(1)])
                        lb["localMember"] = me
                        out = self.state(lb, phase)
                        codes = [r["code"] for r in out["restrictions"]]
                        want = phase == "Lobby" and me_ready and not other_ready
                        self.assertEqual("PlayersNotReady" in codes, want)
                        if want:
                            self.assertEqual(out["restrictions"][-1]["puuids"], ["p1"])

    def test_client_restrictions_listed(self):
        lb = lobby()
        lb["restrictions"] = [{"restrictionCode": "QPPartyPositionCoverageRestriction", "puuids": ["me"],
                               "restrictionArgs": {"x": "1"}}, {"restrictionCode": None}]
        out = self.state(lb, "Matchmaking")
        self.assertEqual(out["restrictions"][0], {"code": "QPPartyPositionCoverageRestriction", "puuids": ["me"],
                                                  "args": {"x": "1"}})
        self.assertEqual(out["restrictions"][1], {"code": "", "puuids": [], "args": {}})

    def test_change_pick_type_matrix(self):
        sr = dict(gameMode="CLASSIC", mapId=11, pickType="SimulPickStrategy")
        aram = dict(gameMode="ARAM", mapId=12)
        lobbies = {"queue": lobby(), "sr": lobby(custom=True, **sr), "aram": lobby(custom=True, **aram),
                   "none": None}
        for name, lb in lobbies.items():
            for leader in (True, False):
                for pick in ("blind", "draft", "nope", None):
                    with self.subTest(lobby=name, leader=leader, pick=pick):
                        routes = base_routes("Lobby")
                        if lb is None:
                            routes.pop("/lol-lobby/v2/lobby")
                        else:
                            routes["/lol-lobby/v2/lobby"] = copy.deepcopy(lb)
                            routes["/lol-lobby/v2/lobby"]["localMember"]["isLeader"] = leader
                        lcu = self.use(routes)
                        status, data = server.do_action({"type": "change_pick_type", "pickType": pick})
                        if name in ("queue", "none"):
                            self.assertEqual((status, data["code"]), (409, "NOT_CUSTOM_LOBBY"))
                        elif not leader:
                            self.assertEqual((status, data["code"]), (403, "NOT_LEADER"))
                        elif name == "aram" or pick not in ("blind", "draft"):
                            self.assertEqual((status, data["code"]), (400, "UNKNOWN_PICK_TYPE"))
                        elif pick == "blind":
                            self.assertEqual((status, data), (200, {"botsMissing": 0}))
                            self.assertEqual(lcu.written(), [])
                        else:
                            self.assertEqual(status, 200)
                            self.assertEqual(lcu.written()[:2], [("DELETE", "/lol-lobby/v2/lobby"),
                                                                 ("POST", "/lol-lobby/v2/lobby")])
                        if status >= 400:
                            self.assertEqual(lcu.written(), [])

    def test_change_pick_type_client_failures(self):
        bots = [bot(1), bot(2, 22, "nope")]
        lb = lobby(custom=True, team200=bots, gameMode="CLASSIC", mapId=11, pickType="SimulPickStrategy")
        cases = [
            ({("DELETE", "/lol-lobby/v2/lobby"): (500, {"message": "x"})}, 500, None),
            ({("POST", "/lol-lobby/v2/lobby"): (400, {"message": "x"})}, 400, None),
            ({("POST", "/lol-lobby/v1/lobby/custom/bots"): (400, {"message": "x"})}, 200, 2),
            ({}, 200, 0),
        ]
        for writes, want_status, missing in cases:
            with self.subTest(writes=list(writes)):
                routes = base_routes("Lobby")
                routes["/lol-lobby/v2/lobby"] = copy.deepcopy(lb)
                lcu = self.use(routes, writes=writes)
                status, data = server.do_action({"type": "change_pick_type", "pickType": "draft"})
                self.assertEqual(status, want_status)
                if missing is not None:
                    self.assertEqual(data, {"botsMissing": missing})
                    readded = [b for m, p, b in lcu.calls if p == "/lol-lobby/v1/lobby/custom/bots"]
                    self.assertEqual([b["position"] for b in readded], ["TOP", "MIDDLE"])
                    self.assertEqual({b["teamId"] for b in readded}, {"200"})

    def test_invites_in_social(self):
        cases = [
            ({"state": "Pending", "fromSummonerName": "A", "fromSummonerId": 9}, "A", None, 7),
            ({"state": "pending", "fromSummonerId": 9}, "Friend", None, 7),
            ({"state": "Pending", "fromSummonerId": 0}, "A friend", "unknown_friend", 0),
            ({"state": "Pending"}, "A friend", "unknown_friend", 0),
            ({"state": "Declined", "fromSummonerName": "A"}, None, None, None),
            ({"state": None}, None, None, None),
        ]
        for inv, name, code, icon in cases:
            with self.subTest(inv=inv):
                server._summoners.clear()
                server._summoner_misses.clear()
                routes = base_routes("None")
                routes["/lol-lobby/v2/received-invitations"] = [{"invitationId": "i", **inv}]
                self.use(routes)
                invites = server.build_state()["social"]["invites"]
                if name is None:
                    self.assertEqual(invites, [])
                else:
                    self.assertEqual((invites[0]["from"], invites[0]["fromCode"], invites[0]["fromIcon"]),
                                     (name, code, icon))
                    self.assertEqual(invites[0]["queue"], "")


# ---------------------------------------------------------------------------
# 4. Champion select (state, not autopilot)
# ---------------------------------------------------------------------------
def act(aid, kind, actor=0, in_progress=False, completed=False, champion=0):
    return {"id": aid, "type": kind, "actorCellId": actor, "isInProgress": in_progress, "completed": completed,
            "championId": champion}


def mate(cell, **kw):
    return {"cellId": cell, "assignedPosition": "", "championId": 0, "championPickIntent": 0, "gameName": f"M{cell}",
            "summonerId": cell + 1, **kw}


class ChampSelectCombosTest(Base, StateShape):
    def cs(self, session, pickable=(1, 22), bannable=(1, 22), extra=None):
        routes = base_routes("ChampSelect")
        routes["/lol-champ-select/v1/session"] = session
        routes["/lol-champ-select/v1/pickable-champion-ids"] = list(pickable) if pickable is not None else None
        routes["/lol-champ-select/v1/bannable-champion-ids"] = list(bannable) if bannable is not None else None
        routes.update(extra or {})
        self.use(routes)
        out = server.champ_select_state()
        self.check_champ_select(out)
        return out

    def test_ban_slot_values(self):
        """One value per ban action: the champion, -1 for a ban that ended without a champion (0 or -1 from the
        client), 0 while the turn is open."""
        self.assertEqual([server.ban_slot(a) for a in (
            act(1, "ban", 0, completed=True, champion=103), act(2, "ban", 1, completed=True, champion=0),
            act(3, "ban", 2, completed=True, champion=-1), act(4, "ban", 3, True, champion=22), act(5, "ban", 4))],
            [103, -1, -1, 0, 0])

    def test_blind_vs_draft_bans(self):
        blind = [[act(1, "pick", 0, True)], [act(2, "pick", 5)]]
        draft = [[act(10, "ban", 0, completed=True, champion=103), act(11, "ban", 5, completed=True, champion=22),
                  act(12, "ban", 1, completed=True, champion=-1)], [act(1, "pick", 0, True)]]
        # A player who banned nothing keeps the slot (-1), so the bans after it do not move a slot to the left.
        for name, actions, has_bans, mine, theirs in (("blind", blind, False, [], []),
                                                      ("draft", draft, True, [103, -1], [22])):
            with self.subTest(mode=name):
                s = cs_session(actions=actions, myTeam=[mate(0), mate(1)], theirTeam=[mate(5)])
                out = self.cs(s)
                self.assertEqual(out["hasBans"], has_bans)
                self.assertEqual((out["bansMine"], out["bansTheirs"]), (mine, theirs))
                self.assertEqual(out["bans"], [c for c in mine + theirs if c > 0])
                self.assertEqual(out["myAction"]["type"], "pick")
                self.assertEqual(out["currentActionType"], "pick")

    def test_timer_variants(self):
        cases = [({}, "", 0, 0), (None, "", 0, 0), ({"phase": "PLANNING", "isInfinite": True,
                                                    "adjustedTimeLeftInPhase": 9000, "totalTimeInPhase": 9000},
                                                   "PLANNING", 0, 0),
                 ({"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 25500, "totalTimeInPhase": 30000},
                  "BAN_PICK", 25, 30),
                 ({"phase": "FINALIZATION", "adjustedTimeLeftInPhase": None, "totalTimeInPhase": None},
                  "FINALIZATION", 0, 0),
                 ({"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 5000, "internalNowInEpochMs": 1}, "BAN_PICK", 0, 0)]
        for timer, phase, left, total in cases:
            with self.subTest(timer=timer):
                s = cs_session(timer=timer)
                out = self.cs(s)
                self.assertEqual((out["timerPhase"], out["timeLeft"], out["timeTotal"]), (phase, left, total))

    def test_planning_intent(self):
        for intent, action_champ, want in ((0, 0, 0), (103, 0, 103), (103, 22, 22)):
            with self.subTest(intent=intent, action_champ=action_champ):
                s = cs_session(timer={"phase": "PLANNING"},
                               actions=[[act(1, "pick", 0, True, champion=action_champ)]],
                               myTeam=[mate(0, championPickIntent=intent)])
                out = self.cs(s)
                self.assertEqual(out["myAction"], {"id": 1, "type": "pick", "championId": want, "intent": True})
                self.assertIsNone(out["currentActionType"])
                self.assertTrue(all(p["acting"] is None for p in out["myTeam"]))

    def test_missing_local_player_cell(self):
        for value in ("missing", None, 99):
            with self.subTest(cell=value):
                s = cs_session(myTeam=[mate(0), mate(1)])
                if value == "missing":
                    del s["localPlayerCellId"]
                else:
                    s["localPlayerCellId"] = value
                out = self.cs(s)
                self.assertIsNone(out["myAction"])
                self.assertIsNone(out["allowed"])
                self.assertFalse(any(p["isMe"] for p in out["myTeam"]))
                self.assertEqual((out["myChampionId"], out["myPosition"], out["side"]), (0, "", "blue"))

    def test_their_team_shapes(self):
        cases = [([], 0), (None, 0), ([mate(5, nameVisibilityType="HIDDEN", gameName="Secret")], 1),
                 ([mate(5, isHumanoid=True, gameName="", summonerId=0)], 1)]
        for team, n in cases:
            with self.subTest(team=team):
                out = self.cs(cs_session(theirTeam=team))
                self.assertEqual(len(out["theirTeam"]), n)
                if team and team[0].get("nameVisibilityType") == "HIDDEN":
                    self.assertEqual((out["theirTeam"][0]["name"], out["theirTeam"][0]["bot"]), ("", False))
                if team and team[0].get("isHumanoid"):
                    self.assertTrue(out["theirTeam"][0]["bot"])

    def test_swaps(self):
        s = cs_session(myTeam=[mate(0), mate(1), mate(2)],
                       positionSwaps=[{"cellId": 1, "id": 11, "state": "AVAILABLE"},
                                      {"cellId": 0, "id": 10, "state": "AVAILABLE"}],
                       pickOrderSwaps=[{"cellId": 2, "id": 21, "state": "RECEIVED"}],
                       trades=[{"cellId": 1, "id": 31, "state": "SENT"}])
        out = self.cs(s)
        by_cell = {p["cellId"]: p["swaps"] for p in out["myTeam"]}
        self.assertEqual(by_cell[0], {})
        self.assertEqual(by_cell[1], {"position": {"id": 11, "state": "AVAILABLE"},
                                      "trade": {"id": 31, "state": "SENT"}})
        self.assertEqual(by_cell[2], {"order": {"id": 21, "state": "RECEIVED"}})
        for field in ("positionSwaps", "pickOrderSwaps", "trades"):
            with self.subTest(null=field):
                s2 = copy.deepcopy(s)
                s2[field] = None
                self.cs(s2)

    def test_aram_bench_and_rerolls(self):
        cases = [
            ({"benchEnabled": False, "benchChampions": [{"championId": 1}]}, None),
            ({"benchEnabled": True, "benchChampions": None}, []),
            ({"benchEnabled": True, "benchChampions": [{"championId": 22, "isPriority": True}, {"championId": 0},
                                                       {"championId": -1}, None, {"championId": "x"}]},
             [{"championId": 22, "isPriority": True, "owned": True}]),
            ({}, None),
        ]
        for over, bench in cases:
            with self.subTest(over=over):
                self.assertEqual(self.cs(cs_session(**over))["bench"], bench)
        for allow, n, want in ((False, 2, 0), (True, 2, 2), (True, None, 0), (True, -1, 0), (True, "2", 0)):
            with self.subTest(allow=allow, rerolls=n):
                out = self.cs(cs_session(allowRerolling=allow, rerollsRemaining=n))
                self.assertEqual(out["rerollsRemaining"], want)

    def test_aram_subset(self):
        sub = "/lol-lobby-team-builder/champ-select/v1/subset-champion-list"
        for allow in (True, False):
            for action in ("pick", "ban", "planning", "none"):
                for listed in ([1, 22, 103], [], None, [0, -1, "x"]):
                    with self.subTest(allow=allow, action=action, listed=listed):
                        s = cs_session(allowSubsetChampionPicks=allow)
                        if action == "ban":
                            s["actions"] = [[act(1, "ban", 0, True)]]
                        elif action == "planning":
                            s["timer"] = {"phase": "PLANNING"}
                        elif action == "none":
                            s["actions"] = [[act(1, "pick", 5, True)]]
                        out = self.cs(s, extra={sub: listed} if listed is not None else {})
                        want = listed if (allow and action == "pick" and listed and listed[0] == 1) else None
                        self.assertEqual(out["subset"], want)

    def test_allowed_fallbacks(self):
        owned = [{"id": 1, "ownership": {"owned": True}}, {"id": 22, "freeToPlay": True},
                 {"id": 103, "ownership": {"rental": {"rented": True}}}, {"id": 5, "ownership": {}}]
        extra = {"/lol-champions/v1/owned-champions-minimal": owned}
        for kind in ("pick", "ban"):
            for client in ([1], [], [-1], None):
                with self.subTest(kind=kind, client=client):
                    s = cs_session(actions=[[act(1, kind, 0, True)]],
                                   theirTeam=[mate(5, championId=22)])
                    out = self.cs(s, pickable=client, bannable=client, extra=extra)
                    if client == [1]:
                        self.assertEqual(out["allowed"], [1])
                    elif kind == "pick":
                        self.assertEqual(out["allowed"], [1, 103])
                    else:
                        self.assertEqual(out["allowed"], [1, 103])

    def test_side_and_skin(self):
        for team, locked, allow, side, selectable in ((1, 0, True, "blue", False), (2, 103, True, "red", True),
                                                      (2, 103, False, "red", False), (None, 103, None, "blue", False)):
            with self.subTest(team=team, locked=locked, allow=allow):
                s = cs_session(myTeam=[mate(0, team=team, championId=locked, selectedSkinId=103001)])
                if allow is not None:
                    s["allowSkinSelection"] = allow
                else:
                    s["allowSkinSelection"] = None
                out = self.cs(s)
                self.assertEqual((out["side"], out["skinSelectable"], out["skinId"]), (side, selectable, 103001))

    def test_arena_teams(self):
        """Arena: the client lists every player in myTeam. The own team is the cells that share the player's group of
        two (three in the trio queues), as the client's own screen groups them; everyone else is the other side."""
        arena = {"/lol-gameflow/v1/session": {"map": {"gameMode": "CHERRY", "id": 30}}}
        everyone = [mate(c) for c in range(16)]
        for queue, me, mine in ((1700, 5, [4, 5]), (1700, 0, [0, 1]), (1750, 5, [3, 4, 5]), (1750, 15, [15])):
            with self.subTest(queue=queue, me=me):
                s = cs_session(gameId=queue * 100 + me, queueId=queue, localPlayerCellId=me, myTeam=everyone,
                               theirTeam=[], actions=[[act(1, "pick", me, True)]])
                out = self.cs(s, extra=arena)
                self.assertEqual([p["cellId"] for p in out["myTeam"]], mine)
                self.assertEqual(len(out["theirTeam"]), 16 - len(mine))
        # Another mode with the same shape is left alone.
        s = cs_session(gameId=991, localPlayerCellId=5, myTeam=everyone[:10], theirTeam=[],
                       actions=[[act(1, "pick", 5, True)]])
        self.assertEqual(len(self.cs(s)["myTeam"]), 10)

    def test_mode_features(self):
        for mode, spells, runes, has_spells in (("CLASSIC", True, True, True), ("CHERRY", True, False, False),
                                                ("STRAWBERRY", True, False, False), ("URF", False, True, False)):
            with self.subTest(mode=mode):
                extra = {"/lol-gameflow/v1/session": {"map": {"gameMode": mode, "id": 11}}}
                if not spells:
                    extra["/lol-game-data/assets/v1/summoner-spells.json"] = []
                out = self.cs(cs_session(gameId=hash(mode)), extra=extra)
                self.assertEqual((out["hasRunes"], out["hasSpells"]), (runes, has_spells))

    def test_action_without_id(self):
        s = cs_session(actions=[[{"type": "pick", "actorCellId": 0, "isInProgress": True}]])
        out = self.cs(s)
        self.assertEqual(out["myAction"]["id"], None)


# ---------------------------------------------------------------------------
# 5. Game status and penalties
# ---------------------------------------------------------------------------
class GameStatusCombosTest(Base):
    def status(self, stats, events):
        def live(path):
            v = stats if path == "gamestats" else events
            if isinstance(v, BaseException):
                raise v
            return v

        server.reset_loading_timer()
        with mock.patch.object(server, "_live_json", side_effect=live):
            return server.game_status()

    def test_combinations(self):
        stats = {"ok": {"gameTime": 81.7}, "early": {"gameTime": 0.5}, "zero": {"gameTime": 0},
                 "null_time": {"gameTime": None}, "string": {"gameTime": "abc"}, "list": [1], "none": None,
                 "oserror": OSError("refused"), "valueerror": ValueError("bad json"),
                 "incomplete": http.client.IncompleteRead(b""), "badstatus": http.client.BadStatusLine("x")}
        events = {"start": {"Events": [{"EventName": "GameStart"}]}, "none": {"Events": []},
                  "null": {"Events": None}, "garbage": {"Events": [None, "x", 5, {"EventName": "GameStart"}]},
                  "dict": {"Events": {"EventName": "GameStart"}}, "list": [], "missing": None,
                  "oserror": OSError("refused"), "incomplete": http.client.IncompleteRead(b"")}
        for sname, s in stats.items():
            for ename, e in events.items():
                with self.subTest(stats=sname, events=ename):
                    out = self.status(s, e)
                    self.assertIsInstance(out["loaded"], bool)
                    if out["loaded"]:
                        self.assertEqual(set(out), {"loaded", "gameTime"})
                        self.assertIsInstance(out["gameTime"], int)
                    else:
                        self.assertEqual(set(out), {"loaded", "loadingSeconds"})
                    started = sname == "ok" or (sname in ("early", "zero", "null_time")
                                                and ename in ("start", "garbage"))
                    self.assertEqual(out["loaded"], started)

    def test_game_phases_in_state(self):
        for phase in ("GameStart", "InProgress", "Reconnect"):
            with self.subTest(phase=phase):
                self.use(base_routes(phase))
                with mock.patch.object(server, "_live_json", side_effect=lambda p: {"gameTime": 100}):
                    self.assertEqual(server.build_state()["game"], {"loaded": True, "gameTime": 100, "tft": False})
        for phase in ("WaitingForStats", "PreEndOfGame", "EndOfGame"):
            with self.subTest(phase=phase):
                self.use(base_routes(phase))
                self.assertNotIn("game", server.build_state())


class PenaltyCombosTest(Base):
    def penalty(self, routes, members=None):
        self.use(routes)
        return server.penalty_state(members)

    def test_partial_sources(self):
        full = base_routes()
        sources = ["/lol-lobby/v2/lobby/matchmaking/search-state", "/lol-leaver-buster/v1/ranked-restriction",
                   "/lol-leaver-buster/v1/notifications", "/lol-player-behavior/v1/ban",
                   "/lol-summoner/v1/current-summoner"]
        for src in sources:
            for name, value in VARIANTS.items():
                with self.subTest(source=src, variant=name):
                    routes = copy.deepcopy(full)
                    if value is None:
                        routes.pop(src)
                    else:
                        routes[src] = value
                    out = self.penalty(routes)
                    self.assertTrue(out is None or isinstance(out, dict))

    def test_nothing_is_none(self):
        self.assertIsNone(self.penalty({}))

    def test_queue_lockout_owner(self):
        members = [{"summonerId": 2, "name": "Arkadaş"}]
        for sid, mine, name in ((1, True, ""), (2, False, "Arkadaş"), (3, False, ""), (None, False, "")):
            with self.subTest(sid=sid):
                routes = {"/lol-summoner/v1/current-summoner": {"summonerId": 1},
                          "/lol-lobby/v2/lobby/matchmaking/search-state": {"errors": [
                              {"penaltyTimeRemaining": 5, "penalizedSummonerId": 3},
                              {"penaltyTimeRemaining": 271.6, "penalizedSummonerId": sid, "errorType": "QUEUE_DODGER"},
                              {"penaltyTimeRemaining": 0}, {"penaltyTimeRemaining": None}]}}
                out = self.penalty(routes, members)["queueLockout"]
                self.assertEqual(out, {"seconds": 272, "reason": "QUEUE_DODGER", "mine": mine, "name": name})

    def test_low_priority(self):
        members = [{"summonerId": 2, "name": "A"}, {"summonerId": 3, "name": "B"}]
        for ids, mine, names in (([1], True, []), ([2, 3], False, ["A", "B"]), ([1, 2, 9], True, ["A"]),
                                 (None, False, []), ([], False, [])):
            with self.subTest(ids=ids):
                routes = {"/lol-summoner/v1/current-summoner": {"summonerId": 1},
                          "/lol-lobby/v2/lobby/matchmaking/search-state": {"lowPriorityData": {
                              "penaltyTimeRemaining": 240.6, "penaltyTime": None, "penalizedSummonerIds": ids}}}
                out = self.penalty(routes, members)["lowPriority"]
                self.assertEqual(out, {"seconds": 241, "total": 0, "reason": "", "mine": mine, "names": names})

    def test_ban_and_warnings(self):
        cases = [({"isPermaBan": True}, {"permanent": True, "seconds": 0, "reason": ""}),
                 ({"timeUntilBanExpires": 86400000, "reason": "X"}, {"permanent": False, "seconds": 86400,
                                                                     "reason": "X"}),
                 ({"timeUntilBanExpires": 0}, None), ({"isPermaBan": None, "timeUntilBanExpires": None}, None)]
        for ban, want in cases:
            with self.subTest(ban=ban):
                out = self.penalty({"/lol-player-behavior/v1/ban": ban})
                self.assertEqual((out or {}).get("ban"), want)
        notes = [{"type": "PunishmentIncurred", "punishedGamesRemaining": 5}, {"type": "Other"},
                 {"type": "TaintedWarning"}, {"type": None}]
        out = self.penalty({"/lol-leaver-buster/v1/notifications": notes,
                            "/lol-leaver-buster/v1/ranked-restriction": {"punishedGamesRemaining": 2}})
        self.assertEqual(out, {"warnings": [{"type": "PunishmentIncurred", "games": 5},
                                            {"type": "TaintedWarning", "games": 0}],
                               "rankedRestriction": {"games": 2}})


# ---------------------------------------------------------------------------
# 6. Auth, desktop endpoints, single phone
# ---------------------------------------------------------------------------
class AuthCombosTest(HttpBase):
    KEYED = [("GET", "/api/state"), ("GET", "/api/queues"), ("GET", "/api/pair-info"), ("GET", "/icon/1"),
             ("GET", "/asset?p=/lol-game-data/assets/x.png"), ("POST", "/api/action"),
             ("POST", "/api/push/register"), ("POST", "/api/push/unregister")]

    def setUp(self):
        super().setUp()
        self.use(base_routes("None"))
        self.extra = [mock.patch.object(server, "desktop_info", lambda: {"desktop": True}),
                      mock.patch.object(server, "push_register", lambda b: (200, {"ok": True})),
                      mock.patch.object(server, "push_unregister", lambda b: (200, {"ok": True})),
                      mock.patch.object(server, "mode_list", lambda: [])]
        for p in self.extra:
            p.start()

    def tearDown(self):
        for p in self.extra:
            p.stop()
        super().tearDown()

    def req(self, method, path, **kw):
        body = {"type": "accept"} if method == "POST" else None
        return self.call(method, path, body, **kw)

    def test_key_variants(self):
        good = server.ACCESS_KEY
        variants = {"missing": (None, ""), "empty": ("", ""), "wrong": ("nope", ""), "prefix": (good[:-1], ""),
                    "longer": (good + "x", ""), "non_ascii_header": ("é" + good, ""),
                    "non_ascii_query": (None, "k=%C3%A9"), "query_good": (None, "k=" + good),
                    "header_good": (good, ""), "header_wrong_query_good": ("nope", "k=" + good)}
        for method, path in self.KEYED:
            for name, (key, query) in variants.items():
                with self.subTest(path=path, method=method, key=name):
                    sep = "&" if "?" in path else "?"
                    full = path + (sep + query if query else "")
                    status, body = self.req(method, full, key=key)
                    self.assertNotEqual(status, 500, body)
                    if name in ("query_good", "header_good"):
                        self.assertNotEqual(status, 401, body)
                    else:
                        self.assertEqual((status, body["code"]), (401, "BAD_KEY"), body)

    def test_unkeyed_endpoints(self):
        self.assertEqual(self.call("GET", "/api/hello", key=None)[0], 200)
        status, body = self.call("GET", "/api/pair-request?id=nope", key=None)
        self.assertEqual((status, body["status"]), (200, "expired"))
        self.assertEqual(self.call("GET", "/api/nope")[0], 404)
        self.assertEqual(self.call("POST", "/api/nope", {})[0], 404)

    def test_desktop_endpoint_matrix(self):
        for ip in ("127.0.0.1", "10.0.0.5"):
            for host in ("127.0.0.1", "localhost", "[::1]", "evil.example", ""):
                for header in ("1", "0", None):
                    with self.subTest(ip=ip, host=host, header=header):
                        type(self).client_ip = ip
                        h = {"Host": f"{host}:{self.port}" if host and not host.startswith("[") else host}
                        if header is not None:
                            h["X-Kumanda-Desktop"] = header
                        status, body = self.call("GET", "/api/desktop/info", headers=h, key=None)
                        ok = ip == "127.0.0.1" and host in ("127.0.0.1", "localhost", "[::1]") and header == "1"
                        if ok:
                            self.assertEqual((status, {k: v for k, v in body.items() if k != "rev"}), (200, {"desktop": True}))
                        else:
                            self.assertEqual((status, body["code"]), (403, "LOCAL_ONLY"))

    def test_desktop_bad_bodies(self):
        h = {"X-Kumanda-Desktop": "1"}
        for raw in (b"[]", b"{", b"5", b"null"):
            with self.subTest(raw=raw):
                status, body = self.call("POST", "/api/desktop/pair-decide", headers=h, key=None, raw_body=raw)
                self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))
        status, body = self.call("POST", "/api/desktop/pair-decide", {"id": "nope", "allow": True}, headers=h,
                                 key=None)
        self.assertEqual((status, body["code"]), (404, "PAIR_EXPIRED"))

    def test_single_phone_rule(self):
        type(self).client_ip = "10.0.0.2"
        self.assertEqual(self.call("GET", "/api/state", headers={"X-Kumanda-Device": "iPhone 11"})[0], 200)
        type(self).client_ip = "10.0.0.3"
        # push registration too: one phone at a time gets notifications
        for method, path in (("GET", "/api/state"), ("POST", "/api/action"), ("GET", "/api/queues"),
                             ("POST", "/api/push/register")):
            with self.subTest(path=path):
                status, body = self.req(method, path, headers={"X-Kumanda-Device": "Pixel 8"})
                self.assertEqual((status, body["code"], body["params"]), (409, "PHONE_BUSY", {"device": "iPhone 11"}))
        for method, path in (("GET", "/icon/1"), ("POST", "/api/push/unregister")):
            with self.subTest(exempt=path):
                self.assertNotEqual(self.req(method, path)[0], 409)
        with self.subTest("wrong key is 401 before the phone rule"):
            self.assertEqual(self.call("GET", "/api/state", key="nope")[0], 401)
        type(self).client_ip = "127.0.0.1"
        with self.subTest("local browser is never busy"):
            self.assertEqual(self.call("GET", "/api/state")[0], 200)

    def test_kicked_phone(self):
        type(self).client_ip = "10.0.0.2"
        self.call("GET", "/api/state")
        server.disconnect_phone()
        for method, path in (("GET", "/api/state"), ("POST", "/api/action")):
            with self.subTest(path=path):
                status, body = self.req(method, path)
                self.assertEqual((status, body["code"]), (409, "PHONE_KICKED"))
        type(self).client_ip = "10.0.0.3"
        self.assertEqual(self.call("GET", "/api/state")[0], 200)

    def test_takeover_pair_request(self):
        type(self).client_ip = "10.0.0.7"
        try:
            for key, takeover in ((True, True), (None, False), ("nope", False), ("é", False)):
                with self.subTest(key=key):
                    with mock.patch.object(server, "other_phone_connected", return_value=True):
                        status, body = self.call("POST", "/api/pair-request", {"device": "iPhone"}, key=key)
                    self.assertEqual(status, 201, body)
                    self.assertEqual(body["takeover"], takeover)
                    self.assertEqual(body["code"], "", "no comparison code")
            for raw in (b"[]", b"{", b"x" * 5000):
                with self.subTest(raw=raw[:10]):
                    status, body = self.call("POST", "/api/pair-request", key=None, raw_body=raw)
                    self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))
        finally:
            with server.PAIR_REQUESTS._lock:
                server.PAIR_REQUESTS._items.clear()

    def test_state_over_http(self):
        status, body = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["serverName"], server.SERVER_NAME)
        self.assertIn("serverVersion", body)
        self.use(offline=True)
        status, body = self.call("GET", "/api/state")
        self.assertEqual((status, body["connected"]), (200, False))
        self.assertEqual(set(body), {"connected", "serverName", "serverVersion", "minAppVersion", "rev", "live",
                                     "desktopUpdate"})
        status, body = self.call("GET", "/api/runes")
        self.assertEqual((status, body["code"]), (503, "CLIENT_NOT_FOUND"))


if __name__ == "__main__":
    unittest.main()
