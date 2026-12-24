"""Champion select of the simulated client: blind, draft (bans and picks in turns), tournament draft and ARAM."""

import copy
import random

from fakeclient import schema, seed
from fakeclient.core import NO_CONTENT, RECORDED, UNVERIFIED, not_found, route, rpc_error

NO_DELEGATE = "No active delegate"
LANES = ["top", "jungle", "middle", "bottom", "utility"]
SESSION = "/lol-champ-select/v1/session"


def no_delegate():
    return rpc_error(404, NO_DELEGATE)


def action_error(what):
    """The client's answer to a champion select change it refuses (the wording is unverified)."""
    return rpc_error(500, f"Error response for {what}: Unable to process action change: Received status Error: "
                          "INVALID_STATE instead of expected status of OK")


class ChampSelectMixin:
    def _init_champ_select(self):
        self.champ_select = None
        self.others_auto = True           # the other players act by themselves a moment after their turn starts
        self.swap_answer = None           # what a teammate answers to a swap request: "accept", "decline" or None
        self.delete_search_stops_hidden_champ_select = True  # unverified on the real client, see the README
        self.rng = random.Random(7)
        self.timings.update(planning=20.0, ban=30.0, reveal=3.0, pick=30.0, blind=90.0, aram_pick=15.0,
                            finalization=30.0, custom_finalization=10.0, aram_finalization=45.0, game_starting=1.0,
                            others_act=2.0, swap_answer=1.0)

    # -- building a session --------------------------------------------------------------------------------------------
    def _cell(self, cell_id, team, kind, person=None, position="", bot_champion=0):
        return {"cellId": cell_id, "team": team, "kind": kind, "person": person, "position": position, "championId": 0,
                "intent": 0, "skin": 0, "spell1": 0, "spell2": 0, "botChampion": bot_champion, "ward": -1}

    def _new_session(self, queue_id, custom, cells, strategy):
        q = seed.queues()[queue_id]
        me = next(c for c in cells if c["kind"] == "me")
        mode = q["gameMode"]
        default_spells = (4, 12) if mode != "ARAM" else (32, 4)
        for c in cells:
            if c["kind"] != "bot":
                c["spell1"], c["spell2"] = self.spell_prefs.get(mode, default_spells)
        chat = self.new_uuid()
        self.game_counter += 1
        cs = {"id": chat, "gameId": self.game_counter, "queueId": queue_id, "custom": custom, "cells": cells,
              "local": me["cellId"], "actions": [], "group": -1, "counter": 1, "strategy": strategy, "hidden": False,
              "bench": [], "benchEnabled": strategy == "aram", "allowRerolling": strategy == "aram",
              "rerolls": int((self.me.get("rerollPoints") or {}).get("numberOfRolls") or 0),
              "allowSubset": strategy == "aram", "subset": [], "bans": {1: [], 2: []},
              "swaps": {"trades": [], "pickOrderSwaps": [], "positionSwaps": []}, "timer": None, "timers": [],
              "ranked": bool(q.get("isRanked")), "customRequest": (self.lobby or {}).get("customRequest")}
        self.champ_select = cs
        return cs

    def _action(self, cs, cell, kind, turn):
        me_team = self._cs_me(cs)["team"]
        return {"actorCellId": cell["cellId"], "championId": 0, "completed": False, "duration": 0,
                "id": sum(len(g) for g in cs["actions"]), "isAllyAction": cell["team"] == me_team,
                "isInProgress": False, "pickTurn": turn, "type": kind}

    def _add_group(self, cs, cells, kind, turn):
        group = []
        cs["actions"].append(group)
        for cell in cells:
            group.append(self._action(cs, cell, kind, turn))

    def _build_actions(self, cs):
        strategy = cs["strategy"]
        humans = [c for c in cs["cells"] if c["kind"] != "bot"]
        team = {t: [c for c in cs["cells"] if c["team"] == t and c["kind"] != "bot"] for t in (1, 2)}
        if strategy in ("blind", "aram"):
            self._add_group(cs, humans, "pick", 0)
        elif strategy == "draft":
            self._add_group(cs, humans, "ban", 1)
            self._add_group(cs, humans[:1], "ten_bans_reveal", 1)
            # First pick alone, then two at a time, last pick alone.
            order = []
            a, b = list(team[1]), list(team[2])
            first = True
            while a or b:
                take = 1 if first else 2
                if a:
                    order.append(a[:take])
                    a = a[take:]
                first = False
                if b:
                    order.append(b[:2] if a or len(b) > 1 else b[:1])
                    b = b[2:] if a or len(b) > 1 else b[1:]
            for turn, cells in enumerate(order):
                self._add_group(cs, cells, "pick", turn + 2)
        elif strategy == "tournament":
            turn = 0

            def one(kind, t, index):
                nonlocal turn
                if team[t]:
                    turn += 1
                    self._add_group(cs, [team[t][index % len(team[t])]], kind, turn)
            for i in range(3):
                one("ban", 1, i)
                one("ban", 2, i)
            for t, i in ((1, 0), (2, 0), (2, 1), (1, 1), (1, 2), (2, 2)):
                one("pick", t, i)
            for i in range(3, 5):
                one("ban", 2, i)
                one("ban", 1, i)
            for t, i in ((2, 3), (1, 3), (1, 4), (2, 4)):
                one("pick", t, i)
            # Fewer than five players in a team: nobody picks twice.
            seen, kept = set(), []
            for group in cs["actions"]:
                key = (group[0]["type"], group[0]["actorCellId"])
                if group[0]["type"] == "pick" and key in seen:
                    continue
                seen.add(key)
                kept.append(group)
            cs["actions"] = kept
            for i, a in enumerate(a for g in kept for a in g):
                a["id"] = i

    def _champ_select_start_custom(self):
        lobby = self.lobby
        q = self._queue()
        strategy = {"SimulPickStrategy": "blind", "TeamBuilderDraftPickStrategy": "draft",
                    "TournamentPickStrategy": "tournament", "AllRandomPickStrategy": "aram"}.get(q.get("pickMode"),
                                                                                                    "blind")
        cells = []
        for team_id, team in ((100, 1), (200, 2)):
            for m in lobby["teams"][team_id]:
                if m["bot"]:
                    cells.append(self._cell(len(cells), team, "bot", None, m["position"].lower(), m["championId"]))
                else:
                    kind = "me" if m["summonerId"] == self.me["summonerId"] else "human"
                    cells.append(self._cell(len(cells), team, kind, self.people[m["summonerId"]],
                                            (m["first"] or "").lower()))
        cs = self._new_session(lobby["queueId"], True, cells, strategy)
        self.search = {"queueId": lobby["queueId"], "state": "Found", "since": self.clock.now(), "estimate": 0.0,
                       "readyCheck": None, "custom": True, "waited": 0.0}
        self.tb_queue_id = lobby["queueId"]
        self.tb_ready_state = "EveryoneReady"
        self.last_queued = {"lobbyId": lobby["partyId"], "queueId": lobby["queueId"], "isCustom": True}
        self._champ_select_open(cs)

    def _champ_select_start_matchmade(self, queue_id):
        q = seed.queues()[queue_id]
        strategy = {"TeamBuilderDraftPickStrategy": "draft", "AllRandomPickStrategy": "aram",
                    "TournamentPickStrategy": "tournament", "SimulPickStrategy": "blind"}.get(q.get("pickMode"))
        self.tb_ready_state = "EveryoneReady"
        if strategy is None:
            # Quick play: champions were chosen in the lobby, the game starts at once.
            slot = (self._me_member()["slots"] or [{}])[0]
            self.search = None
            self.emit("/lol-matchmaking/v1/search", "Delete", None)
            self._game_start(queue_id, False, my_champion=slot.get("championId") or 1,
                             my_spells=(slot.get("spell1") or 4, slot.get("spell2") or 14))
            return
        size = q.get("numPlayersPerTeam") or 5
        mates = [self.people[m["summonerId"]] for m in self._lobby_humans() if m["summonerId"] != self.me["summonerId"]]
        positions = list(LANES) if strategy == "draft" else [""] * size
        mine = self.position_prefs[0].lower() if strategy == "draft" else ""
        my_index = positions.index(mine) if mine in positions else self.cs_my_index % size
        cells, my_team = [], self.cs_my_team
        for team in (1, 2):
            for i in range(size):
                if team == my_team and i == my_index:
                    cells.append(self._cell(len(cells), team, "me", self.me_person(), positions[i]))
                elif team == my_team and mates:
                    cells.append(self._cell(len(cells), team, "human", mates.pop(0), positions[i]))
                else:
                    cells.append(self._cell(len(cells), team, "human", self.new_person(), positions[i]))
        cs = self._new_session(queue_id, False, cells, strategy)
        self.search = None
        self.emit("/lol-matchmaking/v1/search", "Delete", None)
        self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
        self._champ_select_open(cs)

    def _champ_select_open(self, cs):
        cs["quiet"] = True  # nothing is announced until the session is complete
        self._build_actions(cs)
        if cs["strategy"] == "draft":
            mates = [c for c in cs["cells"] if c["team"] == self._cs_me(cs)["team"] and c["kind"] == "human"]
            for kind in ("pickOrderSwaps", "positionSwaps"):
                cs["swaps"][kind] = [{"id": self.next_id(), "cellId": c["cellId"], "state": "AVAILABLE"} for c in mates]
        if cs["strategy"] == "aram":
            pool = list(seed.real_champion_ids())
            self.rng.shuffle(pool)
            cs["pool"] = pool
            mine = [c for c in pool if c in seed.playable_champion_ids()][:3] or pool[:3]
            cs["subset"] = mine
            cs["pool"] = [c for c in pool if c not in mine]
        self._perks_drop_temporary()
        self.set_phase("ChampSelect")
        self._search_changed()
        if self.lobby is not None:
            self._lobby_changed()
        self._chat_availability("dnd")
        self._chat_status_changed()
        if cs["strategy"] == "draft":
            self._cs_phase(cs, "PLANNING", self.timings["planning"])
        else:
            self._cs_next_group(cs)
        cs["quiet"] = False
        for uri in self._champ_select_uris():
            self.announce(uri, "Create")

    # -- reading -------------------------------------------------------------------------------------------------------
    def _cs(self):
        """The champion select the player can see (None while it runs on hidden after a custom cancel)."""
        cs = self.champ_select
        return cs if cs is not None and not cs["hidden"] else None

    @staticmethod
    def _cs_me(cs):
        return next(c for c in cs["cells"] if c["kind"] == "me")

    def _cs_cell(self, cs, cell_id):
        return next((c for c in cs["cells"] if c["cellId"] == cell_id), None)

    def _champ_select_uris(self):
        return (SESSION, "/lol-lobby-team-builder/champ-select/v1/session")

    def _cell_dto(self, cs, c):
        me = self._cs_me(cs)
        ally = c["team"] == me["team"]
        dto = copy.deepcopy(self._cs_cell_example)
        dto.update(cellId=c["cellId"], team=c["team"], pickTurn=0, wardSkinId=c["ward"] if ally else -1)
        locked = c["championId"]
        if not ally:
            # Opponents: no names, no ids, no spells; the champion once it is locked in a draft. A bot looks the same
            # (recorded: `isHumanoid` false and name visibility HIDDEN).
            shown = locked if cs["strategy"] in ("draft", "tournament") else 0
            dto.update(assignedPosition="", championId=shown, championPickIntent=0, gameName="", tagLine="",
                       nameVisibilityType="HIDDEN", puuid="", summonerId=0, selectedSkinId=0, spell1Id=0, spell2Id=0)
            return dto
        if c["kind"] == "bot":
            # Bots on the own team as the desktop's notes describe them (not in the recordings).
            dto.update(assignedPosition=c["position"], championId=c["botChampion"], championPickIntent=0, gameName="",
                       tagLine="", isHumanoid=True, nameVisibilityType="VISIBLE", puuid="", summonerId=0,
                       selectedSkinId=c["botChampion"] * 1000, spell1Id=0, spell2Id=0)
            return dto
        person = c["person"]
        hidden = cs["ranked"] and c["kind"] != "me"
        dto.update(assignedPosition=c["position"], championId=locked, championPickIntent=0 if locked else c["intent"],
                   gameName="" if hidden else person["gameName"], tagLine="" if hidden else person["tagLine"],
                   nameVisibilityType="HIDDEN" if hidden else ("UNHIDDEN" if cs["ranked"] else "VISIBLE"),
                   puuid="" if hidden else person["puuid"], summonerId=0 if hidden else person["summonerId"],
                   selectedSkinId=c["skin"], spell1Id=c["spell1"], spell2Id=c["spell2"])
        return dto

    def _timer_dto(self, cs):
        t = cs["timer"]
        return {"adjustedTimeLeftInPhase": t["left"], "internalNowInEpochMs": t["stamp"], "isInfinite": False,
                "phase": t["phase"], "totalTimeInPhase": t["total"]}

    def _session_dto(self, cs):
        me = self._cs_me(cs)
        dto = copy.deepcopy(self._cs_example)
        q = seed.queues()[cs["queueId"]]
        mine = sorted((c for c in cs["cells"] if c["team"] == me["team"]), key=lambda c: c["cellId"])
        theirs = sorted((c for c in cs["cells"] if c["team"] != me["team"]), key=lambda c: c["cellId"])
        simultaneous = cs["strategy"] in ("blind", "aram")
        dto.update(
            actions=copy.deepcopy(cs["actions"]), allowRerolling=cs["allowRerolling"],
            allowSubsetChampionPicks=cs["allowSubset"],
            allowBattleBoost=bool((q.get("gameTypeConfig") or {}).get("battleBoost")),
            bans={"myTeamBans": list(cs["bans"][me["team"]]), "numBans": 0,
                  "theirTeamBans": list(cs["bans"][3 - me["team"]])},
            benchChampions=[{"championId": c, "isPriority": False} for c in cs["bench"]],
            benchEnabled=cs["benchEnabled"],
            chatDetails={"mucJwtDto": {"channelClaim": cs["id"], "domain": "lol-champ-select", "jwt": "",
                                       "targetRegion": "eu1"},
                         "multiUserChatId": cs["id"], "multiUserChatPassword": ""},
            counter=cs["counter"], gameId=cs["gameId"], hasSimultaneousBans=simultaneous or cs["strategy"] == "draft",
            hasSimultaneousPicks=simultaneous, id=cs["id"], isCustomGame=cs["custom"], localPlayerCellId=cs["local"],
            myTeam=[self._cell_dto(cs, c) for c in mine], theirTeam=[self._cell_dto(cs, c) for c in theirs],
            pickOrderSwaps=copy.deepcopy(cs["swaps"]["pickOrderSwaps"]),
            positionSwaps=copy.deepcopy(cs["swaps"]["positionSwaps"]), trades=copy.deepcopy(cs["swaps"]["trades"]),
            queueId=cs["queueId"], rerollsRemaining=cs["rerolls"] if cs["allowRerolling"] else 0,
            showQuitButton=cs["custom"], timer=self._timer_dto(cs))
        return dto

    @route("GET", SESSION, "The champion select; 404 \"No active delegate\" outside one (and while a cancelled "
           "custom one runs on unseen).", RECORDED)
    def get_cs_session(self, req):
        cs = self._cs()
        return (200, self._session_dto(cs)) if cs else no_delegate()

    @route("GET", "/lol-lobby-team-builder/champ-select/v1/session", "The same session under the team builder's "
           "path (the client announces both).")
    def get_tb_cs_session(self, req):
        return self.get_cs_session(req)

    @route("GET", "/lol-champ-select/v1/session/my-selection", "The player's own cell.", RECORDED)
    def get_my_selection(self, req):
        cs = self._cs()
        return (200, self._cell_dto(cs, self._cs_me(cs))) if cs else no_delegate()

    @route("GET", "/lol-champ-select/v1/session/timer", "Timer of the running phase.", RECORDED)
    def get_cs_timer(self, req):
        cs = self._cs()
        return (200, self._timer_dto(cs)) if cs else no_delegate()

    @route("GET", "/lol-champ-select/v1/current-champion", "The locked champion's id, 0 before.", RECORDED)
    def get_current_champion(self, req):
        cs = self._cs()
        return (200, self._cs_me(cs)["championId"]) if cs else no_delegate()

    def _taken(self, cs):
        banned = set(cs["bans"][1]) | set(cs["bans"][2])
        picked = {c["championId"] for c in cs["cells"] if c["championId"]}
        return banned | picked

    def _pickable(self, cs):
        # Recorded in a custom game: every champion, sorted as text. A matchmade game offers what the player can play.
        pool = seed.real_champion_ids() if cs["custom"] else seed.playable_champion_ids()
        taken = self._taken(cs) if cs["strategy"] in ("draft", "tournament") else set()
        if cs["strategy"] == "aram":
            pool = cs["subset"]
        return sorted((c for c in pool if c not in taken), key=str)

    @route("GET", "/lol-champ-select/v1/pickable-champion-ids", "Champions the player may pick now.", RECORDED)
    def get_pickable(self, req):
        cs = self._cs()
        return (200, self._pickable(cs)) if cs else no_delegate()

    @route("GET", "/lol-champ-select/v1/bannable-champion-ids", "Champions that may be banned now. (The real client "
           "answered [] right after a blind pick started and the full list a few seconds later.)", RECORDED)
    def get_bannable(self, req):
        cs = self._cs()
        if not cs:
            return no_delegate()
        taken = self._taken(cs)
        return 200, [c for c in seed.real_champion_ids() if c not in taken]

    @route("GET", "/lol-champ-select/v1/disabled-champion-ids", "Champions switched off for this game (none).",
           RECORDED)
    def get_disabled(self, req):
        return (200, []) if self._cs() else no_delegate()

    @route("GET", "/lol-champ-select/v1/all-grid-champions", "The champion grid (served as recorded; the selection "
           "marks in it are not kept up to date).", RECORDED)
    def get_grid(self, req):
        return self.static("/lol-champ-select/v1/all-grid-champions")

    @route("GET", "/lol-lobby-team-builder/champ-select/v1/subset-champion-list", "ARAM: the champions offered to "
           "the player; [] in other modes; 404 outside champion select.", RECORDED)
    def get_subset(self, req):
        cs = self._cs()
        if not cs:
            return rpc_error(404, "There is no available pickable subset champion data for a current team builder "
                                  "session")
        return 200, list(cs["subset"]) if cs["allowSubset"] and not self._cs_me(cs)["championId"] else []

    @route("GET", "/lol-champ-select/v1/skin-carousel-skins", "Skins of the locked champion; [] before a champion "
           "is locked and outside champion select.", RECORDED)
    def get_skin_carousel(self, req):
        cs = self._cs()
        champion = self._cs_me(cs)["championId"] if cs else 0
        return 200, self._skins(champion) if champion else []

    def _skins(self, champion):
        """A base skin, an owned skin with one owned and one locked chroma, and a skin the player does not own."""
        name = (seed.champions().get(champion) or {}).get("name", str(champion))
        own = {"loyaltyReward": False, "owned": True, "rental": {"rented": False}, "xboxGPReward": False}
        out = []
        for index, (label, unlocked) in enumerate((("", True), ("Classic Edition", True), ("Locked Edition", False))):
            skin_id = champion * 1000 + index
            skin = schema.blank(
                "TeamBuilderDirect-SkinSelectorSkin", championId=champion, id=skin_id,
                name=f"{label} {name}".strip(), isBase=index == 0, isChampionUnlocked=True, unlocked=unlocked,
                stillObtainable=True, splashPath=f"/lol-game-data/assets/v1/champion-splashes/{champion}/{skin_id}.jpg",
                tilePath=f"/lol-game-data/assets/v1/champion-tiles/{champion}/{skin_id}.jpg",
                ownership={**own, "owned": unlocked})
            if index == 1:
                for n, owned in enumerate((True, False)):
                    child_id = skin_id * 10 + n + 1
                    skin["childSkins"].append(schema.blank(
                        "TeamBuilderDirect-SkinSelectorChildSkin", championId=champion, id=child_id,
                        name=f"{skin['name']} chroma {n + 1}", parentSkinId=skin_id, unlocked=owned,
                        isChampionUnlocked=True, colors=["#D33528", "#D33528"], ownership={**own, "owned": owned},
                        chromaPreviewPath=f"/lol-game-data/assets/v1/champion-chroma-images/{champion}/{child_id}.png",
                        splashPath=skin["splashPath"], tilePath=skin["tilePath"]))
            out.append(skin)
        return out

    # -- swaps ---------------------------------------------------------------------------------------------------------
    SWAP_KINDS = {"champion-swaps": "trades", "pick-order-swaps": "pickOrderSwaps", "position-swaps": "positionSwaps"}

    @route("GET", "/lol-champ-select/v1/session/trades", "Gone from the client: 404 \"Invalid URI format\" (the "
           "session still has a `trades` list; requests go to champion-swaps).", RECORDED)
    def get_trades(self, req):
        return not_found()

    @route("POST", "/lol-champ-select/v1/session/trades/{id}/{op}", "Gone from the client: 404, like GET.", UNVERIFIED)
    def post_trades(self, req):
        return not_found()

    @route("GET", "/lol-champ-select/v1/session/{kind}", "Swap offers by kind: champion-swaps, pick-order-swaps, "
           "position-swaps.", RECORDED)
    def get_swaps(self, req):
        field = self.SWAP_KINDS.get(req.params["kind"])
        if field is None:
            return None
        cs = self._cs()
        return (200, copy.deepcopy(cs["swaps"][field])) if cs else no_delegate()

    @route("POST", "/lol-champ-select/v1/session/{kind}/{id}/{op}", "Swap with a teammate: op is request (answers "
           "the swap), accept, decline or cancel (204).")
    def post_swap(self, req):
        field = self.SWAP_KINDS.get(req.params["kind"])
        op = req.params["op"]
        if field is None or op not in ("request", "accept", "decline", "cancel"):
            return None
        cs = self._cs()
        if not cs:
            return no_delegate()
        swap = next((s for s in cs["swaps"][field] if str(s["id"]) == req.params["id"]), None)
        what = f"POST /lol-lobby-team-builder/champ-select/v1/session/{req.params['kind']}/{req.params['id']}/{op}"
        if swap is None:
            return action_error(what)
        if op == "request":
            if swap["state"] != "AVAILABLE":
                return action_error(what)
            self._swap_states(cs, field, swap, "SENT")
            self._cs_touch(cs)
            if self.swap_answer in ("accept", "decline"):
                cs["timers"].append(self.clock.call_later(self.timings["swap_answer"], self.champ_select_swap_answer,
                                                          field, swap["id"], self.swap_answer == "accept"))
            return 200, copy.deepcopy(swap)
        if op == "accept":
            if swap["state"] != "RECEIVED":
                return action_error(what)
            self._swap_do(cs, field, swap)
        elif op == "decline":
            if swap["state"] != "RECEIVED":
                return action_error(what)
            self._swap_states(cs, field, swap, "AVAILABLE")
        else:
            if swap["state"] != "SENT":
                return action_error(what)
            self._swap_states(cs, field, swap, "AVAILABLE")
        self._cs_touch(cs)
        return NO_CONTENT

    @staticmethod
    def _swap_states(cs, field, swap, state):
        """One swap at a time: while one is open the others of its kind are busy."""
        for other in cs["swaps"][field]:
            other["state"] = "AVAILABLE" if state == "AVAILABLE" else "BUSY"
        swap["state"] = state

    def _swap_do(self, cs, field, swap):
        me, other = self._cs_me(cs), self._cs_cell(cs, swap["cellId"])
        if field == "trades":
            me["championId"], other["championId"] = other["championId"], me["championId"]
            me["skin"], other["skin"] = me["championId"] * 1000, other["championId"] * 1000
        elif field == "positionSwaps":
            me["position"], other["position"] = other["position"], me["position"]
        else:
            for group in cs["actions"]:
                for a in group:
                    if a["type"] == "pick" and not a["completed"] and a["actorCellId"] in (me["cellId"], other["cellId"]):
                        a["actorCellId"] = other["cellId"] if a["actorCellId"] == me["cellId"] else me["cellId"]
        self._swap_states(cs, field, swap, "AVAILABLE")

    def champ_select_swap_incoming(self, kind, cell_id=None):
        """A teammate asks the player to swap. kind: trade, order or position. Returns the swap id."""
        field = {"trade": "trades", "order": "pickOrderSwaps", "position": "positionSwaps"}[kind]
        with self.lock:
            cs = self.champ_select
            swap = next(s for s in cs["swaps"][field] if cell_id is None or s["cellId"] == cell_id)
            self._swap_states(cs, field, swap, "RECEIVED")
            self._cs_touch(cs)
            return swap["id"]

    def champ_select_swap_answer(self, field, swap_id, accept=True):
        """The teammate answers the player's own swap request."""
        with self.lock:
            cs = self.champ_select
            swap = next((s for s in cs["swaps"][field] if s["id"] == swap_id), None) if cs else None
            if swap is None or swap["state"] != "SENT":
                return
            if accept:
                self._swap_do(cs, field, swap)
            else:
                self._swap_states(cs, field, swap, "AVAILABLE")
            self._cs_touch(cs)

    # -- the player's changes ------------------------------------------------------------------------------------------
    def _find_action(self, cs, action_id):
        for index, group in enumerate(cs["actions"]):
            for a in group:
                if a["id"] == action_id:
                    return a, index
        return None, None

    @route("PATCH", "/lol-champ-select/v1/session/actions/{id}", "`{championId}` hovers (in the planning phase: "
           "shows the pick intent); with `completed: true` it locks the pick or ban. 204.", RECORDED)
    def patch_action(self, req):
        cs = self._cs()
        if not cs:
            return no_delegate()  # unverified for a write
        body = req.body if isinstance(req.body, dict) else {}
        action, group = self._find_action(cs, req.int_param("id"))
        me = self._cs_me(cs)
        what = f"PATCH /lol-lobby-team-builder/champ-select/v1/session/actions/{req.params['id']}"
        if action is None or action["actorCellId"] != me["cellId"] or action["completed"]:
            return action_error(what)
        champion = body.get("championId", action["championId"])
        planning = cs["timer"]["phase"] == "PLANNING"
        if not isinstance(champion, int) or isinstance(champion, bool):
            return action_error(what)
        if not (action["isInProgress"] or (planning and action["type"] == "pick")):
            return action_error(what)
        if champion > 0:
            allowed = self._pickable(cs) if action["type"] == "pick" else seed.real_champion_ids()
            if champion not in allowed or (action["type"] == "ban" and champion in self._taken(cs)):
                return action_error(what)
        if body.get("completed") and (planning or champion <= 0 and action["type"] == "pick"):
            return action_error(what)
        action["championId"] = champion
        if action["type"] == "pick":
            me["intent"] = champion
        if body.get("completed"):
            self._complete(cs, action, champion)
            self._cs_touch(cs)
            self._cs_group_check(cs)
        else:
            self._cs_touch(cs)
        return NO_CONTENT

    @route("POST", "/lol-champ-select/v1/session/actions/{id}/complete", "Answers 204 and does nothing (seen on the "
           "real client by the desktop's authors; locking needs PATCH with `completed: true`).", UNVERIFIED)
    def post_action_complete(self, req):
        return NO_CONTENT if self._cs() else no_delegate()

    @route("PATCH", "/lol-champ-select/v1/session/my-selection", "Sets `spell1Id` and `spell2Id`, `selectedSkinId`, "
           "`wardSkinId`. 204.", RECORDED)
    def patch_my_selection(self, req):
        cs = self._cs()
        if not cs:
            return no_delegate()  # unverified for a write
        body = req.body if isinstance(req.body, dict) else {}
        me = self._cs_me(cs)
        q = seed.queues()[cs["queueId"]]
        if "spell1Id" in body or "spell2Id" in body:
            s1, s2 = body.get("spell1Id", me["spell1"]), body.get("spell2Id", me["spell2"])
            allowed = seed.spells_for_mode(q["gameMode"])
            if s1 == s2 or s1 not in allowed or s2 not in allowed:
                return action_error("PATCH /lol-lobby-team-builder/champ-select/v1/session/my-selection")
            me["spell1"], me["spell2"] = s1, s2
            self.spell_prefs[q["gameMode"]] = (s1, s2)
        if "selectedSkinId" in body:
            skin = body["selectedSkinId"]
            owned = set()
            for s in self._skins(me["championId"]) if me["championId"] else []:
                if s["unlocked"]:
                    owned.add(s["id"])
                    owned.update(c["id"] for c in s["childSkins"] if c["unlocked"])
            if skin not in owned:
                return action_error("PATCH /lol-lobby-team-builder/champ-select/v1/session/my-selection")
            me["skin"] = skin
        if "wardSkinId" in body:
            me["ward"] = body["wardSkinId"]
        self._cs_touch(cs)
        return NO_CONTENT

    @route("POST", "/lol-champ-select/v1/session/my-selection/reroll", "ARAM: trades the champion for a random one; "
           "the old one goes to the bench. 204.")
    def post_reroll(self, req):
        cs = self._cs()
        if not cs:
            return no_delegate()
        me = self._cs_me(cs)
        if not cs["allowRerolling"] or cs["rerolls"] <= 0 or not me["championId"] or not cs.get("pool"):
            return action_error("POST /lol-lobby-team-builder/champ-select/v1/session/my-selection/reroll")
        cs["rerolls"] -= 1
        cs["bench"].append(me["championId"])
        new = next((c for c in cs["pool"] if c in seed.playable_champion_ids()), cs["pool"][0])
        cs["pool"].remove(new)
        self._set_champion(cs, me, new)
        self._cs_touch(cs)
        return NO_CONTENT

    @route("POST", "/lol-champ-select/v1/session/bench/swap/{championId}", "ARAM: takes a champion from the bench. "
           "204; for a champion the player does not own also 204, and nothing happens.")
    def post_bench_swap(self, req):
        cs = self._cs()
        if not cs:
            return no_delegate()
        champion = req.int_param("championId")
        me = self._cs_me(cs)
        if not cs["benchEnabled"] or champion not in cs["bench"] or not me["championId"]:
            return action_error(f"POST /lol-lobby-team-builder/champ-select/v1/session/bench/swap/{champion}")
        if champion not in seed.playable_champion_ids():
            return NO_CONTENT
        cs["bench"][cs["bench"].index(champion)] = me["championId"]
        self._set_champion(cs, me, champion)
        self._cs_touch(cs)
        return NO_CONTENT

    # -- the machine ---------------------------------------------------------------------------------------------------
    def _set_champion(self, cs, cell, champion):
        cell["championId"], cell["intent"], cell["skin"] = champion, 0, champion * 1000
        for group in cs["actions"]:
            for a in group:
                if a["type"] == "pick" and a["actorCellId"] == cell["cellId"]:
                    a["championId"] = champion

    def _complete(self, cs, action, champion):
        action.update(championId=champion, completed=True, isInProgress=False)
        cell = self._cs_cell(cs, action["actorCellId"])
        if action["type"] == "pick":
            self._set_champion(cs, cell, champion)
            if cs["strategy"] == "aram" and cell["kind"] == "me":
                cs["bench"].extend(c for c in cs["subset"] if c != champion)
        elif action["type"] == "ban" and champion > 0:
            cs["bans"][cell["team"]].append(champion)

    def _cs_touch(self, cs):
        """Something in the session changed: the counter moves, the timer is stamped again, the client announces."""
        cs["counter"] += 1
        t = cs["timer"]
        if t is not None:
            t["left"] = max(0, int(t["total"] - (self.clock.now() - t["since"]) * 1000))
            t["stamp"] = self.epoch_ms()
        if not cs["hidden"] and not cs.get("quiet"):
            for uri in self._champ_select_uris():
                self.announce(uri)

    def _cs_cancel_timers(self, cs):
        for t in cs["timers"]:
            t.cancel()
        cs["timers"] = []

    def _cs_phase(self, cs, phase, seconds):
        self._cs_cancel_timers(cs)
        cs["timer"] = {"phase": phase, "total": int(seconds * 1000), "left": int(seconds * 1000),
                       "since": self.clock.now(), "stamp": self.epoch_ms()}
        cs["timers"].append(self.clock.call_later(seconds, self._cs_timeout, cs, cs["counter"], phase, cs["group"]))
        self._cs_touch(cs)

    def _cs_next_group(self, cs):
        cs["group"] += 1
        if cs["group"] >= len(cs["actions"]):
            self._cs_finalize(cs)
            return
        group = cs["actions"][cs["group"]]
        for a in group:
            a["isInProgress"] = True
        kind = group[0]["type"]
        seconds = {"ban": self.timings["ban"], "ten_bans_reveal": self.timings["reveal"]}.get(kind, self.timings["pick"])
        if cs["strategy"] == "blind":
            seconds = self.timings["blind"]
        elif cs["strategy"] == "aram":
            seconds = self.timings["aram_pick"]
        self._cs_phase(cs, "BAN_PICK", seconds)
        if kind != "ten_bans_reveal" and self.others_auto:
            cs["timers"].append(self.clock.call_later(self.timings["others_act"], self._others_act, cs, cs["group"]))

    def _cs_group_check(self, cs):
        if 0 <= cs["group"] < len(cs["actions"]) and all(a["completed"] for a in cs["actions"][cs["group"]]):
            self._cs_next_group(cs)

    def _others_act(self, cs, group_index):
        with self.lock:
            if self.champ_select is not cs or cs["group"] != group_index:
                return
            self.champ_select_others_act()

    def _random_champion(self, cs, cell):
        taken = self._taken(cs) | {c["intent"] for c in cs["cells"]}
        if cs["strategy"] == "aram" and cs.get("pool"):
            return cs["pool"].pop(0)
        free = [c for c in seed.real_champion_ids() if c not in taken]
        return self.rng.choice(free)

    def champ_select_others_act(self):
        """Every other player completes the action that is waiting for them (a random free champion)."""
        with self.lock:
            cs = self.champ_select
            if cs is None or not 0 <= cs["group"] < len(cs["actions"]):
                return
            changed = False
            for a in cs["actions"][cs["group"]]:
                cell = self._cs_cell(cs, a["actorCellId"])
                if a["completed"] or cell["kind"] == "me" or a["type"] == "ten_bans_reveal":
                    continue
                self._complete(cs, a, a["championId"] or self._random_champion(cs, cell))
                changed = True
            if changed:
                self._cs_touch(cs)
                self._cs_group_check(cs)

    def champ_select_act(self, cell_id, champion_id, lock=True):
        """Another player (by cell) hovers or locks a champion or ban in the action that is waiting for them."""
        with self.lock:
            cs = self.champ_select
            for a in cs["actions"][cs["group"]] if 0 <= cs["group"] < len(cs["actions"]) else []:
                if a["actorCellId"] == cell_id and not a["completed"]:
                    if lock:
                        self._complete(cs, a, champion_id)
                    else:
                        a["championId"] = champion_id
                        self._cs_cell(cs, cell_id)["intent"] = champion_id if a["type"] == "pick" else 0
                    self._cs_touch(cs)
                    self._cs_group_check(cs)
                    return True
            return False

    def _cs_timeout(self, cs, counter, phase, group_index):
        with self.lock:
            if self.champ_select is not cs or cs["timer"]["phase"] != phase or cs["group"] != group_index:
                return
            if phase == "PLANNING":
                self._cs_next_group(cs)
            elif phase == "BAN_PICK":
                self._cs_group_timeout(cs)
            elif phase == "FINALIZATION":
                self._cs_phase(cs, "GAME_STARTING", self.timings["game_starting"])
            elif phase == "GAME_STARTING":
                self._champ_select_to_game(cs)

    def _cs_group_timeout(self, cs):
        """The turn's time is up: a hovered champion is locked; a player without one drops out of the game."""
        me = self._cs_me(cs)
        for a in cs["actions"][cs["group"]]:
            if a["completed"]:
                continue
            cell = self._cs_cell(cs, a["actorCellId"])
            if a["type"] != "pick":
                self._complete(cs, a, a["championId"] if a["type"] == "ban" else 0)
            elif cell["kind"] == "me":
                champion = a["championId"] or me["intent"]
                if cs["strategy"] == "aram" and not champion:
                    champion = cs["subset"][0]
                if not champion:
                    self._champ_select_dodged(cs)
                    return
                self._complete(cs, a, champion)
            else:
                self._complete(cs, a, a["championId"] or self._random_champion(cs, cell))
        self._cs_touch(cs)
        self._cs_next_group(cs)

    def _cs_finalize(self, cs):
        if cs["strategy"] in ("draft", "tournament"):
            me = self._cs_me(cs)
            cs["swaps"]["trades"] = [{"id": self.next_id(), "cellId": c["cellId"], "state": "AVAILABLE"}
                                     for c in cs["cells"] if c["team"] == me["team"] and c["kind"] == "human"]
            cs["swaps"]["pickOrderSwaps"] = []
        seconds = self.timings["aram_finalization"] if cs["strategy"] == "aram" else (
            self.timings["custom_finalization"] if cs["custom"] else self.timings["finalization"])
        if cs["strategy"] == "aram":
            cs["bench"].extend(cs["pool"][:4])
            cs["pool"] = cs["pool"][4:]
        self._cs_phase(cs, "FINALIZATION", seconds)

    def champ_select_finish(self):
        """Skips to the end of champion select: everyone who has not locked gets a champion and the game starts.
        The player keeps a hovered champion, else gets a random one."""
        with self.lock:
            cs = self.champ_select
            if cs is None:
                return
            for group in cs["actions"]:
                for a in group:
                    if not a["completed"]:
                        cell = self._cs_cell(cs, a["actorCellId"])
                        champion = 0 if a["type"] != "pick" else (
                            a["championId"] or cell["intent"] or self._random_champion(cs, cell))
                        self._complete(cs, a, champion)
            cs["group"] = len(cs["actions"])
            self._champ_select_to_game(cs)

    # -- leaving -------------------------------------------------------------------------------------------------------
    def _champ_select_drop(self):
        """The session is over without a game."""
        cs = self.champ_select
        if cs is None:
            return
        self._cs_cancel_timers(cs)
        self.champ_select = None
        if not cs["hidden"]:
            for uri in self._champ_select_uris():
                self.emit(uri, "Delete", None)

    def _champ_select_end(self, to_lobby):
        """Champion select ends for everyone. The search it kept goes with it."""
        cs = self.champ_select
        self._champ_select_drop()
        had_search = self.search is not None
        self.search = None
        if had_search:
            self.emit("/lol-matchmaking/v1/search", "Delete", None)
            self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
        self._chat_availability("chat")
        if self.phase == "ChampSelect":
            self.set_phase("Lobby" if to_lobby and self.lobby is not None else "None")
        if to_lobby and self.lobby is not None:
            self._lobby_changed()
        self._chat_status_changed()
        return cs

    def _champ_select_dodged(self, cs):
        """The player let the pick timer run out with nothing chosen."""
        if cs["hidden"]:
            # The cancelled custom game: with nothing hovered nothing can be locked, so it ends here.
            self._champ_select_drop()
            had = self.search is not None
            self.search = None
            if had:
                self.emit("/lol-matchmaking/v1/search", "Delete", None)
                self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
            return
        if cs["custom"]:
            self._champ_select_end(to_lobby=True)
            return
        # Matchmade: out of the game and the lobby stays, with a queue lockout (the usual dodge penalty).
        self._champ_select_end(to_lobby=True)
        self.set_penalty("queue_lockout", seconds=360, reason="QUEUE_DODGER")

    def champ_select_someone_dodges(self):
        """Another player leaves champion select: the player's party is back in the queue (matchmade) or the lobby."""
        with self.lock:
            cs = self.champ_select
            if cs is None:
                return
            queue_id, custom = cs["queueId"], cs["custom"]
            self._champ_select_end(to_lobby=True)
            if not custom and self.lobby is not None:
                self.search = {"queueId": queue_id, "state": "Searching", "since": self.clock.now(), "estimate": 75.0,
                               "readyCheck": None, "custom": False}
                self.set_phase("Matchmaking")
                self._search_changed()
                self._search_tick = self.clock.call_later(1.0, self._tick_search)

    def _champ_select_to_game(self, cs):
        me = self._cs_me(cs)
        if cs["hidden"]:
            # The quirk: the game the player "left" starts. The client shows champion select for a moment first.
            cs["hidden"] = False
            self.set_phase("ChampSelect")
        teams = {1: [], 2: []}
        for c in cs["cells"]:
            teams[c["team"]].append({"cell": c, "championId": c["championId"] or c["botChampion"],
                                     "person": c["person"], "bot": c["kind"] == "bot", "position": c["position"],
                                     "spells": (c["spell1"], c["spell2"]), "me": c["kind"] == "me"})
        self._cs_cancel_timers(cs)
        self.champ_select = None
        for uri in self._champ_select_uris():
            self.emit(uri, "Delete", None)
        had = self.search is not None
        self.search = None
        if had:
            self.emit("/lol-matchmaking/v1/search", "Delete", None)
            self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
        self._game_start(cs["queueId"], cs["custom"], game_id=cs["gameId"], teams=teams,
                         my_champion=me["championId"], my_spells=(me["spell1"], me["spell2"]),
                         custom_request=cs.get("customRequest"))
