"""The simulated League client: one signed-in player and everything the desktop app reads or changes.

    world = World(mode="real")              # "real": the real client's quirks; "fixed": the custom cancel works
    status, data = world.call("GET", "/lol-gameflow/v1/gameflow-phase")
    world.match_found(); world.clock.advance(12)   # what other players and time do is set by the test

`fakeclient.httpd.FakeClient` serves a world over HTTPS and WebSocket like the real client does.
"""

import base64
import copy

from fakeclient import seed
from fakeclient.champselect import ChampSelectMixin
from fakeclient.core import DESCRIBED, RECORDED, UNVERIFIED, Core, Raw, not_found, route
from fakeclient.game import GameMixin
from fakeclient.lobby import LobbyMixin
from fakeclient.perks import PerksMixin
from fakeclient.social import SocialMixin

MODES = ("real", "fixed")
TINY_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGM8sSqPgYGBiQEMABcEAeS7qmcXAAAA"
                            "AElFTkSuQmCC")
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgy"
    "PC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAACAAID"
    "ASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKB"
    "kaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZ"
    "mqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQF"
    "BgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5"
    "OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX"
    "2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDrKKKK8A9I/9k=")
TINY_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"><rect width="2" height="2" fill="#c8aa6e"/></svg>'
IMAGE_TYPES = {"png": ("image/png", TINY_PNG), "jpg": ("image/jpeg", TINY_JPEG), "jpeg": ("image/jpeg", TINY_JPEG),
               "svg": ("image/svg+xml", TINY_SVG)}
GAME_DATA_FILES = ("champion-summary.json", "perks.json", "perkstyles.json", "summoner-spells.json", "queues.json",
                   "maps.json")
# What a test may set with configure(); everything else of the world is changed through its functions.
SETTINGS = ("mode", "others_auto", "others_ready", "match_found_after", "swap_answer", "owned_page_count",
            "delete_search_stops_hidden_champ_select", "reject_temporary_pages", "cs_my_index", "cs_my_team",
            "position_prefs")


class World(LobbyMixin, ChampSelectMixin, GameMixin, PerksMixin, SocialMixin, Core):
    def __init__(self, mode="real", rate=1.0, clock=None):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        super().__init__(clock=clock, rate=rate)
        self.mode = mode
        self.timings = {}  # seconds of every timed step; areas add their own, tests may change them
        self._last_party = self.new_uuid()
        lobby = seed.lobby_example()
        self._lobby_example = lobby
        self._member_example = copy.deepcopy(lobby["localMember"])
        self._bot_example = seed.bot_member_example()
        session = seed.champ_select_example()
        self._cs_example = session
        self._cs_cell_example = copy.deepcopy(session["myTeam"][0])
        self._init_social()
        self._init_game()
        self._init_lobby()
        self._init_champ_select()
        self._init_perks()

    # -- answers served as recorded ------------------------------------------------------------------------------------
    @staticmethod
    def static(template, step=seed.STEP):
        status, text = seed.raw(template, step)
        return Raw(status, text)

    @route("GET", "/system/v1/builds", "Client version.", RECORDED)
    def get_builds(self, req):
        return self.static("/system/v1/builds")

    @route("GET", "/riotclient/region-locale", "Region and language of the client.", RECORDED)
    def get_region_locale(self, req):
        return self.static("/riotclient/region-locale")

    @route("GET", "/lol-champions/v1/owned-champions-minimal", "Every champion with the player's ownership.", RECORDED)
    def get_owned_champions(self, req):
        return self.static("/lol-champions/v1/owned-champions-minimal")

    @route("GET", "/lol-champion-mastery/v1/{puuid}/champion-mastery", "Champion mastery (the recorded player's, "
           "for every puuid).", RECORDED)
    def get_mastery(self, req):
        return self.static("/lol-champion-mastery/v1/{puuid}/champion-mastery")

    @route("GET", "/lol-game-queues/v1/queues", "Every queue with its availability.", RECORDED)
    def get_queues(self, req):
        return self.static("/lol-game-queues/v1/queues")

    @route("GET", "/lol-ranked/v1/ranked-stats/{puuid}", "Ranked standing (the recorded player's, for every puuid).",
           RECORDED)
    def get_ranked_stats(self, req):
        return self.static("/lol-ranked/v1/ranked-stats/{puuid}")

    @route("GET", "/lol-ranked/v1/current-ranked-stats", "The player's own ranked standing.", RECORDED)
    def get_current_ranked_stats(self, req):
        return self.static("/lol-ranked/v1/current-ranked-stats")

    @route("GET", "/lol-match-history/v1/recently-played-summoners", "Players of the last games.", RECORDED)
    def get_recently_played(self, req):
        return self.static("/lol-match-history/v1/recently-played-summoners")

    @route("GET", "/lol-match-history/v1/products/lol/{puuid}/matches", "Match history (the recorded player's, for "
           "every puuid; `begIndex` and `endIndex` are not applied).", RECORDED)
    def get_matches(self, req):
        return self.static("/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex=5")

    @route("GET", "/lol-match-history/v1/games/{gameId}", "One finished game in full (the recorded one, for every "
           "id).", RECORDED)
    def get_match(self, req):
        return self.static("/lol-match-history/v1/games/{gameId}")

    @route("GET", "/lol-game-data/assets/{path*}", "Game data. The six JSON files the desktop reads are served as "
           "recorded; every image path answers a tiny valid PNG, JPEG or SVG (by extension); anything else 404.",
           RECORDED)
    def get_asset(self, req):
        path = req.params["path"]
        if path.startswith("v1/") and path[3:] in GAME_DATA_FILES:
            return self.static("/lol-game-data/assets/" + path)
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if ext in IMAGE_TYPES and ".." not in path:
            if path.startswith("v1/champion-icons/"):
                name = path[len("v1/champion-icons/"):-len(ext) - 1]
                if not name.lstrip("-").isdigit() or (int(name) not in seed.champions() and int(name) != -1):
                    return not_found()
            ctype, data = IMAGE_TYPES[ext]
            return Raw(200, data, ctype)
        return not_found()

    # -- control: what tests read and set ------------------------------------------------------------------------------
    def configure(self, **settings):
        """Changes settings of the simulation: mode, others_auto, others_ready, match_found_after, swap_answer,
        owned_page_count, delete_search_stops_hidden_champ_select, reject_temporary_pages, cs_my_index, cs_my_team,
        position_prefs, rate (clock speed) and timings (a dict of seconds, merged)."""
        with self.lock:
            for key, value in settings.items():
                if key == "rate":
                    self.clock.set_rate(value)
                elif key == "timings":
                    unknown = set(value) - set(self.timings)
                    if unknown:
                        raise KeyError(f"unknown timings: {sorted(unknown)}")
                    self.timings.update({k: float(v) for k, v in value.items()})
                elif key == "mode":
                    if value not in MODES:
                        raise ValueError(f"mode must be one of {MODES}")
                    self.mode = value
                elif key in SETTINGS:
                    setattr(self, key, value)
                else:
                    raise KeyError(f"unknown setting {key!r}")

    def advance(self, seconds):
        """Steps the clock; timers that become due run before this returns."""
        self.clock.advance(seconds)

    def force_phase(self, phase):
        """Sets the game flow phase with nothing else changed: for phases no flow here leads to (FailedToLaunch,
        TerminatedInError, CheckedIntoTournament) and for odd states."""
        with self.lock:
            self.set_phase(phase)

    def slow_start(self, seconds=5.0, requests=20):
        """The real client answers slowly right after it starts (4 to 8 s a request were measured): the next
        `requests` requests take `seconds` real seconds each."""
        self.add_fault(".*", delay=seconds, times=requests)

    def state(self):
        """The whole world in one object (for tests and for looking at a running fake)."""
        with self.lock:
            cs = self.champ_select
            game = self.game
            return {
                "mode": self.mode, "phase": self.phase, "clock": {"now": self.clock.now(), "rate": self.clock.rate},
                "timings": dict(self.timings),
                "settings": {k: copy.deepcopy(getattr(self, k)) for k in SETTINGS},
                "summoner": copy.deepcopy(self.me),
                "lobby": self.lobby_dto() if self.lobby else None,
                "search": self._search_dto() if self.search else None,
                "champSelect": {"hidden": cs["hidden"], "strategy": cs["strategy"], "group": cs["group"],
                                "session": self._session_dto(cs)} if cs else None,
                "game": {"id": game["id"], "queueId": game["queueId"], "custom": game["custom"],
                         "stage": game["stage"], "gameTime": self.game_time(), "liveUp": self.live_up()} if game else None,
                "pages": [{"id": p["id"], "name": p["name"], "current": p["current"], "isTemporary": p["isTemporary"]}
                          for p in self._pages_dto()],
                "penalties": copy.deepcopy(self.penalties),
                "receivedInvitations": copy.deepcopy(self.received_invitations),
                "counts": {"requests": len(self.requests), "unknown": len(self.unknown), "events": self.event_seq},
            }


def routes_markdown():
    """The endpoint table of the README."""
    lines = ["| Method | Path | What it does | Checked against |", "|---|---|---|---|"]
    for method, template, doc, source in World.route_table():
        note = {RECORDED: "recording", DESCRIBED: "(from the API description)", UNVERIFIED: "(unverified)"}[source]
        lines.append(f"| {method} | `{template}` | {doc} | {note} |")
    return "\n".join(lines)
