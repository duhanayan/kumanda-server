"""Lobby, custom games, queue (matchmaking search) and ready check of the simulated client."""

import copy

from fakeclient import schema, seed
from fakeclient.core import NO_CONTENT, RECORDED, UNVERIFIED, bad_request, route, rpc_error

LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
POSITIONS = set(LANES) | {"FILL", "UNSELECTED"}
BOT_DIFFICULTIES = ("NONE", "RSINTRO", "RSBEGINNER", "RSINTERMEDIATE", "EASY", "MEDIUM", "HARD", "UBER", "TUTORIAL",
                    "INTRO")
TOURNAMENT_DRAFT_QUEUE = 3130
PRACTICE_TOOL_QUEUE = 3140
LOBBY_NOT_FOUND = "LOBBY_NOT_FOUND"


def lobby_not_found():
    return rpc_error(404, LOBBY_NOT_FOUND)


class LobbyMixin:
    def _init_lobby(self):
        self.lobby = None
        # Saved by the client between lobbies (the recordings start with these values).
        self.position_prefs = ["UTILITY", "MIDDLE"]
        slots = seed.fresh("/lol-lobby/v1/lobby/members/localMember/player-slots", "08-lobby-swiftplay")
        self.quickplay_slots = slots
        self.available_bots = []          # what the client last loaded for a custom lobby; it is not cleared
        self.received_invitations = []
        self.last_queued = {"lobbyId": self.new_uuid(), "queueId": 3100, "isCustom": True}
        # Queue
        self.search = None                # the matchmaking search, also the one a custom champion select leaves
        self.search_errors = []
        self.tb_queue_id = 0              # what /lol-lobby-team-builder/v1/matchmaking keeps showing afterwards
        self.tb_ready_state = "Invalid"
        self._search_tick = None
        self._match_timer = None
        self._ready_timers = []
        self.match_found_after = None     # world seconds after a search starts; None: only when a test says so
        self.others_ready = "accept"      # what the other nine do in a ready check: accept, decline, wait
        self.penalties = {}
        self.timings.update(ready_check=12.0, others_accept=1.0, champ_select_after_ready=1.0)

    # -- model ---------------------------------------------------------------------------------------------------------
    def _queue(self, queue_id=None):
        return seed.queues().get(self.lobby["queueId"] if queue_id is None else queue_id)

    def _human(self, person, leader=False):
        return {"bot": False, "summonerId": person["summonerId"], "puuid": person["puuid"],
                "icon": person.get("lobbyIcon", person.get("profileIconId", 0)), "level": person.get("lobbyLevel", 30),
                "leader": leader, "ready": True, "canInvite": leader, "first": "", "second": "", "slots": []}

    def _me_member(self):
        return next(m for m in self.lobby["members"] if m.get("summonerId") == self.me["summonerId"])

    def _lobby_humans(self):
        return [m for m in self.lobby["members"] if not m["bot"]]

    def _team_of(self, member):
        for team in (100, 200):
            if member in self.lobby["teams"][team]:
                return team
        return None

    def _shows_positions(self):
        return bool(self._queue().get("showPositionSelector"))

    def _is_quickplay(self):
        return bool(self._queue().get("showQuickPlaySlotSelection"))

    def _member_dto(self, m, in_team=False):
        dto = copy.deepcopy(self._member_example)
        lobby = self.lobby
        if m["bot"]:
            dto.update(self._bot_example)
            dto.update(botChampionId=m["championId"], botDifficulty=m["difficulty"], botId=m["uuid"],
                       botUuid=m["uuid"], botPosition=m["position"])
            return dto
        busy = self.phase in ("Matchmaking", "ReadyCheck", "ChampSelect")
        leader = m["leader"]
        first, second = m["first"], m["second"]
        if lobby["custom"]:
            # The team lists always carry the lane the client gave the player; the member itself only where the
            # mode shows the role selector.
            if not (in_team or self._shows_positions()):
                first = second = ""
        elif self._shows_positions():
            if lobby.get("loading"):
                first = "UNSELECTED"
        else:
            first = second = ""
        dto.update(
            allowedChangeActivity=leader, allowedInviteOthers=bool(leader or m["canInvite"]), allowedKickOthers=leader,
            # Recorded: in champion select the member itself may not start anything, its team list entry still says yes.
            allowedStartActivity=leader and (in_team or not busy), allowedToggleInvite=leader,
            autoFillEligible=bool(self._shows_positions() or self._is_quickplay()) and not lobby["custom"],
            firstPositionPreference=first, secondPositionPreference=second, isLeader=leader,
            playerSlots=copy.deepcopy(m["slots"]), puuid=m["puuid"], ready=m["ready"] and not busy,
            summonerIconId=m["icon"], summonerId=m["summonerId"], summonerLevel=m["level"])
        return dto

    def _restrictions(self):
        lobby, out = self.lobby, []
        me = self._me_member()

        def restriction(code, args=None):
            return {"expiredTimestamp": 0, "puuids": [me["puuid"]], "puuidsString": me["puuid"],
                    "restrictionArgs": args or {}, "restrictionCode": code, "summonerIds": [me["summonerId"]],
                    "summonerIdsString": str(me["summonerId"])}
        if lobby.get("loading") and (self._shows_positions() or self._is_quickplay()):
            out.append(restriction("QPInvalidNumberOfPlayerSlotsRestriction"))
        elif lobby.get("slots_loading"):
            out.append(restriction("QPInvalidPositionSelectionRestriction"))
        if lobby["queueId"] == TOURNAMENT_DRAFT_QUEUE and not all(lobby["teams"][t] for t in (100, 200)):
            out.append(restriction("TeamSizeRestriction", {"teamSizeRestriction": "1"}))
        return out

    def lobby_dto(self):
        lobby, q = self.lobby, self._queue()
        custom = lobby["custom"]
        me = self._me_member()
        humans = self._lobby_humans()
        dto = copy.deepcopy(self._lobby_example)
        gc = dto["gameConfig"]
        # Recorded: a custom lobby's sizes follow its team size, not the queue's own numbers.
        size = custom["teamSize"] * 2 if custom else (q.get("maximumParticipantListSize") or 5)
        gc.update(
            allowablePremadeSizes=list(range(1, size + 1)) if custom else list(q.get("allowablePremadeSizes") or []),
            customLobbyName=lobby["name"], customMutatorName=q.get("pickMode") or "",
            customSpectatorPolicy=custom["spectatorPolicy"] if custom else "NotAllowed",
            customTeam100=[self._member_dto(m, True) for m in lobby["teams"][100]],
            customTeam200=[self._member_dto(m, True) for m in lobby["teams"][200]],
            gameMode=q["gameMode"], isCustom=bool(custom), mapId=q["mapId"],
            isLobbyFull=len(humans) >= size, maxLobbySize=size,
            maxLobbySpectatorCount=q.get("maxLobbySpectatorCount") or 0,
            maxTeamSize=custom["teamSize"] if custom else (q.get("numPlayersPerTeam") or 5),
            numPlayersPerTeam=q.get("numPlayersPerTeam") or 5, numberOfTeamsInLobby=q.get("numberOfTeamsInLobby") or 1,
            queueId=lobby["queueId"], showPositionSelector=bool(q.get("showPositionSelector")),
            showQuickPlaySlotSelection=bool(q.get("showQuickPlaySlotSelection")))
        dto.update(
            canStartActivity=self.phase not in ("Matchmaking", "ReadyCheck", "ChampSelect"),
            invitations=[copy.deepcopy(i) for i in lobby["invitations"]],
            localMember=self._member_dto(me), members=[self._member_dto(m) for m in humans],
            mucJwtDto={"channelClaim": lobby["partyId"], "domain": "lol-pre-game", "jwt": "", "targetRegion": "eu1"},
            multiUserChatId=lobby["partyId"], partyId=lobby["partyId"],
            partyType="closed" if lobby.get("loading") else lobby["partyType"],
            restrictions=self._restrictions(), scarcePositions=list(lobby["scarcePositions"]))
        return dto

    def _invitation(self, person, state="Pending", invitation_id=None):
        return schema.blank("LolLobbyLobbyInvitationDto", invitationId=invitation_id or "",
                            toSummonerId=person["summonerId"], toPuuid=person["puuid"], state=state, timestamp="0",
                            toSummonerName="", invitationType="invalid" if invitation_id is None else "lobby")

    # -- events --------------------------------------------------------------------------------------------------------
    def _player_status(self, allowed_again=False):
        data = seed.event_example("/lol-gameflow/v1/gameflow-metadata/player-status")
        lobby = self.lobby
        current = data["currentLobbyStatus"]
        current.update(lobbyId=lobby["partyId"] if lobby else self._last_party, queueId=lobby["queueId"] if lobby else -1,
                       isCustom=bool(lobby and lobby["custom"]), memberSummonerIds=[self.me["summonerId"]],
                       isPracticeTool=bool(lobby and lobby["queueId"] == PRACTICE_TOOL_QUEUE))
        data["lastQueuedLobbyStatus"].update(lobbyId=self.last_queued["lobbyId"], queueId=self.last_queued["queueId"],
                                             isCustom=self.last_queued["isCustom"], allowedPlayAgain=allowed_again,
                                             memberSummonerIds=[self.me["summonerId"]])
        return data

    def _emit_player_status(self, allowed_again=False):
        self.emit("/lol-gameflow/v1/gameflow-metadata/player-status", "Update", self._player_status(allowed_again))

    def _lobby_changed(self, times=1):
        """What the client announces when something in the lobby changed (it repeats most of it)."""
        for _ in range(times):
            self.emit("/lol-lobby/v1/lobby/availability", "Update", "Available")
            self.announce("/lol-lobby/v2/lobby")
            self.announce("/lol-lobby/v2/lobby/members", only_if_changed=True)
            self.announce("/lol-gameflow/v1/session")

    def _gamemode_event(self):
        lobby, q = self.lobby, self._queue()
        data = seed.event_example("/lol-lobby/v1/parties/gamemode")
        custom = lobby["custom"]
        data.update(queueId=lobby["queueId"], gameTypeConfigId=(q.get("gameTypeConfig") or {}).get("id", 0),
                    gameType="CUSTOM_GAME" if custom else "MATCHMADE",
                    maxPartySize=q.get("maximumParticipantListSize") or 5, maxTeamSize=custom["teamSize"] if custom else 0,
                    gameCustomization={"popularChampions": "[]", **(
                        {"scarcePositions": '["%s"]' % '","'.join(lobby["scarcePositions"])}
                        if lobby["scarcePositions"] else {})})
        return data

    # -- creating and leaving ------------------------------------------------------------------------------------------
    @route("GET", "/lol-lobby/v2/lobby", "The lobby; 404 LOBBY_NOT_FOUND outside one.", RECORDED)
    def get_lobby(self, req):
        return (200, self.lobby_dto()) if self.lobby else lobby_not_found()

    @route("GET", "/lol-lobby/v2/lobby/members", "Human members of the lobby.", RECORDED)
    def get_lobby_members(self, req):
        return (200, self.lobby_dto()["members"]) if self.lobby else lobby_not_found()

    @route("GET", "/lol-lobby/v2/lobby/invitations", "Invitations sent from this lobby (the own entry included).",
           RECORDED)
    def get_lobby_invitations(self, req):
        return (200, self.lobby_dto()["invitations"]) if self.lobby else lobby_not_found()

    @route("POST", "/lol-lobby/v2/lobby", "Opens a lobby for a queue, or a custom game lobby (`customGameLobby`). "
           "400 INVALID_REQUEST_FOR_PRODUCT for a queue this client cannot open.", RECORDED)
    def post_lobby(self, req):
        body = req.body if isinstance(req.body, dict) else {}
        queue_id = body.get("queueId")
        q = seed.queues().get(queue_id) if isinstance(queue_id, int) and not isinstance(queue_id, bool) else None
        self.emit("/lol-gameflow/v1/active-patcher-lock", "Update", True)
        # Recorded: a Teamfight Tactics queue on a client without that product. An unknown or closed queue is
        # answered the same way here (unverified).
        if q is None or q.get("queueAvailability") != "Available" or q.get("gameMode") == "TFT" \
                or bool(q.get("isCustom")) != bool(body.get("isCustom") or body.get("customGameLobby")):
            if self.phase == "None":
                self.emit("/lol-gameflow/v1/session", "Update", seed.blank_gameflow_session("None"))
                self.emit("/lol-gameflow/v1/gameflow-phase", "Update", "None")
                self.emit("/lol-gameflow/v1/active-patcher-lock", "Update", False)
                self.emit("/lol-gameflow/v1/availability", "Update", {"isAvailable": True, "state": "InGameFlow"})
                self.emit("/lol-gameflow/v1/availability", "Update", {"isAvailable": True, "state": "Available"})
            return rpc_error(400, "INVALID_REQUEST_FOR_PRODUCT")
        if self.phase not in ("None", "Lobby"):
            return rpc_error(400, "INVALID_LOBBY_STATE")  # unverified
        answer = self._open_lobby(queue_id, body.get("customGameLobby") if q.get("isCustom") else None)
        return 200, answer

    def _open_lobby(self, queue_id, custom_request=None, leader=None, others=()):
        """Makes the lobby and announces it like the client does. Returns the lobby as the POST answers it."""
        q = seed.queues()[queue_id]
        replaced = self.lobby is not None
        me = self._human(self.me_person(), leader=leader is None)
        custom = None
        name = f"{self.me['gameName']}'s Game"
        if custom_request is not None:
            config = custom_request.get("configuration") or {}
            custom = {"spectatorPolicy": config.get("spectatorPolicy") or "NotAllowed",
                      "teamSize": int(config.get("teamSize") or q.get("numPlayersPerTeam") or 5),
                      "password": custom_request.get("lobbyPassword") or ""}
            # Recorded: a practice tool lobby shows no name.
            name = "" if queue_id == PRACTICE_TOOL_QUEUE else str(custom_request.get("lobbyName") or "")
            me["first"], me["second"] = "TOP", "UNSELECTED"
            self.available_bots = copy.deepcopy(seed.bots()) if q["mapId"] == 11 else []
        elif q.get("showPositionSelector"):
            me["first"], me["second"] = self.position_prefs
        party = self.lobby["partyId"] if replaced else self.new_uuid()
        self._last_party = party
        scarce = ["UTILITY", "TOP"] if (q.get("showPositionSelector") or q.get("showQuickPlaySlotSelection")) \
            and not custom else []
        self.lobby = {
            "partyId": party, "queueId": queue_id, "custom": custom, "name": name, "partyType": "open",
            "members": [me], "teams": {100: [me] if custom else [], 200: []},
            "invitations": [self._invitation(self.me_person(), "Accepted")], "scarcePositions": scarce,
            "loading": False, "slots_loading": False, "customRequest": copy.deepcopy(custom_request)}
        for person in others:
            other = self._human(person, leader=person["summonerId"] == leader)
            self.lobby["members"].append(other)
        quickplay = bool(q.get("showQuickPlaySlotSelection"))
        if quickplay:
            me["slots"] = [{"championId": 0, "perks": "", "positionPreference": p, "skinId": 0, "spell1": 0, "spell2": 0}
                           for p in ("FILL", "UNSELECTED")]
            self.lobby["slots_loading"] = True

        if self.phase == "None":
            self.emit("/lol-gameflow/v1/availability", "Update", {"isAvailable": True, "state": "InGameFlow"})
        self.emit("/lol-lobby/v1/parties/gamemode", "Update", self._gamemode_event())
        self.emit("/lol-lobby/v2/lobby/countdown", "Update", {"countdown": 0, "enabled": False})
        if self.phase != "Lobby":
            self.phase = "Lobby"
            self.emit("/lol-gameflow/v1/session", "Update", seed.blank_gameflow_session("Lobby"))
            self.emit("/lol-gameflow/v1/gameflow-phase", "Update", "Lobby")
        self._emit_player_status()
        self.emit("/lol-lobby/v1/lobby/availability", "Update", "Available")
        self.announce("/lol-lobby/v2/lobby", "Update" if replaced else "Create")
        self.announce("/lol-lobby/v2/lobby/members", "Update" if replaced else "Create")
        if quickplay:
            self._perks_enter_quickplay()
        self.announce("/lol-gameflow/v1/session")
        self.emit("/lol-lobby/v2/party-active", "Update", True)
        # The client shows the party closed for a moment while it loads the player's saved choices.
        self.lobby["loading"] = True
        self._lobby_changed()
        self._emit_player_status(allowed_again=True)
        self.lobby["loading"] = False
        self._lobby_changed(2)
        self._chat_status_changed()
        answer = self.lobby_dto()
        if quickplay:
            # Recorded: the answer to the request still has the empty slots; the saved ones arrive right after.
            self.lobby["slots_loading"] = False
            me["slots"] = copy.deepcopy(self.quickplay_slots)
            self._lobby_changed()
            self._perks_quickplay_pages()
            self._lobby_changed()
        return answer

    @route("DELETE", "/lol-lobby/v2/lobby", "Leaves the lobby (and a running search). 204, also without a lobby "
           "(that case is unverified).", RECORDED)
    def delete_lobby(self, req):
        if self.lobby is None:
            return NO_CONTENT
        if self.phase in ("Matchmaking", "ReadyCheck"):
            self._end_search()
        if self.phase == "ChampSelect" and self.champ_select is not None:
            self._champ_select_end(to_lobby=False)
        self._leave_lobby()
        return NO_CONTENT

    def _leave_lobby(self, to_phase="None"):
        lobby = self.lobby
        if lobby is None:
            return
        comms = seed.event_example("/lol-lobby/v2/comms/members")
        person = self.me_person()
        comms.update(partyId=lobby["partyId"], players={person["puuid"]: {
            "displayName": "", "gameName": person["gameName"], "partyId": lobby["partyId"], "puuid": person["puuid"],
            "role": "LEADER" if self._me_member()["leader"] else "MEMBER", "summonerId": person["summonerId"],
            "tagLine": person["tagLine"]}})
        self.emit("/lol-lobby/v2/comms/members", "Update", comms)
        self.emit("/lol-lobby/v1/party-rewards", "Update", seed.event_example("/lol-lobby/v1/party-rewards"))
        self.emit("/lol-lobby/v2/lobby/countdown", "Update", {"countdown": 0, "enabled": False})
        self.lobby = None
        if to_phase is not None and self.phase in ("Lobby", "Matchmaking", "ReadyCheck", "ChampSelect"):
            self.phase = to_phase
            self.emit("/lol-gameflow/v1/session", "Update", seed.blank_gameflow_session(to_phase))
            self.emit("/lol-gameflow/v1/gameflow-phase", "Update", to_phase)
            self.emit("/lol-gameflow/v1/active-patcher-lock", "Update", False)
        self._emit_player_status(allowed_again=True)
        self.emit("/lol-lobby/v2/lobby", "Delete", None)
        self.emit("/lol-lobby/v2/party-active", "Update", False)
        if self.phase == "None":
            self.emit("/lol-gameflow/v1/availability", "Update", {"isAvailable": True, "state": "Available"})
            self._emit_player_status()
        self._chat_status_changed()

    # -- roles and quick play slots ------------------------------------------------------------------------------------
    @route("PUT", "/lol-lobby/v2/lobby/members/localMember/position-preferences",
           "Sets the two role preferences. 201 without a body. (GET answers 405, recorded.)", RECORDED)
    def put_position_preferences(self, req):
        if self.lobby is None:
            return lobby_not_found()  # unverified
        body = req.body if isinstance(req.body, dict) else {}
        first, second = body.get("firstPreference"), body.get("secondPreference")
        if first not in POSITIONS or second not in POSITIONS:
            return rpc_error(400, "INVALID_POSITION_PREFERENCES")  # unverified
        me = self._me_member()
        me["first"], me["second"] = first, second
        if not self.lobby["custom"]:
            self.position_prefs = [first, second]
        self._lobby_changed(2)
        return 201, None

    @route("GET", "/lol-lobby/v1/lobby/members/localMember/player-slots",
           "The two quick play slots; in other lobbies two empty slots that carry the role preferences; [] outside "
           "a lobby.", RECORDED)
    def get_player_slots(self, req):
        if self.lobby is None:
            return 200, []
        me = self._me_member()
        if self._is_quickplay():
            return 200, copy.deepcopy(me["slots"])
        first, second = (me["first"], me["second"]) if self.lobby["custom"] else self.position_prefs
        return 200, [{"championId": 0, "perks": "", "positionPreference": p, "skinId": 0, "spell1": 0, "spell2": 0}
                     for p in (first, second)]

    @route("PUT", "/lol-lobby/v1/lobby/members/localMember/player-slots", "Replaces the quick play slots. 204.")
    def put_player_slots(self, req):
        if self.lobby is None:
            return lobby_not_found()
        if not isinstance(req.body, list) or len(req.body) != 2 or not all(isinstance(s, dict) for s in req.body):
            return bad_request("Expected value for argument 'playerSlots'.")  # unverified
        blank = schema.blank("LolLobbyQuickPlayPresetSlotDto")
        slots = [{k: s.get(k, v) for k, v in blank.items()} for s in req.body]
        self._me_member()["slots"] = slots
        if self._is_quickplay():
            self.quickplay_slots = copy.deepcopy(slots)
        self._lobby_changed()
        return NO_CONTENT

    # -- custom games --------------------------------------------------------------------------------------------------
    @route("GET", "/lol-lobby/v2/lobby/custom/available-bots", "Bot champions of the custom lobby last opened: the "
           "list for Summoner's Rift, [] for a map without bots; not cleared when the lobby is left.", RECORDED)
    def get_available_bots(self, req):
        return 200, copy.deepcopy(self.available_bots)

    def _custom_lobby(self):
        return self.lobby is not None and self.lobby["custom"] is not None

    def _find_bot(self, uuid):
        for team in (100, 200):
            for m in self.lobby["teams"][team]:
                if m["bot"] and m["uuid"] == uuid:
                    return m, team
        return None, None

    @route("POST", "/lol-lobby/v1/lobby/custom/bots", "Adds a bot. 204; 400 NO_BOTS_CONFIGURED_FOR_MAP on a map "
           "without bots.", RECORDED)
    def post_bot(self, req):
        if not self._custom_lobby():
            return lobby_not_found()  # unverified
        if self._queue()["mapId"] != 11:
            return rpc_error(400, "NO_BOTS_CONFIGURED_FOR_MAP")
        params = req.body if isinstance(req.body, dict) else {}
        team = {"100": 100, "200": 200}.get(str(params.get("teamId")))
        position = str(params.get("position") or "").upper()
        if team is None or position not in LANES or params.get("botDifficulty") not in BOT_DIFFICULTIES:
            return rpc_error(400, "BAD_JSON_FORMAT")  # the message is from the desktop's notes; the body is unverified
        if len(self.lobby["teams"][team]) >= self.lobby["custom"]["teamSize"]:
            return rpc_error(400, "TEAM_FULL")  # unverified
        bot = {"bot": True, "uuid": self.new_uuid(), "championId": int(params.get("championId") or 0),
               "difficulty": params["botDifficulty"], "position": position}
        self.lobby["teams"][team].append(bot)
        self._lobby_changed()
        return NO_CONTENT

    @route("POST", "/lol-lobby/v1/lobby/custom/bots/{summonerInternalName?}/{botUuid}",
           "Changes a bot. 204; 400 BAD_REQUEST when the name part of the path is empty.", RECORDED)
    def post_bot_update(self, req):
        if not req.params["summonerInternalName"]:
            return bad_request("Expected value for argument 'summonerInternalName'.")
        if not self._custom_lobby():
            return lobby_not_found()  # unverified
        bot, team = self._find_bot(req.params["botUuid"])
        params = req.body if isinstance(req.body, dict) else {}
        if bot is None:
            return rpc_error(400, "BOT_NOT_FOUND")  # unverified
        position = str(params.get("position") or "").upper()
        if position not in LANES or params.get("botDifficulty") not in BOT_DIFFICULTIES:
            return rpc_error(400, "BAD_JSON_FORMAT")  # unverified
        new_team = {"100": 100, "200": 200}.get(str(params.get("teamId")), team)
        bot.update(championId=int(params.get("championId") or 0), difficulty=params["botDifficulty"],
                   position=position)
        if new_team != team:
            self.lobby["teams"][team].remove(bot)
            self.lobby["teams"][new_team].append(bot)
        self._lobby_changed()
        return NO_CONTENT

    @route("DELETE", "/lol-lobby/v1/lobby/custom/bots/{summonerInternalName?}/{botUuid}/{teamId}",
           "Removes a bot. 204; 400 BAD_REQUEST when the name part is empty (as on the update path).", UNVERIFIED)
    def delete_bot(self, req):
        if not req.params["summonerInternalName"]:
            return bad_request("Expected value for argument 'summonerInternalName'.")
        if not self._custom_lobby():
            return lobby_not_found()
        bot, team = self._find_bot(req.params["botUuid"])
        if bot is None:
            return rpc_error(400, "BOT_NOT_FOUND")
        self.lobby["teams"][team].remove(bot)
        self._lobby_changed()
        return NO_CONTENT

    @route("POST", "/lol-lobby/v2/lobby/team/{team}", "Moves the player to TEAM1 or TEAM2 of a custom lobby. 204.")
    def post_team(self, req):
        if not self._custom_lobby():
            return lobby_not_found()
        target = {"TEAM1": 100, "TEAM2": 200}.get(req.params["team"].upper())
        if target is None:
            return rpc_error(400, "INVALID_TEAM")  # unverified
        me = self._me_member()
        if len(self.lobby["teams"][target]) >= self.lobby["custom"]["teamSize"] and me not in self.lobby["teams"][target]:
            return rpc_error(400, "TEAM_FULL")  # unverified
        for team in (100, 200):
            if me in self.lobby["teams"][team]:
                self.lobby["teams"][team].remove(me)
        self.lobby["teams"][target].append(me)
        self._lobby_changed()
        return NO_CONTENT

    @route("POST", "/lol-lobby/v1/lobby/custom/start-champ-select", "Starts a custom game's champion select. Always "
           "200 with `{success, failedPlayers}`; `success: false` while an earlier search still exists.", RECORDED)
    def post_start_champ_select(self, req):
        if not self._custom_lobby():
            return lobby_not_found()  # unverified
        if self.search is not None or not self._me_member()["leader"]:
            return 200, {"failedPlayers": [], "success": False}
        teams = self.lobby["teams"]
        if self.lobby["queueId"] == TOURNAMENT_DRAFT_QUEUE and not all(teams[t] for t in (100, 200)):
            # From the desktop's notes: the client says yes and nothing starts.
            return 200, {"failedPlayers": [], "success": True}
        self._champ_select_start_custom()
        return 200, {"failedPlayers": [], "success": True}

    @route("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select", "Leaves a custom game's champion select. 204. "
           "In real mode the phase goes to None but the search stays in state Found and the champion select runs on "
           "unseen; in fixed mode everyone is back in the lobby.", RECORDED)
    def post_cancel_champ_select(self, req):
        cs = self.champ_select
        if cs is None or not cs["custom"] or cs["hidden"]:
            return rpc_error(500, "Not in a custom champion select.")  # unverified
        if self.mode == "fixed":
            self._champ_select_end(to_lobby=True)
        else:
            cs["hidden"] = True
            self._chat_availability("chat")
            self._leave_lobby("None")
            for uri in self._champ_select_uris():
                self.emit(uri, "Delete", None)
        return NO_CONTENT

    # -- members and invitations ---------------------------------------------------------------------------------------
    @route("POST", "/lol-lobby/v2/lobby/invitations", "Invites players: the list comes back with a state each "
           "(`Pending`, or `Error` for someone who cannot be invited).")
    def post_invitations(self, req):
        if self.lobby is None:
            return lobby_not_found()
        out = []
        me = self._me_member()
        for item in req.body if isinstance(req.body, list) else []:
            sid = item.get("toSummonerId") if isinstance(item, dict) else None
            person = self.people.get(sid)
            allowed = me["leader"] or me["canInvite"]
            if person is None or not allowed or sid == self.me["summonerId"]:
                inv = schema.blank("LolLobbyLobbyInvitationDto", toSummonerId=sid or 0, state="Error",
                                   invitationType="lobby", timestamp="0")
            else:
                inv = self._invitation(person, "Pending", self.new_uuid())
                self.lobby["invitations"] = [i for i in self.lobby["invitations"] if i["toSummonerId"] != sid] + [inv]
            out.append(inv)
        self._lobby_changed()
        return 200, copy.deepcopy(out)

    def _member_by_sid(self, sid):
        return next((m for m in self._lobby_humans() if m["summonerId"] == sid), None)

    def _member_op(self, req, change):
        if self.lobby is None:
            return lobby_not_found()
        sid = req.int_param("summonerId")
        member = self._member_by_sid(sid)
        if member is None or not self._me_member()["leader"]:
            return rpc_error(400, "INVALID_PERMISSIONS" if member else "PLAYER_NOT_FOUND")  # unverified
        change(member)
        self._lobby_changed()
        return 200, sid

    @route("POST", "/lol-lobby/v2/lobby/members/{summonerId}/kick", "The leader removes a member. 200 with the id.")
    def post_member_kick(self, req):
        return self._member_op(req, self._remove_member)

    @route("POST", "/lol-lobby/v2/lobby/members/{summonerId}/promote", "The leader hands the lobby over.")
    def post_member_promote(self, req):
        def promote(member):
            self._me_member()["leader"] = False
            member["leader"] = True
        return self._member_op(req, promote)

    @route("POST", "/lol-lobby/v2/lobby/members/{summonerId}/grant-invite", "Lets a member invite others.")
    def post_member_grant(self, req):
        return self._member_op(req, lambda m: m.update(canInvite=True))

    @route("POST", "/lol-lobby/v2/lobby/members/{summonerId}/revoke-invite", "Takes that permission back.")
    def post_member_revoke(self, req):
        return self._member_op(req, lambda m: m.update(canInvite=False))

    def _remove_member(self, member):
        self.lobby["members"].remove(member)
        for team in (100, 200):
            if member in self.lobby["teams"][team]:
                self.lobby["teams"][team].remove(member)

    @route("GET", "/lol-lobby/v2/received-invitations", "Invitations from other players.", RECORDED)
    def get_received_invitations(self, req):
        return 200, copy.deepcopy(self.received_invitations)

    def _received(self, invitation_id):
        return next((i for i in self.received_invitations if i["invitationId"] == invitation_id), None)

    @route("POST", "/lol-lobby/v2/received-invitations/{invitationId}/accept", "Joins the inviter's lobby. 204.")
    def post_invitation_accept(self, req):
        inv = self._received(req.params["invitationId"])
        if inv is None or inv["state"] != "Pending":
            return rpc_error(404, "INVITATION_NOT_FOUND")  # unverified
        if self.phase not in ("None", "Lobby"):
            return rpc_error(400, "INVALID_LOBBY_STATE")  # unverified
        self.received_invitations.remove(inv)
        self.announce("/lol-lobby/v2/received-invitations")
        host = self.people[inv["fromSummonerId"]]
        if self.lobby is not None:
            self._leave_lobby(None)
        self._open_lobby(inv["gameConfig"]["queueId"], leader=host["summonerId"], others=[host])
        return NO_CONTENT

    @route("POST", "/lol-lobby/v2/received-invitations/{invitationId}/decline", "Declines an invitation. 204.")
    def post_invitation_decline(self, req):
        inv = self._received(req.params["invitationId"])
        if inv is None:
            return rpc_error(404, "INVITATION_NOT_FOUND")  # unverified
        self.received_invitations.remove(inv)
        self.announce("/lol-lobby/v2/received-invitations")
        return NO_CONTENT

    @route("POST", "/lol-lobby/v2/eligibility/party", "Queue eligibility of the party (not simulated: an empty "
           "list). Listed because GET on it answers 405 in the recordings.", RECORDED)
    def post_eligibility_party(self, req):
        return 200, []

    @route("POST", "/lol-lobby/v2/play-again", "After a game: back to a lobby of the same queue. 204.")
    def post_play_again(self, req):
        if self.phase not in ("EndOfGame", "PreEndOfGame", "WaitingForStats"):
            return rpc_error(400, "INVALID_LOBBY_STATE")  # unverified
        game = self.game or self.last_game or {}
        self._end_of_game_close()
        queue_id = game.get("queueId")
        if queue_id in seed.queues() and not game.get("custom"):
            self._open_lobby(queue_id)
        elif queue_id in seed.queues():
            self._open_lobby(queue_id, game.get("customRequest") or {"lobbyName": "", "configuration": {}})
        return NO_CONTENT

    # -- queue ---------------------------------------------------------------------------------------------------------
    def _low_priority(self, with_reason=True):
        pen = self.penalties.get("low_priority")
        data = {"bustedLeaverAccessToken": "", "penalizedSummonerIds": [], "penaltyTime": 0.0,
                "penaltyTimeRemaining": 0.0}
        if pen:
            left = max(0.0, pen["until"] - self.clock.now())
            if left > 0:
                data.update(penalizedSummonerIds=[self.me["summonerId"]], penaltyTime=float(pen["total"]),
                            penaltyTimeRemaining=round(left, 3))
        if with_reason:
            data["reason"] = pen["reason"] if pen and data["penaltyTimeRemaining"] else ""
        return data

    def _ready_check_dto(self, team_builder=False):
        rc = (self.search or {}).get("readyCheck")
        data = {"declinerIds": [], "dodgeWarning": "None", "playerResponse": "None", "state": "Invalid", "timer": 0.0}
        if rc:
            data.update(declinerIds=list(rc["decliners"]), playerResponse=rc["response"], state=rc["state"],
                        timer=float(int(max(0.0, self.clock.now() - rc["since"]))))
        if team_builder:
            data["autoAccept"] = False
            if not rc:
                data["state"] = self.tb_ready_state
        else:
            data["suppressUx"] = False
        return data

    def _search_dto(self):
        s = self.search
        waited = max(0.0, self.clock.now() - s["since"]) if s["state"] == "Searching" else s.get("waited", 0.0)
        return {"dodgeData": {"dodgerId": 0, "state": "Invalid"}, "errors": [],
                "estimatedQueueTime": float(s["estimate"]), "isCurrentlyInQueue": True, "lobbyId": "",
                "lowPriorityData": self._low_priority(), "queueId": s["queueId"],
                "readyCheck": self._ready_check_dto(), "searchState": s["state"], "timeInQueue": float(int(waited))}

    @route("GET", "/lol-matchmaking/v1/search", "The queue search; 404 without one. A custom champion select "
           "also makes one, in state Found.", RECORDED)
    def get_search(self, req):
        if self.search is None:
            return rpc_error(404, "No matchmaking search exists.")
        return 200, self._search_dto()

    @route("GET", "/lol-matchmaking/v1/ready-check", "The ready check of the search; 404 without a search.", RECORDED)
    def get_ready_check(self, req):
        if self.search is None:
            return rpc_error(404, "Not attached to a matchmaking queue.")
        return 200, self._ready_check_dto()

    @route("GET", "/lol-lobby/v2/lobby/matchmaking/search-state", "Search state with the errors of the last queue "
           "attempt (queue lockout) and low priority data.", RECORDED)
    def get_search_state(self, req):
        errors = []
        for e in self.search_errors:
            left = max(0.0, e["until"] - self.clock.now())
            if left > 0:
                errors.append(schema.blank("LolMatchmakingMatchmakingSearchErrorResource", id=e["id"],
                                           errorType=e["reason"], penalizedSummonerId=e["summonerId"],
                                           penaltyTimeRemaining=round(left, 3), message=e["reason"]))
        state = self.search["state"] if self.search else ("Error" if errors else "Invalid")
        return 200, {"errors": errors, "lowPriorityData": self._low_priority(), "searchState": state}

    @route("GET", "/lol-lobby-team-builder/v1/matchmaking", "The team builder's view of the search. It keeps the "
           "last queue id and ready check state after the search is gone.", RECORDED)
    def get_tb_matchmaking(self, req):
        s = self.search
        searching = bool(s and s["state"] == "Searching")
        return 200, {"dodgeData": {"dodgerId": 0, "state": "Invalid"}, "errors": [],
                     "estimatedQueueTime": float(s["estimate"]) if searching else 0.0,
                     "isCurrentlyInQueue": searching, "lobbyId": "", "lowPriorityData": self._low_priority(False),
                     "queueId": self.tb_queue_id, "readyCheck": self._ready_check_dto(team_builder=True),
                     "searchState": "Searching" if searching else "Invalid",
                     "timeInQueue": self._search_dto()["timeInQueue"] if searching else 0.0}

    def _search_changed(self):
        for uri in ("/lol-matchmaking/v1/search", "/lol-lobby/v2/lobby/matchmaking/search-state",
                    "/lol-lobby-team-builder/v1/matchmaking"):
            self.announce(uri)
        if self.search is not None:
            self.announce("/lol-matchmaking/v1/ready-check")

    @route("POST", "/lol-lobby/v2/lobby/matchmaking/search", "Starts the queue. 204. With a queue lockout: 400 and "
           "the error appears in search-state (status and body unverified).")
    def post_search(self, req):
        if self.lobby is None:
            return lobby_not_found()
        if self.lobby["custom"] or self.phase != "Lobby" or not self._me_member()["leader"]:
            return rpc_error(400, "INVALID_LOBBY_STATE")  # unverified
        if self.penalties.get("ban"):
            return rpc_error(400, "PLAYER_BANNED")  # unverified
        lock = self.penalties.get("queue_lockout")
        if lock and lock["until"] > self.clock.now():
            self.search_errors = [{"id": 1, "reason": lock["reason"], "until": lock["until"],
                                   "summonerId": lock.get("summonerId") or self.me["summonerId"]}]
            self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
            return rpc_error(400, lock["reason"])
        self.search_errors = []
        queue_id = self.lobby["queueId"]
        self.search = {"queueId": queue_id, "state": "Searching", "since": self.clock.now(), "estimate": 75.0,
                       "readyCheck": None, "custom": False}
        self.tb_queue_id = queue_id
        self.last_queued = {"lobbyId": self.lobby["partyId"], "queueId": queue_id, "isCustom": False}
        self.set_phase("Matchmaking")
        self._search_changed()
        self._lobby_changed()
        self._search_tick = self.clock.call_later(1.0, self._tick_search)
        if self.match_found_after is not None:
            self.match_found(self.match_found_after)
        return NO_CONTENT

    def _tick_search(self):
        """The client announces the search every second because its counters move."""
        with self.lock:
            s = self.search
            if s is None or s.get("custom") or self.phase not in ("Matchmaking", "ReadyCheck"):
                return
            self._search_changed()
            self._search_tick = self.clock.call_later(1.0, self._tick_search)

    def _cancel_search_timers(self):
        for t in [self._search_tick, self._match_timer, *self._ready_timers]:
            if t is not None:
                t.cancel()
        self._search_tick = self._match_timer = None
        self._ready_timers = []

    def _end_search(self):
        """The search is over (cancelled, declined, left): back to the lobby phase if still in queue."""
        self._cancel_search_timers()
        had = self.search is not None
        self.search = None
        if self.phase in ("Matchmaking", "ReadyCheck"):
            self.set_phase("Lobby" if self.lobby is not None else "None")
        if had:
            self.emit("/lol-matchmaking/v1/search", "Delete", None)
            self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
            self.announce("/lol-lobby-team-builder/v1/matchmaking")
        if self.lobby is not None:
            self._lobby_changed()

    @route("DELETE", "/lol-lobby/v2/lobby/matchmaking/search", "Cancels the queue. 204. It does NOT remove the "
           "search a cancelled custom champion select left behind.", RECORDED)
    def delete_lobby_search(self, req):
        if self.search is not None and not self.search.get("custom") and self.phase in ("Matchmaking", "ReadyCheck"):
            self._end_search()
        return NO_CONTENT

    @route("DELETE", "/lol-matchmaking/v1/search", "Removes the search. 204, then GET answers 404. This is what "
           "removes the search left by a cancelled custom champion select.", RECORDED)
    def delete_search(self, req):
        s = self.search
        if s is None:
            return rpc_error(404, "No matchmaking search exists.")  # unverified
        if s.get("custom"):
            cs = self.champ_select
            self.search = None
            self.emit("/lol-matchmaking/v1/search", "Delete", None)
            self.announce("/lol-lobby/v2/lobby/matchmaking/search-state")
            if cs is not None and cs["hidden"] and self.delete_search_stops_hidden_champ_select:
                self._champ_select_drop()
        else:
            self._end_search()
        return NO_CONTENT

    # -- ready check ---------------------------------------------------------------------------------------------------
    def match_found(self, delay=0.0):
        """A match is found `delay` world seconds from now (at once with 0)."""
        with self.lock:
            if self._match_timer is not None:
                self._match_timer.cancel()
            if delay > 0:
                self._match_timer = self.clock.call_later(delay, self.match_found)
                return
            s = self.search
            if s is None or s.get("custom") or self.phase != "Matchmaking":
                return
            s["waited"] = self.clock.now() - s["since"]
            s["state"] = "Found"
            s["readyCheck"] = {"state": "InProgress", "response": "None", "since": self.clock.now(), "decliners": []}
            self.tb_ready_state = "InProgress"
            self.set_phase("ReadyCheck")
            self._search_changed()
            self._ready_timers = [self.clock.call_later(self.timings["ready_check"], self._ready_check_timeout)]
            if self.others_ready == "decline":
                self._ready_timers.append(self.clock.call_later(self.timings["others_accept"], self.ready_check_others,
                                                                "decline"))

    def _ready_check(self):
        s = self.search
        rc = s.get("readyCheck") if s else None
        return rc if rc and rc["state"] == "InProgress" and self.phase == "ReadyCheck" else None

    @route("POST", "/lol-matchmaking/v1/ready-check/accept", "Accepts the match. 204.")
    def post_ready_accept(self, req):
        rc = self._ready_check()
        if rc is None:
            return rpc_error(500, "Not attached to a matchmaking queue.")  # unverified
        rc["response"] = "Accepted"
        self._search_changed()
        if self.others_ready == "accept":
            self._ready_timers.append(self.clock.call_later(self.timings["others_accept"], self.ready_check_others,
                                                            "accept"))
        return NO_CONTENT

    @route("POST", "/lol-matchmaking/v1/ready-check/decline", "Declines the match: out of the queue, back in the "
           "lobby. 204.")
    def post_ready_decline(self, req):
        rc = self._ready_check()
        if rc is None:
            return rpc_error(500, "Not attached to a matchmaking queue.")  # unverified
        rc["response"] = "Declined"
        rc["state"] = "PartyNotReady"
        self.tb_ready_state = "PartyNotReady"
        self._search_changed()
        self._end_search()
        return NO_CONTENT

    def ready_check_others(self, answer="accept"):
        """The other players answer the ready check: "accept" (the match starts if the player accepted too) or
        "decline" (back to searching)."""
        with self.lock:
            rc = self._ready_check()
            if rc is None:
                return
            if answer == "decline":
                rc["state"] = "StrangerNotReady"
                self.tb_ready_state = "StrangerNotReady"
                self._search_changed()
                for t in self._ready_timers:
                    t.cancel()
                self._ready_timers = []
                s = self.search
                s.update(state="Searching", readyCheck=None, since=self.clock.now() - s.get("waited", 0.0))
                self.set_phase("Matchmaking")
                self._search_changed()
                return
            if rc["response"] != "Accepted":
                rc["others"] = True  # they are ready; the match starts when the player accepts
                return
            rc["state"] = "EveryoneReady"
            self.tb_ready_state = "EveryoneReady"
            self._search_changed()
            for t in self._ready_timers:
                t.cancel()
            self._ready_timers = [self.clock.call_later(self.timings["champ_select_after_ready"], self._match_starts)]

    def _ready_check_timeout(self):
        with self.lock:
            rc = self._ready_check()
            if rc is None:
                return
            if rc["response"] == "Accepted":
                if rc.get("others") or self.others_ready == "accept":
                    self.ready_check_others("accept")
                else:
                    self.ready_check_others("decline")  # somebody never answered
                return
            # The player did not answer: removed from the queue, the lobby stays.
            rc["state"] = "PartyNotReady"
            self.tb_ready_state = "PartyNotReady"
            self._search_changed()
            self._end_search()

    def _match_starts(self):
        with self.lock:
            s = self.search
            if s is None or self.phase != "ReadyCheck":
                return
            self._cancel_search_timers()
            self._champ_select_start_matchmade(s["queueId"])

    # -- penalties (set by tests) --------------------------------------------------------------------------------------
    def set_penalty(self, kind, seconds=0, reason=None, games=0, permanent=False, notification="PunishmentIncurred",
                    summoner_id=None):
        """Puts the account under a penalty: "queue_lockout" (seconds, reason QUEUE_DODGER or LEAVER_BUSTED),
        "low_priority" (seconds), "ranked_restriction" (games), "warning" (a leaver buster notice of type
        `notification`, with games), "ban" (seconds or permanent). kind "none" clears all."""
        with self.lock:
            now = self.clock.now()
            if kind == "none":
                self.penalties.clear()
                self.search_errors = []
            elif kind == "queue_lockout":
                self.penalties[kind] = {"until": now + seconds, "reason": reason or "QUEUE_DODGER",
                                        "summonerId": summoner_id}
                # The client lists the lockout once the player tried to queue; tests rarely want to queue first.
                self.search_errors = [{"id": 1, "reason": reason or "QUEUE_DODGER", "until": now + seconds,
                                       "summonerId": summoner_id or self.me["summonerId"]}]
            elif kind == "low_priority":
                self.penalties[kind] = {"until": now + seconds, "total": seconds, "reason": reason or "LEAVER_BUSTED"}
            elif kind == "ranked_restriction":
                self.penalties[kind] = {"games": int(games)}
            elif kind == "warning":
                self.penalties.setdefault(kind, []).append({"id": self.next_id(), "type": notification,
                                                            "games": int(games)})
            elif kind == "ban":
                self.penalties[kind] = {"until": now + seconds, "permanent": bool(permanent),
                                        "reason": reason or "INTENTIONAL_FEEDING"}
            else:
                raise ValueError(f"unknown penalty {kind!r}")
            for uri in ("/lol-lobby/v2/lobby/matchmaking/search-state", "/lol-leaver-buster/v1/notifications"):
                self.announce(uri)
            # These two answer 404 without a penalty: the event then carries null.
            for uri in ("/lol-leaver-buster/v1/ranked-restriction", "/lol-player-behavior/v1/ban"):
                self.emit(uri, "Update", self.read(uri))

    @route("GET", "/lol-leaver-buster/v1/notifications", "Leaver buster notices waiting to be acknowledged.", RECORDED)
    def get_leaver_notifications(self, req):
        me = self.me
        return 200, [schema.blank("LolLeaverBusterLeaverBusterNotificationResource", id=n["id"], msgId=str(n["id"]),
                                  accountId=me["accountId"], type=n["type"], punishedGamesRemaining=n["games"])
                     for n in self.penalties.get("warning", [])]

    @route("GET", "/lol-leaver-buster/v1/ranked-restriction", "Ranked restriction; 404 \"Restrictions not enabled\" "
           "without one.", RECORDED)
    def get_ranked_restriction(self, req):
        pen = self.penalties.get("ranked_restriction")
        if not pen:
            return rpc_error(404, "Restrictions not enabled")
        return 200, schema.blank("LolLeaverBusterRankedRestrictionInfo", punishedGamesRemaining=pen["games"],
                                 needsAck=True)

    @route("GET", "/lol-player-behavior/v1/ban", "Account ban; 404 \"Not found\" without one.", RECORDED)
    def get_ban(self, req):
        pen = self.penalties.get("ban")
        left = max(0.0, pen["until"] - self.clock.now()) if pen else 0.0
        if not pen or not (pen["permanent"] or left > 0):
            return rpc_error(404, "Not found")
        return 200, schema.blank("LolPlayerBehaviorBanNotification", id=1, reason=pen["reason"],
                                 timeUntilBanExpires=int(left * 1000), isPermaBan=pen["permanent"])

    # -- other players (set by tests) ----------------------------------------------------------------------------------
    def lobby_add_member(self, summoner_id=None, team=None):
        """Another player joins the lobby (a friend who accepted an invitation). Returns their summoner id."""
        with self.lock:
            if self.lobby is None:
                raise RuntimeError("no lobby")
            person = self.people.get(summoner_id) if summoner_id else self.new_person()
            member = self._human(person)
            if self.lobby["custom"]:
                taken = [m.get("first") for t in (100, 200) for m in self.lobby["teams"][t] if not m["bot"]]
                member["first"] = next((lane for lane in LANES if lane not in taken), "FILL")
                member["second"] = "UNSELECTED"
                team = team or (100 if len(self.lobby["teams"][100]) <= len(self.lobby["teams"][200]) else 200)
                self.lobby["teams"][team].append(member)
            elif self._shows_positions():
                member["first"], member["second"] = "FILL", "UNSELECTED"
            self.lobby["members"].append(member)
            for inv in self.lobby["invitations"]:
                if inv["toSummonerId"] == person["summonerId"]:
                    inv["state"] = "Accepted"
            self._lobby_changed()
            return person["summonerId"]

    def lobby_remove_member(self, summoner_id):
        with self.lock:
            member = self._member_by_sid(summoner_id) if self.lobby else None
            if member is not None:
                self._remove_member(member)
                self._lobby_changed()

    def lobby_member_ready(self, summoner_id, ready):
        """A member still on the post-game screen shows `ready: false`."""
        with self.lock:
            member = self._member_by_sid(summoner_id)
            member["ready"] = bool(ready)
            self._lobby_changed()

    def receive_invitation(self, from_summoner_id=None, queue_id=420):
        """A friend invites the player. Returns the invitation id."""
        with self.lock:
            person = self.people.get(from_summoner_id) if from_summoner_id else next(iter(self.friends_people()))
            q = seed.queues()[queue_id]
            inv = schema.blank(
                "LolLobbyReceivedInvitationDto", invitationId=self.new_uuid(), fromPuuid=person["puuid"],
                fromSummonerId=person["summonerId"], state="Pending", timestamp=str(self.epoch_ms()),
                fromSummonerName=person["gameName"], canAcceptInvitation=True, invitationType="lobby",
                gameConfig=schema.blank("LolLobbyReceivedInvitationGameConfigDto", gameMode=q["gameMode"],
                                        queueId=queue_id, mapId=q["mapId"], inviteGameType="NORMAL_GAME"))
            self.received_invitations.append(inv)
            self.announce("/lol-lobby/v2/received-invitations")
            return inv["invitationId"]
