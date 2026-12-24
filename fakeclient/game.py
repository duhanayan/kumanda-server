"""Game flow of the simulated client: the phase, the game itself, the in-game data service and the end of game."""

import copy

from fakeclient import schema, seed
from fakeclient.core import NO_CONTENT, RECORDED, route, rpc_error

GAME_PHASES = ("GameStart", "InProgress", "Reconnect")
AFTER_GAME_PHASES = ("WaitingForStats", "PreEndOfGame", "EndOfGame")
PHASES = schema.enum_values("LolGameflowGameflowPhase") if schema.has_type("LolGameflowGameflowPhase") else []


class GameMixin:
    def _init_game(self):
        self.phase = "None"
        self.on_live = None       # called with True or False when the in-game data service should be up or down
        self.live_requests = []   # paths asked of the in-game data service
        self.game = None          # the running or just finished game
        self.last_game = None
        self.game_counter = 2000
        self.eog_stats = None
        self.sequence_event = {"name": "", "priority": -1}
        self.cs_my_index = 2      # the player's place in the team of a matchmade game without roles
        self.cs_my_team = 1       # 1: blue side, 2: red side
        self.spell_prefs = {}     # game mode -> (spell1, spell2), remembered like the client does
        self.timings.update(game_launch=3.0, loading=15.0, waiting_for_stats=2.0, pre_end_of_game=2.0,
                            reconnect_until_end=240.0)

    # -- phase ---------------------------------------------------------------------------------------------------------
    def set_phase(self, phase):
        """Moves the game flow to `phase` and announces it (session first, like the client)."""
        if phase == self.phase:
            return
        self.phase = phase
        if phase == "None":
            self.emit("/lol-gameflow/v1/session", "Update", seed.blank_gameflow_session("None"))
        else:
            self.announce("/lol-gameflow/v1/session")
        self.emit("/lol-gameflow/v1/gameflow-phase", "Update", phase)
        self.announce("/lol-gameflow/v1/availability", only_if_changed=True)
        if self.on_live is not None:
            self.on_live(self.live_up())

    def _flow_queue(self):
        for source in (self.game if self.phase in GAME_PHASES + AFTER_GAME_PHASES else None, self.lobby,
                       self.champ_select, self.game):
            if source:
                return source["queueId"]
        return None

    @route("GET", "/lol-gameflow/v1/gameflow-phase", "The phase, as a JSON string.", RECORDED)
    def get_phase(self, req):
        return 200, self.phase

    @route("GET", "/lol-gameflow/v1/availability", "`Available` in phase None, else `InGameFlow`.", RECORDED)
    def get_availability(self, req):
        return 200, {"isAvailable": True, "state": "Available" if self.phase == "None" else "InGameFlow"}

    @route("GET", "/lol-gameflow/v1/session", "Queue, map and game data of what the player is in; 404 in phase "
           "None.", RECORDED)
    def get_gameflow_session(self, req):
        queue_id = self._flow_queue()
        if self.phase == "None" or queue_id is None:
            return rpc_error(404, "No gameflow session exists.")
        q = seed.queues()[queue_id]
        game = self.game if self.phase in GAME_PHASES + AFTER_GAME_PHASES else None
        session = seed.game_session_example()
        running = bool(game and self.phase in GAME_PHASES)
        session["gameClient"].update(running=running, serverPort=game["serverPort"] if running else 0)
        data = session["gameData"]
        data.update(gameId=game["id"] if game else 0, isCustomGame=bool(q.get("isCustom")),
                    queue=seed.gameflow_queue(queue_id), playerChampionSelections=[], teamOne=[], teamTwo=[])
        if game:
            data.update(playerChampionSelections=copy.deepcopy(game["selections"]),
                        teamOne=copy.deepcopy(game["teamOne"]), teamTwo=copy.deepcopy(game["teamTwo"]))
        session["map"] = seed.game_map(q["mapId"], q["gameMode"])
        session["phase"] = self.phase
        return 200, session

    @route("POST", "/lol-gameflow/v1/early-exit", "Leaving a running game early. Refused in a custom game: 500 with "
           "REMOVAL_NOT_ALLOWED in the message (the exact text is unverified).", RECORDED)
    def post_early_exit(self, req):
        game = self.game
        if game is None or self.phase not in GAME_PHASES:
            return rpc_error(500, "Error response for POST /lol-gameflow/v1/early-exit: NOT_IN_GAME")  # unverified
        if not seed.queues()[game["queueId"]].get("removalFromGameAllowed"):
            return rpc_error(500, "Error response for POST /lol-gameflow/v1/early-exit: REMOVAL_NOT_ALLOWED")
        self.game_end(win=False)
        return NO_CONTENT

    @route("POST", "/lol-gameflow/v1/reconnect", "Starts the game program again from phase Reconnect. 204.")
    def post_reconnect(self, req):
        if self.phase != "Reconnect" or self.game is None:
            return rpc_error(500, "Error response for POST /lol-gameflow/v1/reconnect: NOT_IN_GAME")  # unverified
        self._game_cancel_timers()
        self.game["stage"] = "loading"
        self.set_phase("InProgress")
        self.game["timers"].append(self.clock.call_later(self.timings["loading"], self.game_loaded))
        return NO_CONTENT

    # -- the game ------------------------------------------------------------------------------------------------------
    def _game_cancel_timers(self):
        for t in (self.game or {}).get("timers", []):
            t.cancel()
        if self.game:
            self.game["timers"] = []

    def _game_start(self, queue_id, custom, game_id=None, teams=None, my_champion=1, my_spells=(4, 14),
                    custom_request=None):
        """Champion select is over (or there was none): the game program starts."""
        me = self.me_person()
        if teams is None:
            # Quick play: no champion select, so the teams are made up here.
            size = seed.queues()[queue_id].get("numPlayersPerTeam") or 5
            pool = [c for c in seed.real_champion_ids() if c != my_champion]
            teams = {1: [], 2: []}
            for team in (1, 2):
                for i in range(size):
                    mine = team == 1 and i == 0
                    teams[team].append({"championId": my_champion if mine else pool.pop(self.rng.randrange(len(pool))),
                                        "person": me if mine else self.new_person(), "bot": False, "position": "",
                                        "spells": my_spells if mine else (4, 14), "me": mine})
        if game_id is None:
            self.game_counter += 1
            game_id = self.game_counter
        lists, selections = {1: [], 2: []}, []
        for team in (1, 2):
            for index, p in enumerate(teams[team]):
                if p["bot"]:
                    lists[team].append({"championId": p["championId"], "lastSelectedSkinIndex": 0, "profileIconId": 0,
                                        "teamOwner": False, "teamParticipantId": 0})
                    continue
                person, position = p["person"], (p["position"] or "").upper()
                lists[team].append({
                    "championId": p["championId"], "lastSelectedSkinIndex": 0,
                    "profileIconId": person.get("lobbyIcon", person["profileIconId"]), "puuid": person["puuid"],
                    "selectedPosition": position or "NONE",
                    "selectedRole": f"{position}.PRIMARY.{position}.UNSELECTED" if position else "NONE",
                    "summonerId": person["summonerId"], "summonerInternalName": "", "summonerName": "",
                    "teamOwner": False, "teamParticipantId": index + 1})
                selections.append({"championId": p["championId"], "puuid": person["puuid"], "selectedSkinIndex": 0,
                                   "spell1Id": p["spells"][0], "spell2Id": p["spells"][1]})
        self.game = {"id": game_id, "queueId": queue_id, "custom": custom, "stage": "launching", "running_since": None,
                     "teams": teams, "teamOne": lists[1], "teamTwo": lists[2], "selections": selections,
                     "myChampion": my_champion, "mySpells": tuple(my_spells), "serverPort": 7056, "timers": [],
                     "customRequest": custom_request, "paused_at": None}
        self._perks_drop_temporary()
        self._chat_availability("dnd")
        self.set_phase("GameStart")
        if self.lobby is not None:
            self._lobby_changed()
        self._chat_status_changed()
        self.game["timers"].append(self.clock.call_later(self.timings["game_launch"], self._game_loading))

    def _game_loading(self):
        with self.lock:
            game = self.game
            if game is None or game["stage"] != "launching":
                return
            game["stage"] = "loading"
            self.set_phase("InProgress")
            game["timers"].append(self.clock.call_later(self.timings["loading"], self.game_loaded))

    def game_loaded(self):
        """The loading screen is over and the match really starts (the in-game clock runs from here)."""
        with self.lock:
            game = self.game
            if game is None or game["stage"] not in ("launching", "loading"):
                return
            self._game_cancel_timers()
            if self.phase != "InProgress":
                self.set_phase("InProgress")
            game["stage"] = "running"
            if game["running_since"] is None:
                game["running_since"] = self.clock.now()
            elif game["paused_at"] is not None:
                game["paused_at"] = None

    def game_process_gone(self):
        """The game program closed while the match goes on: the client shows Reconnect. A custom game then ends by
        itself after a few minutes (about four on the real client)."""
        with self.lock:
            game = self.game
            if game is None or self.phase not in GAME_PHASES:
                return
            self._game_cancel_timers()
            game["stage"] = "gone"
            self.set_phase("Reconnect")
            if game["custom"]:
                game["timers"].append(self.clock.call_later(self.timings["reconnect_until_end"], self._game_abandoned))

    def _game_abandoned(self):
        with self.lock:
            if self.game is not None and self.phase == "Reconnect":
                self._game_close()

    def _game_close(self):
        """The game is over and nothing of it is shown any more."""
        self._game_cancel_timers()
        self.last_game = self.game
        self.game = None
        self.eog_stats = None
        self._chat_availability("chat")
        if self.lobby is not None:
            self.lobby = None
            self.emit("/lol-lobby/v2/lobby", "Delete", None)
        self.set_phase("None")
        self._chat_status_changed()

    def game_time(self):
        game = self.game
        if game is None or game["stage"] != "running" or game["running_since"] is None:
            return 0.0
        return max(0.0, self.clock.now() - game["running_since"])

    # -- end of game ---------------------------------------------------------------------------------------------------
    def game_end(self, win=True, stats=True):
        """The match ends: WaitingForStats, then PreEndOfGame, then EndOfGame with the stats block. With
        stats=False the stats never arrive (the client then stays in WaitingForStats until dismissed)."""
        with self.lock:
            game = self.game
            if game is None or self.phase not in GAME_PHASES:
                return
            self._game_cancel_timers()
            game["length"] = int(self.game_time())
            game["stage"] = "over"
            game["win"] = bool(win)
            self.set_phase("WaitingForStats")
            self._chat_availability("chat")
            self._chat_status_changed()
            if stats:
                game["timers"].append(self.clock.call_later(self.timings["waiting_for_stats"], self._game_pre_end))

    def _game_pre_end(self):
        with self.lock:
            game = self.game
            if game is None or self.phase != "WaitingForStats":
                return
            self.sequence_event = {"name": "honor-vote", "priority": 0}
            self.emit("/lol-pre-end-of-game/v1/currentSequenceEvent", "Update", dict(self.sequence_event))
            self.set_phase("PreEndOfGame")
            game["timers"].append(self.clock.call_later(self.timings["pre_end_of_game"], self._game_end_of_game))

    def _game_end_of_game(self):
        with self.lock:
            game = self.game
            if game is None or self.phase != "PreEndOfGame":
                return
            self.sequence_event = {"name": "", "priority": -1}
            self.emit("/lol-pre-end-of-game/v1/currentSequenceEvent", "Update", dict(self.sequence_event))
            self.eog_stats = self._eog_stats(game)
            self.emit("/lol-end-of-game/v1/eog-stats-block", "Create", copy.deepcopy(self.eog_stats))
            self.set_phase("EndOfGame")

    def _eog_stats(self, game):
        q = seed.queues()[game["queueId"]]
        me = self.me_person()
        teams, local = [], None
        for team, team_id in ((1, 100), (2, 200)):
            mine = any(p["me"] for p in game["teams"][team])
            players = []
            for p in game["teams"][team]:
                person = p["person"] or {}
                champion = seed.champions().get(p["championId"]) or {}
                player = schema.blank(
                    "LolEndOfGameEndOfGamePlayer", puuid=person.get("puuid", ""), botPlayer=p["bot"],
                    riotIdGameName=person.get("gameName", champion.get("name", "")),
                    riotIdTagLine=person.get("tagLine", ""), championId=p["championId"], gameId=game["id"],
                    level=min(18, 1 + game["length"] // 90), profileIconId=person.get("profileIconId", 0),
                    spell1Id=p["spells"][0], spell2Id=p["spells"][1], teamId=team_id,
                    summonerId=person.get("summonerId", 0), selectedPosition=(p["position"] or "").upper(),
                    championName=champion.get("name", ""), isLocalPlayer=p["me"],
                    championSquarePortraitPath=champion.get("squarePortraitPath", ""),
                    stats={"CHAMPIONS_KILLED": 3, "NUM_DEATHS": 2, "ASSISTS": 5, "MINIONS_KILLED": 120,
                           "GOLD_EARNED": 9000, "WIN": int(mine == game["win"]), "LOSE": int(mine != game["win"])})
                players.append(player)
                if p["me"]:
                    local = player
            teams.append(schema.blank(
                "LolEndOfGameEndOfGameTeam", players=players, teamId=team_id, isPlayerTeam=mine,
                isBottomTeam=team == 1, isWinningTeam=mine == game["win"], stats={"CHAMPIONS_KILLED": 3 * len(players)}))
        return schema.blank(
            "LolEndOfGameEndOfGameStats", gameId=game["id"], gameLength=game["length"], gameMode=q["gameMode"],
            endOfGameTimestamp=self.epoch_ms(), gameType="CUSTOM_GAME" if game["custom"] else "MATCHED_GAME",
            queueType=q.get("type") or "", ranked=bool(q.get("isRanked")), reportGameId=game["id"], teams=teams,
            localPlayer=local or schema.blank("LolEndOfGameEndOfGamePlayer", summonerId=me["summonerId"]),
            myTeamStatus="", currentLevel=self.me["summonerLevel"], previousLevel=self.me["summonerLevel"],
            multiUserChatId=self.new_uuid(),
            mucJwtDto=schema.blank("LolEndOfGameMucJwtDto", domain="lol-post-game", targetRegion="eu1"))

    @route("GET", "/lol-end-of-game/v1/eog-stats-block", "Stats of the game just played; 404 when there are none.",
           RECORDED)
    def get_eog_stats(self, req):
        if self.eog_stats is None:
            return rpc_error(404, "No end of game stats available.")
        return 200, copy.deepcopy(self.eog_stats)

    @route("GET", "/lol-pre-end-of-game/v1/currentSequenceEvent", "What the client shows before the end of game "
           "screen (empty name outside that phase).", RECORDED)
    def get_sequence_event(self, req):
        return 200, dict(self.sequence_event)

    def _end_of_game_close(self):
        """Leaves the screens after a game (play again or dismiss)."""
        self._game_cancel_timers()
        self.last_game = self.game or self.last_game
        self.game = None
        if self.eog_stats is not None:
            self.eog_stats = None
            self.emit("/lol-end-of-game/v1/eog-stats-block", "Delete", None)
        self.sequence_event = {"name": "", "priority": -1}
        if self.lobby is not None:
            self.lobby = None
            self.emit("/lol-lobby/v2/lobby", "Delete", None)
        self.set_phase("None")
        self._chat_status_changed()

    @route("POST", "/lol-end-of-game/v1/state/dismiss-stats", "Closes the end of game screen: phase None. 204.")
    def post_dismiss_stats(self, req):
        if self.phase not in AFTER_GAME_PHASES:
            return rpc_error(500, "No end of game stats available.")  # unverified
        self._end_of_game_close()
        return NO_CONTENT

    # -- the in-game data service (port 2999 on a real computer) -------------------------------------------------------
    def live_up(self):
        game = self.game
        return bool(game and game["stage"] in ("launching", "loading", "running"))

    def _live_player(self, example, p, team):
        out = copy.deepcopy(example)
        champion = (seed.champions().get(p["championId"]) or {}).get("name", "")
        person = p["person"] or {}
        name, tag = (champion + " Bot", "") if p["bot"] else (person["gameName"], person["tagLine"])
        spells = seed.spells()
        out.update(championName=champion, isBot=p["bot"], position=(p["position"] or "").upper(),
                   rawChampionName=f"game_character_displayname_{champion}", skinName=champion,
                   rawSkinName=f"game_character_displayname_{champion}", riotId=f"{name}#{tag}" if tag else name,
                   riotIdGameName=name, riotIdTagLine=tag, summonerName=f"{name}#{tag}" if tag else name,
                   team="ORDER" if team == 1 else "CHAOS")
        if not p["bot"]:
            for key, spell in zip(("summonerSpellOne", "summonerSpellTwo"), p["spells"]):
                out["summonerSpells"][key]["displayName"] = (spells.get(spell) or {}).get("name", "")
        return out

    def live_answer(self, name, query=None):
        """(status, data) of `/liveclientdata/<name>`, or None when the service is down."""
        game = self.game
        if not self.live_up():
            return None
        running = game["stage"] == "running"
        now = self.game_time()
        q = seed.queues()[game["queueId"]]
        events = [e for e in seed.live("eventdata.json")["Events"] if running and e["EventTime"] <= now]
        stats = {**seed.live("gamestats.json"), "gameMode": q["gameMode"], "gameTime": now, "mapNumber": q["mapId"],
                 "mapName": f"Map{q['mapId']}"}
        examples = seed.live("playerlist.json")
        human = next(p for p in examples if not p["isBot"])
        bot = next((p for p in examples if p["isBot"]), human)
        players = [self._live_player(bot if p["bot"] else human, p, team)
                   for team in (1, 2) for p in game["teams"][team]]
        me = next((p for p in players if p["riotIdGameName"] == self.me["gameName"]), players[0])
        active = seed.live("activeplayer.json")
        active.update(riotId=me["riotId"], riotIdGameName=me["riotIdGameName"], riotIdTagLine=me["riotIdTagLine"],
                      summonerName=me["summonerName"])
        if name == "gamestats":
            return 200, stats
        if name == "eventdata":
            return 200, {"Events": events}
        if name == "playerlist":
            return 200, players
        if name == "activeplayer":
            return 200, active
        if name == "activeplayername":
            return 200, me["riotId"]
        if name == "allgamedata":
            return 200, {"activePlayer": active, "allPlayers": players, "events": {"Events": events}, "gameData": stats}
        if name in ("activeplayerabilities", "activeplayerrunes"):
            return 200, seed.live(name + ".json")
        if name in ("playerscores", "playersummonerspells", "playermainrunes", "playeritems"):
            wanted = (query or {}).get("riotId") or (query or {}).get("summonerName")
            player = next((p for p in players if wanted in (p["riotId"], p["riotIdGameName"])), None)
            if player is None:
                return 400, {"errorCode": "BAD_REQUEST", "httpStatus": 400, "message": "Unable to find player"}
            key = {"playerscores": "scores", "playersummonerspells": "summonerSpells", "playermainrunes": "runes",
                   "playeritems": "items"}[name]
            return 200, player[key]
        return 404, {"errorCode": "RESOURCE_NOT_FOUND", "httpStatus": 404, "message": "Invalid URI format"}
