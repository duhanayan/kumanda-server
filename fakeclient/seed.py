"""Starting data of the simulated client, taken from the sanitized recordings of a real one.

Nothing here is a canned answer for a step of the recording walk. This module only lifts what is the same in every
step (the client's catalogs: queues, maps, champions, runes, spells) and one example of each object the world builds
many of (a lobby member, a rune page, an event payload), so that the objects the fake makes have every field of the
real ones.
"""

import copy
import functools
import json

from fakeclient import recorded

STEP = "none"  # the recording made right after the client started, before any walk


@functools.lru_cache(maxsize=None)
def _answer_text(template, step=STEP):
    status, body = recorded.answer(step, template)
    return status, json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def raw(template, step=STEP):
    """(status, JSON text) of a recorded answer: for answers served as they were recorded (no copy, no parsing)."""
    return _answer_text(template, step)


@functools.lru_cache(maxsize=None)
def _shared(template, step=STEP):
    return recorded.answer(step, template)[1]


def shared(template, step=STEP):
    """A recorded answer that the caller promises not to change (large catalogs)."""
    return _shared(template, step)


def fresh(template, step=STEP):
    """A private copy of a recorded answer."""
    return recorded.answer(step, template)[1]


# -- catalogs ----------------------------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=1)
def queues():
    return {q["id"]: q for q in shared("/lol-game-queues/v1/queues")}


# Fields of a queue that the game flow session does not repeat (found by comparing the two in the recordings).
QUEUE_FIELDS_NOT_IN_GAMEFLOW = (
    "gameSelectCategory", "gameSelectModeGroup", "gameSelectPriority", "hidePlayerPosition", "isEnabled",
    "isLimitedTimeQueue", "isSkillTreeQueue", "isVisible", "maxDivisionForPremadeSize2", "maxLobbySpectatorCount",
    "maxTierForPremadeSize2", "numberOfTeamsInLobby", "showQuickPlaySlotSelection", "teamVoiceEnabled")
GAME_TYPE_FIELDS_NOT_IN_GAMEFLOW = ("gameModeOverride", "numPlayersPerTeamOverride")


def gameflow_queue(queue_id):
    q = copy.deepcopy(queues()[queue_id])
    for key in QUEUE_FIELDS_NOT_IN_GAMEFLOW:
        q.pop(key, None)
    for key in GAME_TYPE_FIELDS_NOT_IN_GAMEFLOW:
        q.get("gameTypeConfig", {}).pop(key, None)
    return q


@functools.lru_cache(maxsize=1)
def _maps():
    """Map descriptions as the game flow session carries them, by (map id, game mode). The client's own map list
    was not recorded as an endpoint; the sessions of the walk hold the maps of the modes that were opened."""
    out = {}
    for run in recorded.index()["runs"]:
        for step in recorded.steps(run):
            entry = recorded.answers(step, run).get("/lol-gameflow/v1/session")
            if not entry or entry["status"] != 200:
                continue
            m = recorded.blob(entry["blob"]).get("map") or {}
            if m.get("id"):
                out.setdefault((m["id"], m.get("gameMode")), m)
    return out


def game_map(map_id, game_mode):
    """The map object for a queue. A mode that was never opened in the recordings gets the map of the same id with
    the mode's name set (its art paths are then those of another mode)."""
    maps = _maps()
    found = maps.get((map_id, game_mode))
    if found is None:
        found = next((m for (mid, _), m in sorted(maps.items(), key=lambda kv: str(kv[0])) if mid == map_id), None)
        found = found or next(iter(maps.values()))
        found = {**copy.deepcopy(found), "id": map_id, "gameMode": game_mode}
        return found
    return copy.deepcopy(found)


@functools.lru_cache(maxsize=1)
def champions():
    """{id: champion summary} without the "None" entry."""
    return {c["id"]: c for c in shared("/lol-game-data/assets/v1/champion-summary.json") if c["id"] > 0}


@functools.lru_cache(maxsize=1)
def real_champion_ids():
    """Champions a player can pick or ban. Ids from 60000 up are the client's entries for other game modes."""
    return tuple(sorted(i for i in champions() if i < 60000))


@functools.lru_cache(maxsize=1)
def owned_champions():
    return {c["id"]: c for c in shared("/lol-champions/v1/owned-champions-minimal")}


@functools.lru_cache(maxsize=1)
def playable_champion_ids():
    """Owned, free rotation or rented."""
    out = []
    for c in owned_champions().values():
        own = c.get("ownership") or {}
        if (own.get("owned") or c.get("freeToPlay") or (own.get("rental") or {}).get("rented")) and 0 < c["id"] < 60000:
            out.append(c["id"])
    return tuple(sorted(out))


@functools.lru_cache(maxsize=1)
def perks():
    return {p["id"]: p for p in shared("/lol-perks/v1/perks")}


@functools.lru_cache(maxsize=1)
def styles():
    return {s["id"]: s for s in shared("/lol-perks/v1/styles")}


@functools.lru_cache(maxsize=1)
def spells():
    return {s["id"]: s for s in shared("/lol-game-data/assets/v1/summoner-spells.json")}


def spells_for_mode(mode):
    return sorted(i for i, s in spells().items() if mode in (s.get("gameModes") or []))


@functools.lru_cache(maxsize=1)
def bots():
    """The bot champions of a Summoner's Rift custom game (the list the client shows there)."""
    return shared("/lol-lobby/v2/lobby/custom/available-bots", "02-custom-sr-blind")


# -- examples of objects the world builds ----------------------------------------------------------------------------
def me():
    return fresh("/lol-summoner/v1/current-summoner")


def chat_me():
    return fresh("/lol-chat/v1/me", "01-start")


def lobby_example():
    """A whole recorded lobby (a ranked one, alone): the world fills in its own values."""
    return fresh("/lol-lobby/v2/lobby", "02-lobby-ranked-solo")


def bot_member_example():
    lobby = fresh("/lol-lobby/v2/lobby", "03-custom-sr-blind-bot")
    return lobby["gameConfig"]["customTeam200"][0]


def champ_select_example():
    return fresh("/lol-champ-select/v1/session", "05-champselect-sr-blind")


def rune_pages():
    return fresh("/lol-perks/v1/pages")


def temporary_page_example():
    return next(p for p in fresh("/lol-perks/v1/pages", "01-start") if p["isTemporary"])


def recommended_pages(position, map_id):
    """The recorded recommendations (they are Annie's): for map 11 with or without a role, and for map 12."""
    if map_id == 12:
        template = "/lol-perks/v1/recommended-pages/champion/{championId}/position/NONE/map/12"
    elif position == "NONE":
        template = "/lol-perks/v1/recommended-pages/champion/{championId}/position/NONE/map/11"
    else:
        template = "/lol-perks/v1/recommended-pages/champion/{championId}/position/MIDDLE/map/11"
    return fresh(template)


def game_session_example():
    """The game flow session of a running custom game (recorded in phase Reconnect)."""
    return fresh("/lol-gameflow/v1/session", "ingame-reconnect")


@functools.lru_cache(maxsize=1)
def _event_examples():
    out = {}
    for e in recorded.events("run2"):
        out.setdefault(e["uri"], e["data"])
    return out


def event_example(uri):
    """The first recorded event payload of a resource (a private copy)."""
    return copy.deepcopy(_event_examples()[uri])


@functools.lru_cache(maxsize=1)
def _blank_gameflow_session():
    for e in recorded.events("run2"):
        if e["uri"] == "/lol-gameflow/v1/session" and e["data"]["gameData"]["queue"]["id"] == -1:
            return e["data"]
    raise LookupError("no empty game flow session in the recordings")


def blank_gameflow_session(phase):
    """The session the client announces while a lobby is being made or after it is left: no queue, no map."""
    return {**copy.deepcopy(_blank_gameflow_session()), "phase": phase}


def live(name):
    return recorded.live(name)
