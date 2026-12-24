"""The signed-in player, other summoners, friends and chat of the simulated client."""

import copy
import datetime
import json

from fakeclient import schema, seed
from fakeclient.core import NO_CONTENT, RECORDED, not_found, route, rpc_error


class SocialMixin:
    def _init_social(self):
        self.me = seed.me()
        # Recorded: looked up by id the same player comes with `unnamed: true`.
        self._me_by_id = seed.fresh("/lol-summoner/v1/summoners/{summonerId}")
        chat = seed.chat_me()
        # Recorded oddity kept as it is: the lobby and chat show another profile icon and level than
        # current-summoner (the recordings' made-up values were chosen per resource).
        member = seed.lobby_example()["localMember"]
        self.chat_me = chat
        self.people = {}  # summonerId -> {"summonerId", "puuid", "gameName", "tagLine", "profileIconId", ...}
        self.people[self.me["summonerId"]] = {
            "summonerId": self.me["summonerId"], "puuid": self.me["puuid"], "gameName": self.me["gameName"],
            "tagLine": self.me["tagLine"], "profileIconId": self.me["profileIconId"],
            "lobbyIcon": member["summonerIconId"], "lobbyLevel": member["summonerLevel"], "pid": chat["pid"]}
        self.friends = seed.fresh("/lol-chat/v1/friends")
        for f in self.friends:
            self.people[f["summonerId"]] = {"summonerId": f["summonerId"], "puuid": f["puuid"],
                                            "gameName": f["gameName"], "tagLine": f["gameTag"],
                                            "profileIconId": f["icon"], "pid": f["pid"]}
        for r in seed.shared("/lol-match-history/v1/recently-played-summoners"):
            self.people.setdefault(r["summonerId"], {"summonerId": r["summonerId"], "puuid": r["puuid"],
                                                     "gameName": r["gameName"], "tagLine": r["tagLine"],
                                                     "profileIconId": 1 + r["summonerId"] % 28})
        self.conversations = seed.fresh("/lol-chat/v1/conversations")
        messages = seed.fresh("/lol-chat/v1/conversations/{conversationId}/messages")
        self.messages = {c["id"]: [] for c in self.conversations}
        if self.conversations:
            self.messages[self.conversations[0]["id"]] = messages
        self.active_conversation = None
        self._chat_lol = {}  # the parts of /lol-chat/v1/me "lol" that follow the game flow

    # -- people --------------------------------------------------------------------------------------------------------
    def me_person(self):
        return self.people[self.me["summonerId"]]

    def new_person(self, name=None):
        """A made-up player (a stranger in a matchmade game, or a guest in the lobby)."""
        sid = 5000 + len(self.people)
        person = {"summonerId": sid, "puuid": self.new_uuid(), "gameName": name or f"Stranger {sid - 4999}",
                  "tagLine": "FAKE", "profileIconId": 1 + sid % 28}
        self.people[sid] = person
        return person

    def friends_people(self):
        return [self.people[f["summonerId"]] for f in self.friends]

    def _summoner_dto(self, person):
        if person["summonerId"] == self.me["summonerId"]:
            return copy.deepcopy(self._me_by_id)
        dto = copy.deepcopy(self._me_by_id)
        dto.update(accountId=person["summonerId"] + 39, gameName=person["gameName"], tagLine=person["tagLine"],
                   profileIconId=person["profileIconId"], puuid=person["puuid"], summonerId=person["summonerId"],
                   summonerLevel=30 + person["summonerId"] % 400)
        return dto

    @route("GET", "/lol-summoner/v1/current-summoner", "The signed-in player.", RECORDED)
    def get_current_summoner(self, req):
        return 200, copy.deepcopy(self.me)

    @route("GET", "/lol-summoner/v1/summoners/{summonerId}", "A summoner by id (the 404 for an unknown one is "
           "unverified).", RECORDED)
    def get_summoner(self, req):
        person = self.people.get(req.int_param("summonerId"))
        return (200, self._summoner_dto(person)) if person else rpc_error(404, "Summoner not found.")

    @route("GET", "/lol-summoner/v2/summoners/puuid/{puuid}", "A summoner by puuid.", RECORDED)
    def get_summoner_by_puuid(self, req):
        person = next((p for p in self.people.values() if p["puuid"] == req.params["puuid"]), None)
        return (200, self._summoner_dto(person)) if person else rpc_error(404, "Summoner not found.")

    @route("GET", "/lol-summoner/v2/summoners", "Summoners by id list (`?ids=[1,2]`); unknown ids are left out.",
           RECORDED)
    def get_summoners(self, req):
        try:
            ids = json.loads(req.query.get("ids") or "[]")
        except ValueError:
            return rpc_error(400, "Invalid ids.")  # unverified
        return 200, [self._summoner_dto(self.people[i]) for i in ids if i in self.people]

    # -- chat ----------------------------------------------------------------------------------------------------------
    def _chat_status_changed(self):
        """Keeps the game flow parts of the player's chat presence in step, as seen in the recordings."""
        lol = self._chat_lol
        lobby, cs, game = self.lobby, self.champ_select, self.game
        visible_cs = cs if cs is not None and not cs["hidden"] else None
        in_game = game if game is not None and self.phase in ("GameStart", "InProgress", "Reconnect") else None
        queue_id = (lobby or {}).get("queueId") or (visible_cs or {}).get("queueId") or (in_game or {}).get("queueId")
        q = seed.queues().get(queue_id)
        if q is not None:
            custom = bool(q.get("isCustom"))
            # Recorded: a custom game shows queue type NONE, the practice tool its own name.
            kind = ("PRACTICETOOL" if q["gameMode"] == "PRACTICETOOL" else "NONE") if custom else (q.get("type") or "")
            lol.update(queueId=str(queue_id), gameMode=q["gameMode"], isObservable="NONE" if custom else "ALL")
            if in_game is not None:
                status = "inGame"
            elif visible_cs is not None:
                status = "championSelect"
            elif self.phase == "Matchmaking":
                status = "inQueue"
            elif lobby is not None:
                status = "hosting_Custom" if kind == "NONE" else f"hosting_{kind}"
            else:
                status = "outOfGame"
            # Recorded in a running custom game: status inGame with queue type and map empty.
            lol.update(gameStatus=status, gameQueueType=kind if status not in ("outOfGame", "inGame") else "",
                       mapId=str(q["mapId"]) if status == "championSelect" else "")
            if status in ("championSelect", "inGame") and lol.get("_status") != status:
                lol["timeStamp"] = str(self.epoch_ms())
            if status == "inGame":
                champion = in_game.get("myChampion") or 0
                name = (seed.champions().get(champion) or {}).get("name", "")
                lol.update(championId=str(champion), skinVariant=str(champion * 1000), skinname=name,
                           gameId=str(in_game["id"]), spectatorKey="")
            else:
                lol.update(championId="", skinVariant="", skinname="")
            lol["_status"] = status
        elif lol:
            lol.update(gameStatus="outOfGame", gameQueueType="", mapId="", championId="", skinVariant="", skinname="")
        self.announce("/lol-chat/v1/me", only_if_changed=True)

    def _chat_availability(self, value):
        self.chat_me["availability"] = value

    @route("GET", "/lol-chat/v1/me", "The player's chat presence. The `lol` part follows the game flow (status, "
           "queue, mode). Its party fields (`pty`, `ptyType`) appear on the real client some time after a lobby "
           "was opened and are not simulated.", RECORDED)
    def get_chat_me(self, req):
        out = copy.deepcopy(self.chat_me)
        out["lol"].update({k: v for k, v in self._chat_lol.items() if not k.startswith("_")})
        return 200, out

    @route("GET", "/lol-chat/v1/friends", "The friend list.", RECORDED)
    def get_friends(self, req):
        return 200, copy.deepcopy(self.friends)

    @route("GET", "/lol-chat/v1/friend-groups", "Friend groups.", RECORDED)
    def get_friend_groups(self, req):
        return self.static("/lol-chat/v1/friend-groups")

    @route("GET", "/lol-chat/v1/friend-requests", "Not on this client version: 404 \"Invalid URI format\".", RECORDED)
    def get_friend_requests(self, req):
        return not_found()

    @route("GET", "/lol-chat/v1/conversations", "Open conversations with their last message and unread count.",
           RECORDED)
    def get_conversations(self, req):
        return 200, copy.deepcopy(self.conversations)

    @route("GET", "/lol-chat/v1/conversations/active", "The conversation open in the client; 404 when none is.",
           RECORDED)
    def get_active_conversation(self, req):
        if self.active_conversation is None:
            return rpc_error(404, "Error response for GET /chat/v6/conversations/active: ")
        return 200, {"id": self.active_conversation}

    def _conversation(self, conversation_id):
        return next((c for c in self.conversations if c["id"] == conversation_id), None)

    @route("PUT", "/lol-chat/v1/conversations/active", "Opens a conversation, which marks it read. 204.")
    def put_active_conversation(self, req):
        conv = self._conversation((req.body or {}).get("id") if isinstance(req.body, dict) else None)
        if conv is None:
            return rpc_error(404, "Error response for PUT /chat/v6/conversations/active: ")  # unverified
        self.active_conversation = conv["id"]
        if conv["unreadMessageCount"]:
            conv["unreadMessageCount"] = 0
            self.emit(f"/lol-chat/v1/conversations/{conv['id']}", "Update", copy.deepcopy(conv))
        self.emit("/lol-chat/v1/conversations/active", "Update", {"id": conv["id"]})
        return NO_CONTENT

    @route("DELETE", "/lol-chat/v1/conversations/active", "Closes the open conversation. 204.")
    def delete_active_conversation(self, req):
        self.active_conversation = None
        self.emit("/lol-chat/v1/conversations/active", "Delete", None)
        return NO_CONTENT

    @route("GET", "/lol-chat/v1/conversations/{id}/messages", "Messages of a conversation.", RECORDED)
    def get_messages(self, req):
        if self._conversation(req.params["id"]) is None:
            return rpc_error(404, f"Error response for GET /chat/v5/messages/{req.params['id']}: ")  # unverified
        return 200, copy.deepcopy(self.messages.get(req.params["id"], []))

    def _message(self, conv, body, kind, sender):
        now = datetime.datetime.now(datetime.timezone.utc)
        message = schema.blank(
            "LolChatConversationMessageResource", id=self.new_uuid(), type=kind, body=body, fromId=sender["pid"],
            fromPid=sender["pid"], fromPuuid=sender["puuid"], fromSummonerId=sender["summonerId"],
            timestamp=now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z")
        self.messages.setdefault(conv["id"], []).append(message)
        conv["lastMessage"] = copy.deepcopy(message)
        return message

    @route("POST", "/lol-chat/v1/conversations/{id}/messages", "Sends a chat message; answers the message.")
    def post_message(self, req):
        conv = self._conversation(req.params["id"])
        body = req.body if isinstance(req.body, dict) else {}
        if conv is None or not isinstance(body.get("body"), str) or not body["body"]:
            return rpc_error(404 if conv is None else 400, "Error response for POST /chat/v5/messages: ")  # unverified
        message = self._message(conv, body["body"], body.get("type") or "chat", self.me_person())
        self.emit(f"/lol-chat/v1/conversations/{conv['id']}/messages/{message['id']}", "Create", message)
        self.emit(f"/lol-chat/v1/conversations/{conv['id']}", "Update", copy.deepcopy(conv))
        return 200, copy.deepcopy(message)

    # -- other players (set by tests) ----------------------------------------------------------------------------------
    def receive_message(self, body="hello", from_summoner_id=None):
        """A friend writes to the player. Returns the conversation id."""
        with self.lock:
            friend = next(f for f in self.friends if from_summoner_id in (None, f["summonerId"]))
            conv = self._conversation(friend["pid"]) or next(
                (c for c in self.conversations if c["pid"] == friend["pid"]), None)
            if conv is None:
                conv = schema.blank("LolChatConversationResource", id=friend["pid"], pid=friend["pid"],
                                    gameName=friend["gameName"], gameTag=friend["gameTag"], type="chat",
                                    targetRegion="eu1")
                self.conversations.append(conv)
                self.emit(f"/lol-chat/v1/conversations/{conv['id']}", "Create", copy.deepcopy(conv))
            message = self._message(conv, body, "chat", self.people[friend["summonerId"]])
            if self.active_conversation != conv["id"]:
                conv["unreadMessageCount"] += 1
            self.emit(f"/lol-chat/v1/conversations/{conv['id']}/messages/{message['id']}", "Create", message)
            self.emit(f"/lol-chat/v1/conversations/{conv['id']}", "Update", copy.deepcopy(conv))
            return conv["id"]

    def set_friend(self, summoner_id=None, availability="chat", game_status="outOfGame"):
        """A friend comes online, goes away or starts a game."""
        with self.lock:
            friend = next(f for f in self.friends if summoner_id in (None, f["summonerId"]))
            friend["availability"] = availability
            friend["product"] = "league_of_legends" if availability != "offline" else ""
            friend["lol"] = {"gameStatus": game_status} if availability != "offline" else {}
            self.emit(f"/lol-chat/v1/friends/{friend['id']}", "Update", copy.deepcopy(friend))
            return friend["summonerId"]
