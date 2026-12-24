"""The desktop app's real code (server.py) against the fake League client (fakeclient/).

The fake is served on 127.0.0.1 like the real client; `server` finds it through its own discovery code (only the
operating system's process list is replaced by a line for the fake), talks to it over HTTPS and listens to its
event stream. Nothing of `server` is replaced by a stub: these tests exercise the real requests, caches and waits.

1. The recorded walk again, this time through `server.do_action`: at every step `server.build_state()` must be
   what it was against the real client (`recorded.state`).
2. Whole flows that were never recorded: a matchmade draft game from queue to "play again", ready check answers,
   penalties, the custom game cancel quirk in both modes, ARAM, the client closing and reopening, held requests.

Every test ends with "the desktop asked nothing the fake does not know".
"""
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

from fakeclient import compare, recorded  # noqa: E402
from fakeclient.compare import SHAPE, Rule  # noqa: E402
from fakeclient.httpd import FakeClient  # noqa: E402
from fakeclient.testing import Desktop, wait_until  # noqa: E402
from fakeclient.world import World  # noqa: E402

# Where a state built against the fake may differ from the one built against the real client: only the made-up
# identity (the recorded states had names, tags and icons replaced separately), ids and running time.
STATE_RULES = [
    Rule(SHAPE, r"\.summoner\.(name|tag|icon)", "the player's made-up identity"),
    Rule(SHAPE, r"\.lobby\.chatId", "a new id for every lobby"),
    Rule(SHAPE, r"\.lobby\.members\[\]\.(name|botUuid)", "made-up names; a new id for every bot"),
    Rule(SHAPE, r"\.lobby\.scarcePositions", "chosen by the game servers per lobby"),
    Rule(SHAPE, r"\.lobby\.slotChampions", "which champions the player owns: the recorded state was built from the "
         "real list (every champion), the recorded endpoint holds a made-up one"),
    Rule(SHAPE, r"\.champSelect\.myTeam\[\]\.name", "the player's made-up name"),
    Rule(SHAPE, r"\.champSelect\.timeLeft", "time"),
]
GAME_PHASES = ("GameStart", "InProgress", "Reconnect")


class DesktopCase(unittest.TestCase):
    """A fake client with a frozen clock (tests step it) and the desktop pointed at it."""
    mode = "real"

    def setUp(self):
        self.world = World(mode=self.mode, rate=0)
        self.fake = FakeClient(world=self.world).start()
        self.addCleanup(self.fake.stop)
        self.desktop = Desktop(server, self.fake).start()
        self.addCleanup(self.desktop.stop)
        self.addCleanup(self.assert_nothing_unknown)
        # The first request finds the client; the event stream connects right after.
        self.assertEqual(server.build_state()["phase"], "None")
        self.follow(self.fake)

    def follow(self, fake):
        """Waits until the desktop's event stream is subscribed at `fake`, and counts events from here."""
        self.assertTrue(self.desktop.wait_stream(), "the event stream connects")
        self.assertTrue(wait_until(lambda: fake.listener_count() == 1), "the desktop subscribed to the events")
        self.world = fake.world
        self._base = (server.EVENTS.events, fake.world.event_seq)

    def assert_nothing_unknown(self):
        self.assertEqual(self.world.unknown_paths(), [], "the desktop asked for something the fake does not know")
        self.assertEqual(self.world.errors, [], "the fake itself failed")

    def act(self, type_, expect=None, **fields):
        status, data = server.do_action({"type": type_, **fields})
        if expect is not None:
            self.assertEqual(status, expect, f"{type_}: {data}")
        return status, data

    def settle(self):
        """Waits until the desktop has received every event the fake announced (events drop its cached reads)."""
        received, announced = self._base
        want = self.world.event_seq - announced
        self.assertTrue(wait_until(lambda: server.EVENTS.events - received >= want),
                        "the desktop received the client's events")

    def state(self):
        self.settle()
        return server.build_state()

    def into_champ_select(self, queue_id=420):
        """Lobby, queue, match found, everyone accepts."""
        self.act("create_lobby", 200, queueId=queue_id)
        self.act("search_start", 204)
        self.world.match_found()
        self.assertEqual(self.state()["phase"], "ReadyCheck")
        self.act("accept", 204)
        self.world.advance(self.world.timings["others_accept"])
        self.world.advance(self.world.timings["champ_select_after_ready"])
        st = self.state()
        self.assertEqual(st["phase"], "ChampSelect")
        return st


class RecordedWalk(DesktopCase):
    def test_the_state_at_every_step_is_what_it_was_against_the_real_client(self):
        problems = []
        steps = 0
        for item in recorded.timeline("run1"):
            if "action" in item:
                action = dict(item["action"])
                if action["type"] == "bot_update":
                    # The walk took the bot's id from the lobby, like the phone does.
                    bot = next(m for m in self.state()["lobby"]["members"] if m["bot"])
                    action.update(botUuid=bot["botUuid"], internalName=bot["internalName"])
                status, data = server.do_action(action)
                if status != item["status"]:
                    problems.append(f"{action}: status {item['status']} expected, got {status} {data}")
                continue
            steps += 1
            for d in compare.differences(recorded.state(item["step"]), self.state(), STATE_RULES):
                problems.append(f"state at {item['step']}: {d}")
        self.assertEqual(steps, 27)
        self.assertEqual(problems, [])
        # The custom game quirk is live at the end of the walk: nothing shows it, and a game is about to start.
        self.assertEqual(self.state()["phase"], "None")
        self.assertEqual(server.lcu.get("/lol-matchmaking/v1/search")["searchState"], "Found")


class MatchmadeGame(DesktopCase):
    def test_draft_game_from_queue_to_play_again(self):
        w = self.world
        w.configure(others_auto=False)
        self.act("create_lobby", 200, queueId=420)
        self.act("positions", 201, first="MIDDLE", second="TOP")
        st = self.state()
        self.assertEqual((st["lobby"]["pos1"], st["lobby"]["pos2"]), ("MIDDLE", "TOP"))

        # Queue
        self.act("search_start", 204)
        w.advance(7)
        st = self.state()
        self.assertEqual(st["phase"], "Matchmaking")
        self.assertEqual(st["search"]["timeInQueue"], 7)
        self.assertGreater(st["search"]["estimate"], 0)
        self.assertNotIn("penalty", st)

        # Match found, accept, everyone ready
        w.match_found(2)
        w.advance(2)
        st = self.state()
        self.assertEqual((st["phase"], st["readyCheck"]["response"]), ("ReadyCheck", "None"))
        self.act("accept", 204)
        self.assertEqual(self.state()["readyCheck"]["response"], "Accepted")
        w.ready_check_others("accept")
        w.advance(w.timings["champ_select_after_ready"])

        # Planning: nobody's turn, the pick intent is shown to the team
        st = self.state()
        cs = st["champSelect"]
        self.assertEqual((st["phase"], cs["timerPhase"]), ("ChampSelect", "PLANNING"))
        self.assertEqual((cs["myPosition"], cs["canQuit"], cs["hasBans"], cs["side"]), ("MIDDLE", False, True, "blue"))
        self.assertEqual((len(cs["myTeam"]), len(cs["theirTeam"])), (5, 5))
        self.assertTrue(cs["myAction"]["intent"])
        self.assertEqual(sum(1 for p in cs["myTeam"] if p["isMe"]), 1)
        self.assertTrue(all(p["name"] == "" for p in cs["theirTeam"]), "enemy names stay hidden")
        self.act("hover", 204, actionId=cs["myAction"]["id"], championId=103)
        self.assertEqual(self.state()["champSelect"]["myChampionId"], 103)

        # Bans: all ten at once
        w.advance(w.timings["planning"])
        cs = self.state()["champSelect"]
        self.assertEqual((cs["timerPhase"], cs["currentActionType"], cs["myAction"]["type"]), ("BAN_PICK", "ban", "ban"))
        self.assertIn(157, cs["allowed"])
        self.act("lock", 204, actionId=cs["myAction"]["id"], championId=157)
        enemy_cell = 5
        self.assertTrue(w.champ_select_act(enemy_cell, 238))  # an enemy bans Zed
        w.champ_select_others_act()
        w.advance(w.timings["reveal"])
        cs = self.state()["champSelect"]
        self.assertIn(157, cs["bansMine"])
        self.assertIn(238, cs["bansTheirs"])
        self.assertEqual(cs["currentActionType"], "pick")

        # Picks in turns: first pick, two enemies, then the player's pair
        self.assertIsNone(cs["myAction"])
        w.champ_select_others_act()
        w.champ_select_others_act()
        cs = self.state()["champSelect"]
        self.assertEqual((cs["myAction"]["type"], cs["myAction"]["intent"]), ("pick", False))
        self.assertEqual(cs["myAction"]["championId"], 103, "the champion hovered in planning is preselected")
        self.assertNotIn(157, cs["allowed"])
        self.assertNotIn(238, cs["allowed"])
        self.assertFalse(cs["skinSelectable"])
        self.act("lock", 204, actionId=cs["myAction"]["id"], championId=103)
        cs = self.state()["champSelect"]
        self.assertEqual((cs["myChampionId"], cs["skinSelectable"]), (103, True))
        me = next(p for p in cs["myTeam"] if p["isMe"])
        self.assertTrue(me["locked"])

        # Skin, spells, runes
        skins = server.skins_state()
        self.assertEqual(skins["lockedCount"], 1)
        chroma = skins["skins"][1]["chromas"][0]["id"]
        self.act("skin", 204, skinId=chroma)
        self.act("skin", 400, skinId=103002)  # a skin the player does not own
        self.act("spells", 204, spell1=14, spell2=4)
        cs = self.state()["champSelect"]
        self.assertEqual((cs["skinId"], cs["spells"]), (chroma, [14, 4]))
        runes = server.runes_state()
        self.assertEqual(len(runes["recommended"]), 3)
        own = next(p for p in runes["pages"] if p["name"] == "tank poppy")
        self.act("rune_page", 201, pageId=own["id"])
        self.assertTrue(next(p for p in server.runes_state()["pages"] if p["id"] == own["id"])["current"])
        status, data = self.act("apply_runes", 200, index=1, withSpells=True)
        self.assertNotIn("spellsCode", data, "the recommended spells were set and read back")
        pages = server.runes_state()["pages"]
        current = next(p for p in pages if p["current"])
        self.assertEqual(current["perkIds"], runes["recommended"][1]["perkIds"])
        self.assertEqual({p["name"] for p in pages} >= {"tank poppy", "Kumanda: Yasuo"}, True,
                         "the player's own pages are untouched")
        self.assertEqual(self.state()["champSelect"]["spells"], runes["recommended"][1]["spells"])

        # The rest of the picks, then trades in the last phase
        for _ in range(8):
            w.champ_select_others_act()
        cs = self.state()["champSelect"]
        self.assertEqual(cs["timerPhase"], "FINALIZATION")
        mate = next(p for p in cs["myTeam"] if not p["isMe"])
        self.assertEqual(mate["swaps"]["trade"]["state"], "AVAILABLE")
        w.configure(swap_answer="accept")
        self.act("swap", 200, kind="trade", op="request", id=mate["swaps"]["trade"]["id"])
        w.advance(w.timings["swap_answer"])
        cs = self.state()["champSelect"]
        self.assertEqual(cs["myChampionId"], mate["championId"], "the teammate accepted: champions are swapped")

        # Game start: loading is not "started"
        w.advance(w.timings["finalization"])
        w.advance(w.timings["game_starting"])
        st = self.state()
        self.assertEqual(st["phase"], "GameStart")
        self.assertFalse(st["game"]["loaded"])
        w.advance(w.timings["game_launch"])
        st = self.state()
        self.assertEqual((st["phase"], st["game"]["loaded"], st["game"]["tft"]), ("InProgress", False, False))
        w.game_loaded()
        w.advance(5)
        st = self.state()
        self.assertEqual((st["phase"], st["game"]["loaded"]), ("InProgress", True))
        self.assertGreaterEqual(st["game"]["gameTime"], 4)
        game_id, teams = server.live_game_players()
        self.assertEqual([len(t) for t in teams], [5, 5])
        self.assertTrue(teams[0][2]["isMe"])
        self.assertEqual(len(server.live_client_players()), 10)

        # End of game and play again
        w.game_end(win=True)
        self.assertEqual(self.state()["phase"], "WaitingForStats")
        w.advance(w.timings["waiting_for_stats"])
        self.assertEqual(self.state()["phase"], "PreEndOfGame")
        w.advance(w.timings["pre_end_of_game"])
        st = self.state()
        self.assertEqual(st["phase"], "EndOfGame")
        self.assertNotIn("game", st)
        self.assertTrue(server.lcu.get("/lol-end-of-game/v1/eog-stats-block")["teams"][0]["isWinningTeam"])
        self.act("play_again", 204)
        st = self.state()
        self.assertEqual((st["phase"], st["lobby"]["queueId"]), ("Lobby", 420))

    def test_decline_takes_the_player_out_of_the_queue(self):
        self.act("create_lobby", 200, queueId=400)
        self.act("search_start", 204)
        self.world.match_found()
        self.assertEqual(self.state()["phase"], "ReadyCheck")
        self.act("decline", 204)
        st = self.state()
        self.assertEqual(st["phase"], "Lobby")
        self.assertNotIn("readyCheck", st)
        self.assertNotIn("search", st)

    def test_someone_else_declines_and_the_search_goes_on(self):
        self.act("create_lobby", 200, queueId=400)
        self.act("search_start", 204)
        self.world.advance(30)
        self.world.match_found()
        self.act("accept", 204)
        self.world.ready_check_others("decline")
        st = self.state()
        self.assertEqual(st["phase"], "Matchmaking")
        self.assertGreaterEqual(st["search"]["timeInQueue"], 30, "the time in queue goes on")
        self.act("search_cancel", 204)
        self.assertEqual(self.state()["phase"], "Lobby")

    def test_not_answering_the_ready_check(self):
        self.act("create_lobby", 200, queueId=400)
        self.act("search_start", 204)
        self.world.match_found()
        self.world.advance(5)
        self.assertEqual(self.state()["readyCheck"]["timer"], 5)
        self.world.advance(self.world.timings["ready_check"])
        self.assertEqual(self.state()["phase"], "Lobby")

    def test_swiftplay_goes_from_the_ready_check_into_the_game(self):
        self.act("create_lobby", 200, queueId=480)
        st = self.state()
        self.assertTrue(st["lobby"]["quickPlay"])
        self.assertEqual([s["championId"] for s in st["lobby"]["slots"]], [105, 266])
        self.act("set_slot", 204, index=0, position="MIDDLE", championId=103)
        slot = self.state()["lobby"]["slots"][0]
        self.assertEqual((slot["position"], slot["championId"], slot["skinId"]), ("MIDDLE", 103, 103000))
        self.assertTrue(slot["keystone"], "the client's recommended runes were put into the slot")
        self.act("search_start", 204)
        self.world.match_found()
        self.act("accept", 204)
        self.world.advance(1)
        self.world.advance(1)
        self.assertEqual(self.state()["phase"], "GameStart")

    def test_a_friend_invites_and_the_player_joins_as_a_member(self):
        friend = self.world.friends[0]["summonerId"]
        invitation = self.world.receive_invitation(friend, queue_id=440)
        st = self.state()
        self.assertEqual([i["id"] for i in st["social"]["invites"]], [invitation])
        self.assertEqual(st["social"]["invites"][0]["fromId"], friend)
        self.act("invite_answer", 204, invitationId=invitation, op="accept")
        st = self.state()
        self.assertEqual((st["phase"], st["lobby"]["queueId"], st["lobby"]["isLeader"]), ("Lobby", 440, False))
        self.assertEqual(len(st["lobby"]["members"]), 2)
        self.assertEqual(st["social"]["invites"], [])
        self.act("member_kick", 403, summonerId=friend)

    def test_lobby_members_and_chat(self):
        self.act("create_lobby", 200, queueId=440)
        friend = self.world.friends[0]["summonerId"]
        self.act("invite", 200, summonerId=friend)
        self.assertEqual(server.lcu.get("/lol-lobby/v2/lobby/invitations")[-1]["state"], "Pending")
        self.world.lobby_add_member(friend)
        st = self.state()
        self.assertEqual(len(st["lobby"]["members"]), 2)
        guest = next(m for m in st["lobby"]["members"] if not m["isMe"])
        self.assertEqual((guest["name"], guest["canInvite"]), (self.world.friends[0]["gameName"], False))
        self.act("member_invite", 200, summonerId=friend, op="grant")
        self.assertTrue(next(m for m in self.state()["lobby"]["members"] if not m["isMe"])["canInvite"])
        self.world.lobby_member_ready(friend, False)
        self.assertEqual([r["code"] for r in self.state()["lobby"]["restrictions"]], ["PlayersNotReady"])
        self.act("member_kick", 200, summonerId=friend)
        self.assertEqual(len(self.state()["lobby"]["members"]), 1)
        # Chat: an unread message shows in the state; opening the conversation on the phone marks it read.
        conversation = self.world.receive_message("gl hf", friend)
        self.assertEqual(self.state()["social"]["unread"], 1)
        messages = server.messages_state(conversation)
        self.assertEqual((messages[-1]["body"], messages[-1]["mine"]), ("gl hf", False))
        self.assertEqual(self.state()["social"]["unread"], 0)
        status, _ = server.do_action({"type": "send_message", "conversationId": conversation, "body": "u2"})
        self.assertEqual(status, 200)
        self.assertEqual(server.messages_state(conversation)[-1]["mine"], True)
        self.assertGreater(len(server.friends_state()), 0)
        self.assertEqual(len(server.conversations_state()), 3, "the two recorded conversations and the new one")


class Penalties(DesktopCase):
    def test_each_penalty_reaches_the_state(self):
        w = self.world
        self.assertNotIn("penalty", self.state())
        self.act("create_lobby", 200, queueId=420)
        w.set_penalty("queue_lockout", seconds=300, reason="QUEUE_DODGER")
        w.set_penalty("low_priority", seconds=600)
        w.set_penalty("ranked_restriction", games=3)
        w.set_penalty("warning", notification="PunishmentIncurred", games=5)
        # The queue refuses while locked out.
        status, data = self.act("search_start")
        self.assertEqual((status, data["message"]), (400, "QUEUE_DODGER"))
        w.set_penalty("ban", seconds=3600, reason="CHAT_ABUSE")
        pen = self.state()["penalty"]  # the client's events dropped the desktop's cached penalty reads
        self.assertEqual(pen["queueLockout"], {"seconds": 300, "reason": "QUEUE_DODGER", "mine": True, "name": ""})
        self.assertEqual((pen["lowPriority"]["seconds"], pen["lowPriority"]["total"], pen["lowPriority"]["mine"]),
                         (600, 600, True))
        self.assertEqual(pen["rankedRestriction"], {"games": 3})
        self.assertEqual(pen["warnings"], [{"type": "PunishmentIncurred", "games": 5}])
        self.assertEqual(pen["ban"], {"permanent": False, "seconds": 3600, "reason": "CHAT_ABUSE"})
        # The countdown runs in the client. The desktop keeps its read of the search state until an event (the app
        # counts the seconds down by itself), so the cache is dropped here to look at the client's number.
        w.advance(100)
        server.lcu.clear_cache()
        self.assertEqual(self.state()["penalty"]["queueLockout"]["seconds"], 200)
        w.set_penalty("none")
        self.assertNotIn("penalty", self.state())

    def test_letting_the_pick_timer_run_out_is_a_dodge_with_a_lockout(self):
        w = self.world
        st = self.into_champ_select(420)
        self.assertEqual(st["champSelect"]["timerPhase"], "PLANNING")
        # Nothing hovered, nothing banned, nothing picked: bans end, picks reach the player and time out.
        for _ in range(6):
            w.advance(max(w.timings["planning"], w.timings["ban"], w.timings["pick"]))
            if self.state()["phase"] != "ChampSelect":
                break
        st = self.state()
        self.assertEqual(st["phase"], "Lobby")
        self.assertEqual(st["penalty"]["queueLockout"]["reason"], "QUEUE_DODGER")


class CustomGameQuirk(DesktopCase):
    """The League client does not really cancel a custom game when its champion select is left (its own behavior,
    see the notes: findings, "Behavior of the League client itself")."""

    def start_blind_pick_with_a_bot(self):
        self.act("create_custom", 200, preset="sr", pickType="blind")
        self.act("bot_add", 204, team="200", championId=1, difficulty="RSINTRO", position="TOP")
        self.act("start_custom", 200)
        st = self.state()
        self.assertEqual(st["phase"], "ChampSelect")
        self.assertTrue(st["champSelect"]["canQuit"])
        return st

    def test_real_mode_the_game_starts_by_itself_after_leaving(self):
        w = self.world
        st = self.start_blind_pick_with_a_bot()
        self.act("hover", 204, actionId=st["champSelect"]["myAction"]["id"], championId=1)
        self.act("quit_champselect", 204)
        st = self.state()
        self.assertEqual(st["phase"], "None", "the phone shows the main menu")
        self.assertNotIn("champSelect", st)
        # The search is still there, and it blocks the next custom game.
        self.assertEqual(server.lcu.get("/lol-matchmaking/v1/search")["searchState"], "Found")
        self.act("create_custom", 200, preset="sr", pickType="blind")
        status, data = self.act("start_custom", 409)
        self.assertEqual(data["code"], "CUSTOM_START_FAILED")
        # Cancelling "the queue" does not remove it either.
        self.act("search_cancel", 204)
        self.assertEqual(server.lcu.get("/lol-matchmaking/v1/search")["searchState"], "Found")
        self.act("leave_lobby", 204)
        # A minute later the champion select's timer ends, the hovered champion is locked and the game starts.
        w.advance(w.timings["blind"] + w.timings["custom_finalization"] + w.timings["game_starting"])
        st = self.state()
        self.assertIn(st["phase"], GAME_PHASES)
        self.assertEqual(self.world.game["myChampion"], 1)
        status, data = server.lcu.request("POST", "/lol-gameflow/v1/early-exit")
        self.assertEqual(status, 500)
        self.assertIn("REMOVAL_NOT_ALLOWED", data["message"])
        # The game program is closed: Reconnect, and after some minutes the game ends by itself.
        w.game_process_gone()
        self.assertEqual(self.state()["phase"], "Reconnect")
        w.advance(w.timings["reconnect_until_end"])
        self.assertEqual(self.state()["phase"], "None")

    def test_real_mode_nothing_hovered_no_game(self):
        self.start_blind_pick_with_a_bot()
        self.act("quit_champselect", 204)
        self.world.advance(200)
        self.assertEqual(self.state()["phase"], "None")
        self.assertIsNone(server.lcu.get("/lol-matchmaking/v1/search"), "the search ended with the champion select")

    def test_real_mode_deleting_the_search_frees_the_next_custom_game(self):
        """Deleting the search by hand clears the way for the next custom game. (That it also stops the unseen
        champion select is an assumption of the fake: `delete_search_stops_hidden_champ_select`, see
        fakeclient/README.md.)"""
        st = self.start_blind_pick_with_a_bot()
        self.act("hover", 204, actionId=st["champSelect"]["myAction"]["id"], championId=1)
        self.act("quit_champselect", 204)
        self.assertEqual(server.lcu.request("DELETE", "/lol-matchmaking/v1/search")[0], 204)
        self.assertIsNone(server.lcu.get("/lol-matchmaking/v1/search"))
        self.act("create_custom", 200, preset="sr", pickType="blind")
        self.act("start_custom", 200)
        self.assertEqual(self.state()["phase"], "ChampSelect")

    def test_real_mode_if_deleting_the_search_does_not_stop_the_champion_select(self):
        self.world.configure(delete_search_stops_hidden_champ_select=False)
        st = self.start_blind_pick_with_a_bot()
        self.act("hover", 204, actionId=st["champSelect"]["myAction"]["id"], championId=1)
        self.act("quit_champselect", 204)
        self.assertEqual(server.lcu.request("DELETE", "/lol-matchmaking/v1/search")[0], 204)
        self.world.advance(200)
        self.assertIn(self.state()["phase"], GAME_PHASES)

    def test_real_mode_leaving_from_the_phone_ends_in_a_game_like_leaving_in_the_client(self):
        """The League client's own behavior, the same when the player leaves by hand in the client. The owner decided
        on 2026-12-24 that this is League's problem and not ours to work around: the desktop passes the request on
        and does nothing more."""
        st = self.start_blind_pick_with_a_bot()
        self.act("hover", 204, actionId=st["champSelect"]["myAction"]["id"], championId=1)
        self.act("quit_champselect", 204)
        self.assertEqual(self.state()["phase"], "None", "what the player sees right after leaving")
        self.world.advance(200)
        self.assertIn(self.state()["phase"], GAME_PHASES, "the client starts the game with the hovered champion")


class CustomGameFixed(DesktopCase):
    mode = "fixed"

    def test_fixed_mode_leaving_returns_to_the_lobby_and_nothing_starts(self):
        self.act("create_custom", 200, preset="sr", pickType="blind")
        self.act("bot_add", 204, team="200", championId=1, difficulty="RSINTRO", position="TOP")
        self.act("start_custom", 200)
        st = self.state()
        self.act("hover", 204, actionId=st["champSelect"]["myAction"]["id"], championId=1)
        self.act("quit_champselect", 204)
        st = self.state()
        self.assertEqual((st["phase"], st["lobby"]["queueId"]), ("Lobby", 3100))
        self.assertIsNone(server.lcu.get("/lol-matchmaking/v1/search"))
        self.world.advance(200)
        self.assertEqual(self.state()["phase"], "Lobby")
        # The next start works at once.
        self.act("start_custom", 200)
        self.assertEqual(self.state()["phase"], "ChampSelect")

    def test_custom_lobby_bots_teams_and_pick_types(self):
        self.act("create_custom", 200, preset="sr", pickType="draft")
        st = self.state()
        self.assertEqual((st["lobby"]["pickType"], st["lobby"]["queueId"], st["lobby"]["showPositions"]),
                         ("draft", 3110, True))
        self.assertGreater(len(server.available_bots()), 90)
        self.act("bot_add", 204, team="200", championId=3, difficulty="RSBEGINNER")
        bot = next(m for m in self.state()["lobby"]["members"] if m["bot"])
        self.assertEqual((bot["team"], bot["champion"], bot["botPosition"]), (200, 3, "TOP"))
        self.act("bot_update", 204, botUuid=bot["botUuid"], internalName=bot["internalName"], team="200",
                 championId=4, difficulty="RSINTERMEDIATE", position="JUNGLE")
        bot = next(m for m in self.state()["lobby"]["members"] if m["bot"])
        self.assertEqual((bot["champion"], bot["difficulty"], bot["botPosition"]), (4, "RSINTERMEDIATE", "JUNGLE"))
        self.act("custom_switch_team", 204)
        me = next(m for m in self.state()["lobby"]["members"] if m["isMe"])
        self.assertEqual(me["team"], 200)
        status, data = self.act("change_pick_type", 200, pickType="tournament")
        self.assertEqual(data["botsMissing"], 0)
        st = self.state()
        self.assertEqual((st["lobby"]["pickType"], len(st["lobby"]["members"])), ("tournament", 2))
        bot = next(m for m in st["lobby"]["members"] if m["bot"])
        self.act("bot_remove", 204, botUuid=bot["botUuid"], internalName=bot["internalName"], team="200")
        st = self.state()
        self.assertEqual(len(st["lobby"]["members"]), 1)
        self.assertEqual([r["code"] for r in st["lobby"]["restrictions"]], ["TeamSizeRestriction"])
        # Tournament draft against an empty team: the client says yes and nothing starts; the desktop notices.
        saved = server.CUSTOM_START_WAIT
        server.CUSTOM_START_WAIT = 0.2
        try:
            status, data = self.act("start_custom", 409)
        finally:
            server.CUSTOM_START_WAIT = saved
        self.assertEqual(data["code"], "CUSTOM_START_FAILED")
        # On the ARAM map there are no bots.
        self.act("leave_lobby", 204)
        self.act("create_custom", 200, preset="aram")
        status, data = self.act("bot_add", 400, team="200", championId=3, difficulty="RSBEGINNER")
        self.assertEqual(data["message"], "NO_BOTS_CONFIGURED_FOR_MAP")
        self.assertEqual(server.available_bots(), [])

    def test_custom_tournament_draft_against_a_bot(self):
        w = self.world
        self.act("create_custom", 200, preset="sr", pickType="tournament")
        self.act("bot_add", 204, team="200", championId=3, difficulty="RSBEGINNER", position="MIDDLE")
        self.act("start_custom", 200)
        cs = self.state()["champSelect"]
        self.assertEqual((cs["hasBans"], cs["myAction"]["type"], cs["canQuit"]), (True, "ban", True))
        for champion in (157, 238, 55):
            cs = self.state()["champSelect"]
            self.act("lock", 204, actionId=cs["myAction"]["id"], championId=champion)
        cs = self.state()["champSelect"]
        self.assertEqual((cs["bans"], cs["myAction"]["type"]), ([157, 238, 55], "pick"))
        self.act("lock", 204, actionId=cs["myAction"]["id"], championId=103)
        w.advance(w.timings["custom_finalization"] + w.timings["game_starting"] + 600)
        st = self.state()
        self.assertIn(st["phase"], GAME_PHASES)
        w.game_loaded()
        players = server.live_client_players()
        self.assertEqual(sorted(p["isBot"] for p in players), [False, True])


class Aram(DesktopCase):
    def test_cards_bench_swap_and_reroll(self):
        w = self.world
        w.me["rerollPoints"]["numberOfRolls"] = 2
        w.configure(timings={"game_launch": 1000})
        st = self.into_champ_select(450)
        cs = st["champSelect"]
        self.assertEqual((cs["hasBans"], cs["bench"], cs["rerollsRemaining"]), (False, [], 2))
        self.assertEqual(len(cs["subset"]), 3)
        self.assertEqual(sorted(cs["allowed"]), sorted(cs["subset"]), "only the offered champions can be picked")
        pick, other = cs["subset"][0], cs["subset"][1]
        self.act("lock", 204, actionId=cs["myAction"]["id"], championId=pick)
        cs = self.state()["champSelect"]
        self.assertEqual((cs["myChampionId"], cs["subset"]), (pick, None))
        self.assertEqual({b["championId"] for b in cs["bench"]}, set(st["champSelect"]["subset"]) - {pick},
                         "the cards not taken go to the bench")
        # Bench swap with a champion the player owns
        self.act("bench_swap", 204, championId=other)
        cs = self.state()["champSelect"]
        self.assertEqual(cs["myChampionId"], other)
        self.assertIn(pick, {b["championId"] for b in cs["bench"]})
        # A champion on the bench that the player does not own: the desktop refuses before asking the client.
        known = {c["id"] for c in server.champions()}
        unowned = next(c for c in sorted(known - set(server.playable_champions())) if 0 < c < 1000)
        w.champ_select["bench"].append(unowned)
        w._cs_touch(w.champ_select)
        bench = {b["championId"]: b["owned"] for b in self.state()["champSelect"]["bench"]}
        self.assertFalse(bench[unowned])
        status, data = self.act("bench_swap", 409, championId=unowned)
        self.assertEqual(data["code"], "CHAMPION_NOT_OWNED")
        self.act("bench_swap", 409, championId=99999)
        # Reroll
        self.act("reroll", 204)
        cs = self.state()["champSelect"]
        self.assertNotEqual(cs["myChampionId"], other)
        self.assertEqual(cs["rerollsRemaining"], 1)
        self.assertIn(other, {b["championId"] for b in cs["bench"]})
        self.act("reroll", 204)
        status, data = self.act("reroll", 409)
        self.assertEqual(data["code"], "REROLL_NOT_ALLOWED")
        # The others pick, the last phase runs out, the game starts.
        w.advance(w.timings["aram_pick"])
        self.assertEqual(self.state()["champSelect"]["timerPhase"], "FINALIZATION")
        w.advance(w.timings["aram_finalization"] + w.timings["game_starting"])
        st = self.state()
        self.assertEqual((st["phase"], st["game"]["loaded"]), ("GameStart", False))


class ClientLifecycle(DesktopCase):
    def test_the_client_closes_and_reopens_with_a_new_port_and_password(self):
        self.act("create_lobby", 200, queueId=420)
        self.assertEqual(self.state()["phase"], "Lobby")
        old = self.fake.credentials()
        # The client closes: its process is gone and nothing listens any more.
        self.desktop.point_at(None)
        self.fake.stop(close_world=False)
        self.assertEqual(server.build_state(), {"connected": False})
        self.assertTrue(self.desktop.wait_stream(connected=False))
        with self.assertRaises(server.LCUOffline):
            server.do_action({"type": "leave_lobby"})
        # It starts again: another port, another password, a fresh client (phase None).
        again = FakeClient(world=World(rate=0)).start()
        self.addCleanup(again.stop)
        self.assertNotEqual(again.credentials(), old)
        self.desktop.point_at(again)
        self.assertTrue(wait_until(lambda: server.build_state().get("connected")), "the desktop finds the new client")
        self.follow(again)
        st = server.build_state()
        self.assertEqual((st["phase"], st["summoner"]["name"]), ("None", again.world.me["gameName"]))
        self.assertEqual(server.do_action({"type": "create_lobby", "queueId": 450})[0], 200)
        self.assertTrue(wait_until(lambda: server.build_state()["phase"] == "Lobby"))

    def test_same_port_new_password_is_found_again(self):
        """The client restarted so fast that the desktop still holds the old password: the client answers 401, the
        desktop looks the password up again and repeats the request."""
        port = self.fake.port
        self.desktop.point_at(None)
        self.fake.stop(close_world=False)
        again = FakeClient(world=World(rate=0), port=port).start()
        self.addCleanup(again.stop)
        server.lcu.port, server.lcu._found = port, None  # what the desktop still believes
        server.lcu.auth = "Basic " + "cmlvdDpvbGQtcGFzc3dvcmQ="
        self.desktop.point_at(again)
        self.world = again.world
        self.assertEqual(server.lcu.request("GET", "/lol-gameflow/v1/gameflow-phase"), (200, "None"))
        self.assertEqual(server.lcu.token, again.token)
        statuses = [r["status"] for r in again.world.request_log()]
        self.assertEqual(statuses, [200], "the request with the wrong password never reached the client's API")

    def test_a_slow_client_is_a_timeout_not_a_lost_client(self):
        self.world.add_fault(r"/lol-gameflow/v1/session", delay=0.4, times=1)
        self.assertEqual(server.lcu.request("GET", "/lol-gameflow/v1/session", timeout=0.1), (504, None))
        self.assertIsNotNone(server.lcu.port, "a slow client is still the client")
        time.sleep(0.4)
        self.assertEqual(server.lcu.request("GET", "/lol-gameflow/v1/gameflow-phase"), (200, "None"))
        # An error answer of the client passes through.
        self.world.add_fault(r"/lol-lobby/v2/lobby$", method="POST", status=500,
                             body={"errorCode": "RPC_ERROR", "httpStatus": 500, "message": "boom"}, times=1)
        status, data = self.act("create_lobby", 500, queueId=420)
        self.assertEqual(data["message"], "boom")
        self.assertEqual(self.state()["phase"], "None")

    def test_the_event_stream_survives_ping_and_reconnects_after_a_drop(self):
        self.fake.ping_listeners()
        self.assertTrue(wait_until(lambda: self.fake.pongs() == 1), "the desktop answers a ping")
        self.fake.drop_listeners()
        self.assertTrue(self.desktop.wait_stream(connected=False))
        self.assertTrue(self.desktop.wait_stream(), "it connects again")
        self.assertTrue(wait_until(lambda: self.fake.listener_count() == 1))


class HeldRequests(DesktopCase):
    def held(self, since):
        out = {}

        def ask():
            t0 = time.monotonic()
            out["state"] = server.wait_for_state(since, 5.0)
            out["seconds"] = time.monotonic() - t0
        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        return thread, out

    def test_an_event_of_the_client_wakes_a_held_state_request(self):
        self.act("create_lobby", 200, queueId=440)
        self.settle()
        first = server.wait_for_state(None, 0)
        self.assertTrue(first["live"])
        thread, out = self.held(first["rev"])
        time.sleep(0.15)
        self.assertTrue(thread.is_alive(), "nothing changed: the request is held")
        self.world.lobby_add_member()  # another player joins: only the client knows
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertLess(out["seconds"], 1.5)
        self.assertNotEqual(out["state"]["rev"], first["rev"])
        self.assertEqual(len(out["state"]["lobby"]["members"]), 2)

    def test_a_ticking_queue_timer_does_not_wake_it_but_a_found_match_does(self):
        self.act("create_lobby", 200, queueId=440)
        self.act("search_start", 204)
        self.settle()
        first = server.wait_for_state(None, 0)
        thread, out = self.held(first["rev"])
        self.world.advance(3)  # three "search" events whose only change is the time in queue
        time.sleep(0.2)
        self.assertTrue(thread.is_alive(), "a counter moving is not a change for the phone")
        self.world.match_found()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(out["state"]["phase"], "ReadyCheck")


if __name__ == "__main__":
    unittest.main()
