"""Auto mode: combination tests (fake champion select).

Each role × state of the listed champion (free, banned, on the enemy team, on a teammate, hovered by
a teammate, not pickable, hovered by me) × phase (hover, ban, pick, after lock) ×
spell/rune choices × session changes and error cases.
"""
import itertools
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_autopilot as ap  # noqa: E402
import kumanda_push_events as push_events  # noqa: E402
import server  # noqa: E402


class ServerTime:
    """The `time` that server.py sees: only sleep changes, the rest is the real time module. server.time is the
    global time module, so mock.patch.object(server.time, "sleep") would affect every thread in the process."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


ME = 2
ROLES = list(ap.ROLES)
# Champions: A, B, C are in the list; X is not
A, B, C, X = 101, 102, 103, 999
CHAMPS = [{"id": i, "name": f"C{i}"} for i in (A, B, C, X, 201, 202, 203, 11)]


class Sim:
    """Champion select client: session, pickable/bannable lists, request log."""

    def __init__(self, session, pickable=None, bannable=None, fail=()):
        self.session = session
        self.pickable = pickable
        self.bannable = bannable
        self.calls = []
        self.fail = list(fail)  # error codes to return in order (PATCH actions)

    def get(self, path, timeout=5):
        if path == "/lol-champ-select/v1/session":
            return self.session
        if path == "/lol-champ-select/v1/pickable-champion-ids":
            return self.pickable
        if path == "/lol-champ-select/v1/bannable-champion-ids":
            return self.bannable
        if path == "/lol-gameflow/v1/session":
            return {"map": {"gameMode": "CLASSIC", "id": 11}}
        return None

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.calls.append((method, path, body))
        if method == "PATCH" and "/session/actions/" in path and self.fail:
            return self.fail.pop(0), {"message": "no"}
        return 204, None

    def patches(self):
        return [(int(p.rsplit("/", 1)[1]), b) for m, p, b in self.calls if m == "PATCH" and "/session/actions/" in p]


def member(cell, position="", champion=0, intent=0):
    return {"cellId": cell, "assignedPosition": position, "championId": champion, "championPickIntent": intent}


def session(position, actions, my_team=None, their_team=None, phase="BAN_PICK", gid=42, my_champion=0, my_intent=0):
    team = [member(ME, position, my_champion, my_intent)] + list(my_team or [])
    return {"gameId": gid, "localPlayerCellId": ME, "timer": {"phase": phase},
            "actions": actions, "myTeam": team, "theirTeam": list(their_team or [])}


def act(aid, kind, actor=ME, in_progress=True, completed=False, champion=0):
    return {"id": aid, "type": kind, "actorCellId": actor, "isInProgress": in_progress,
            "completed": completed, "championId": champion}


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = (server.lcu, dict(server._auto), dict(server._auto_done))
        self.patches = [
            mock.patch.object(server, "time", ServerTime(lambda s: None)),
            mock.patch.object(server, "champions", lambda: CHAMPS),
            mock.patch.object(server, "apply_spells", side_effect=self.fake_spells),
            mock.patch.object(server, "apply_recommended", side_effect=self.fake_recommended),
        ]
        for p in self.patches:
            p.start()
        self.spell_calls, self.rec_calls = [], []
        self.spell_result, self.rec_result = None, (200, {})
        server._auto_events.clear()
        self.reset_done()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        server.lcu, auto, done = self.saved
        server._auto.clear()
        server._auto.update(auto)
        server._auto_done.clear()
        server._auto_done.update(done)

    def reset_done(self):
        server._auto_done.update(session=None, actions=set(), intent=False, loadout=None)

    def fake_spells(self, ids, mode):
        self.spell_calls.append((list(ids), mode))
        return self.spell_result

    def fake_recommended(self, a):
        self.rec_calls.append(a)
        return self.rec_result

    def settings(self, roles, enabled=True, auto_accept=True):
        server._auto.clear()
        server._auto.update(ap.validate({"enabled": enabled, "autoAccept": auto_accept, "roles": roles}))

    def run_cs(self, sim):
        server.lcu = sim
        server._auto_champ_select(sim.session)
        return sim

    def codes(self):
        return [e["code"] for e in server._auto_events]


# State of the first listed champion (A) → how it shows in the session
def blocker(state, cid, kind):
    """(myTeam extras, theirTeam, other completed actions, pickable, bannable, my intent)"""
    mt, tt, acts, pick, ban, my_intent = [], [], [], None, None, 0
    if state == "banned":
        acts.append(act(50, "ban", actor=7, in_progress=False, completed=True, champion=cid))
    elif state == "enemy_locked":
        tt.append(member(7, "", cid))
        acts.append(act(51, "pick", actor=7, in_progress=False, completed=True, champion=cid))
    elif state == "mate_locked":
        mt.append(member(3, "TOP", cid))
        acts.append(act(52, "pick", actor=3, in_progress=False, completed=True, champion=cid))
    elif state == "mate_hovering":  # teammate hovers before their turn
        mt.append(member(3, "TOP", 0, cid))
    elif state == "mate_picking":  # teammate is picking now but has not locked
        mt.append(member(3, "TOP", cid))
        acts.append(act(53, "pick", actor=3, in_progress=True, completed=False, champion=cid))
    elif state == "not_owned":
        pick = [i for i in (B, C, X) if i != cid]
        ban = [i for i in (B, C, X) if i != cid]
    elif state == "my_intent":
        my_intent = cid
    return mt, tt, acts, pick, ban, my_intent


STATES = ["free", "banned", "enemy_locked", "mate_locked", "mate_hovering", "mate_picking", "not_owned", "my_intent"]


class PickCombos(Base):
    """Role × state of the first choice × state of the second choice → locked champion."""

    # States that skip a champion at pick: banned, taken, hovered/picked by a teammate (no stealing),
    # not pickable. My own hover does not skip.
    PICK_BLOCKS = {"banned", "enemy_locked", "mate_locked", "mate_hovering", "mate_picking", "not_owned"}

    def expected_pick(self, s1, s2):
        if s1 not in self.PICK_BLOCKS:
            return A
        if s2 not in self.PICK_BLOCKS:
            return B
        return C

    def test_matrix(self):
        n = 0
        for role, s1, s2 in itertools.product(ROLES, STATES, STATES):
            with self.subTest(role=role, first=s1, second=s2):
                self.reset_done()
                self.settings({role: {"picks": [A, B, C]}})
                mt1, tt1, acts1, pick1, _, my1 = blocker(s1, A, "pick")
                mt2, tt2, acts2, pick2, _, my2 = blocker(s2, B, "pick")
                pickable = None
                if pick1 is not None or pick2 is not None:
                    pickable = [i for i in (A, B, C) if not (i == A and s1 == "not_owned") and not (i == B and s2 == "not_owned")]
                # Two teammates must not use the same cell
                for m in mt2:
                    m["cellId"] = 4
                for a in acts2:
                    a["actorCellId"] = 8 if a["actorCellId"] == 7 else (4 if a["actorCellId"] == 3 else a["actorCellId"])
                    a["id"] += 10
                for m in tt2:
                    m["cellId"] = 8
                my_intent = my1 or my2
                sess = session(role, [acts1 + acts2 + [act(9, "pick")]], mt1 + mt2, tt1 + tt2,
                               my_champion=my_intent, my_intent=my_intent)
                sim = self.run_cs(Sim(sess, pickable=pickable))
                self.assertEqual(sim.patches(), [(9, {"championId": self.expected_pick(s1, s2), "completed": True})])
                n += 1
        self.assertEqual(n, len(ROLES) * len(STATES) ** 2)

    def test_everything_blocked_leaves_pick_to_user(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.reset_done()
                server._auto_events.clear()
                self.settings({role: {"picks": [A]}})
                sess = session(role, [[act(50, "ban", actor=7, in_progress=False, completed=True, champion=A), act(9, "pick")]])
                sim = self.run_cs(Sim(sess))
                self.assertEqual(sim.patches(), [])
                self.assertEqual(self.codes(), ["no_champion_left"])
                # does not retry, does not rewrite the record
                self.run_cs(sim)
                self.assertEqual(self.codes(), ["no_champion_left"])

    def test_other_roles_lists_are_never_used(self):
        for mine, other in itertools.permutations(ROLES, 2):
            with self.subTest(mine=mine, other=other):
                self.reset_done()
                self.settings({other: {"picks": [A], "bans": [B]}})
                sim = self.run_cs(Sim(session(mine, [[act(8, "ban"), act(9, "pick")]])))
                self.assertEqual(sim.calls, [])

    def test_modes_without_role_do_nothing(self):
        full = {r: {"picks": [A], "bans": [B]} for r in ROLES}
        for position in ("", None, "FILL", "UNSELECTED", "NONE"):
            with self.subTest(position=position):
                self.reset_done()
                self.settings(full)
                sim = self.run_cs(Sim(session(position, [[act(8, "ban"), act(9, "pick")]], phase="PLANNING")))
                sim2 = self.run_cs(Sim(session(position, [[act(8, "ban"), act(9, "pick")]])))
                self.assertEqual(sim.calls + sim2.calls, [])

    def test_position_case_insensitive(self):
        for role in ROLES:
            for spelled in (role.lower(), role.title(), role):
                with self.subTest(spelled=spelled):
                    self.reset_done()
                    self.settings({role: {"picks": [A]}})
                    sim = self.run_cs(Sim(session(spelled, [[act(9, "pick")]])))
                    self.assertEqual(sim.patches(), [(9, {"championId": A, "completed": True})])

    def test_not_my_turn_or_done_action_is_left_alone(self):
        self.settings({"MIDDLE": {"picks": [A]}})
        for a in (act(9, "pick", in_progress=False), act(9, "pick", completed=True, champion=B),
                  act(9, "pick", actor=3)):
            with self.subTest(action=a):
                self.reset_done()
                sim = self.run_cs(Sim(session("MIDDLE", [[a]])))
                self.assertEqual(sim.patches(), [])


class BanCombos(Base):
    # States that skip a champion at ban: already banned/taken, hovered by a teammate, not bannable, my own hover
    BAN_BLOCKS = {"banned", "enemy_locked", "mate_locked", "mate_hovering", "mate_picking", "not_owned", "my_intent"}

    def test_matrix(self):
        for role, s1, s2 in itertools.product(ROLES, STATES, STATES):
            with self.subTest(role=role, first=s1, second=s2):
                self.reset_done()
                self.settings({role: {"bans": [A, B, C]}})
                mt1, tt1, acts1, _, ban1, my1 = blocker(s1, A, "ban")
                mt2, tt2, acts2, _, ban2, my2 = blocker(s2, B, "ban")
                for m in mt2:
                    m["cellId"] = 4
                for a in acts2:
                    a["actorCellId"] = 8 if a["actorCellId"] == 7 else (4 if a["actorCellId"] == 3 else a["actorCellId"])
                    a["id"] += 10
                for m in tt2:
                    m["cellId"] = 8
                bannable = None
                if ban1 is not None or ban2 is not None:
                    bannable = [i for i in (A, B, C) if not (i == A and s1 == "not_owned") and not (i == B and s2 == "not_owned")]
                my_intent = my1 or my2
                sess = session(role, [acts1 + acts2 + [act(9, "ban")]], mt1 + mt2, tt1 + tt2, my_intent=my_intent)
                sim = self.run_cs(Sim(sess, bannable=bannable))
                # Only one champion can be hovered: if both are "hovered by me", only A is blocked
                s2_blocks = s2 in self.BAN_BLOCKS and not (s1 == s2 == "my_intent")
                want = A if s1 not in self.BAN_BLOCKS else B if not s2_blocks else C
                self.assertEqual(sim.patches(), [(9, {"championId": want, "completed": True})])

    def test_ban_and_pick_lists_are_separate(self):
        self.settings({"BOTTOM": {"picks": [A], "bans": []}})
        sim = self.run_cs(Sim(session("BOTTOM", [[act(9, "ban")]])))
        self.assertEqual(sim.patches(), [], "with an empty ban list the ban is left to you")
        self.reset_done()
        self.settings({"BOTTOM": {"picks": [], "bans": [B]}})
        sim = self.run_cs(Sim(session("BOTTOM", [[act(9, "pick")]])))
        self.assertEqual(sim.patches(), [])

    def test_ban_then_pick_in_one_session(self):
        self.settings({"UTILITY": {"picks": [A, B], "bans": [A, C]}})
        ban_done = act(8, "ban", in_progress=False, completed=True, champion=A)
        sim = Sim(session("UTILITY", [[act(8, "ban")], [act(9, "pick", in_progress=False)]]))
        self.run_cs(sim)
        self.assertEqual(sim.patches(), [(8, {"championId": A, "completed": True})])
        # ban done, now the pick: B because A was banned
        sim.session = session("UTILITY", [[ban_done], [act(9, "pick")]])
        self.run_cs(sim)
        self.assertEqual(sim.patches()[-1], (9, {"championId": B, "completed": True}))


class PlanningCombos(Base):
    def test_hover_once_with_first_available(self):
        for role, s1 in itertools.product(ROLES, ["free", "not_owned"]):
            with self.subTest(role=role, first=s1):
                self.reset_done()
                self.settings({role: {"picks": [A, B]}})
                pickable = [B, C] if s1 == "not_owned" else None
                sim = Sim(session(role, [[act(9, "pick", in_progress=False)]], phase="PLANNING"), pickable=pickable)
                self.run_cs(sim)
                self.run_cs(sim)  # does not hover again on the second loop
                want = B if s1 == "not_owned" else A
                self.assertEqual(sim.patches(), [(9, {"championId": want})])

    def test_failed_hover_is_not_logged_and_retried_a_few_times(self):
        self.settings({"MIDDLE": {"picks": [A]}})
        sim = Sim(session("MIDDLE", [[act(9, "pick", in_progress=False)]], phase="PLANNING"), fail=[500] * 10)
        for _ in range(6):
            self.run_cs(sim)
        self.assertEqual(len(sim.patches()), 3)
        self.assertNotIn("champ_hovered", self.codes())

    def test_no_hover_without_picks_or_when_user_already_hovering(self):
        self.settings({"JUNGLE": {"bans": [A]}})
        sim = self.run_cs(Sim(session("JUNGLE", [[act(9, "pick", in_progress=False)]], phase="PLANNING")))
        self.assertEqual(sim.calls, [])
        self.reset_done()
        self.settings({"JUNGLE": {"picks": [A]}})
        sim = self.run_cs(Sim(session("JUNGLE", [[act(9, "pick", in_progress=False)]], phase="PLANNING", my_intent=B)))
        self.assertEqual(sim.calls, [], "a champion the user hovers themselves is not overridden")

    def test_nothing_is_locked_during_planning(self):
        self.settings({"TOP": {"picks": [A], "bans": [B]}})
        sim = self.run_cs(Sim(session("TOP", [[act(8, "ban"), act(9, "pick", in_progress=False)]], phase="PLANNING")))
        self.assertFalse(any(b.get("completed") for _, b in sim.patches()))


class LoadoutCombos(Base):
    SPELLS = {"TOP": [[], [4, 14], [4, 12]], "JUNGLE": [[], [11, 4], [4, 11]],
              "MIDDLE": [[], [4, 14]], "BOTTOM": [[], [4, 7]], "UTILITY": [[], [4, 3]]}
    RUNES = ["none", "recommended", "55"]

    def locked_session(self, role, champ):
        return session(role, [[act(9, "pick", in_progress=False, completed=True, champion=champ)]], my_champion=champ)

    def test_matrix(self):
        for role in ROLES:
            for spells, runes in itertools.product(self.SPELLS[role], self.RUNES):
                with self.subTest(role=role, spells=spells, runes=runes):
                    self.reset_done()
                    self.spell_calls.clear()
                    self.rec_calls.clear()
                    self.settings({role: {"picks": [{"id": A, "spells": spells, "runes": runes}, {"id": B}]}})
                    sim = Sim(self.locked_session(role, A))
                    self.run_cs(sim)
                    self.run_cs(sim)  # applied once
                    self.assertEqual(self.spell_calls, [(spells, "CLASSIC")] if spells else [])
                    self.assertEqual(len(self.rec_calls), 1 if runes == "recommended" else 0)
                    if self.rec_calls:
                        self.assertEqual(self.rec_calls[0], {"index": 0, "withSpells": False})
                    page_puts = [c for c in sim.calls if c[:2] == ("PUT", "/lol-perks/v1/currentpage")]
                    self.assertEqual(page_puts, [("PUT", "/lol-perks/v1/currentpage", 55)] if runes == "55" else [])

    def test_not_applied_before_lock(self):
        """Spells/runes are not applied to a champion hovered during pick (not locked yet)."""
        self.settings({"MIDDLE": {"picks": [{"id": A, "spells": [4, 14], "runes": "55"}]}})
        sess = session("MIDDLE", [[act(9, "pick", in_progress=True, champion=A)]], my_champion=A)
        server._auto_done["actions"].add(9)  # our own turn is already handled (e.g. the user hovers by hand)
        server._auto_done["session"] = 42
        sim = self.run_cs(Sim(sess))
        self.assertEqual(self.spell_calls, [])
        self.assertEqual([c for c in sim.calls if c[0] == "PUT"], [])

    def test_reapplied_when_champion_changes(self):
        self.settings({"MIDDLE": {"picks": [{"id": A, "spells": [4, 14], "runes": "none"},
                                            {"id": B, "spells": [4, 7], "runes": "none"}]}})
        sim = Sim(self.locked_session("MIDDLE", A))
        self.run_cs(sim)
        sim.session = self.locked_session("MIDDLE", B)  # swap
        self.run_cs(sim)
        self.assertEqual(self.spell_calls, [([4, 14], "CLASSIC"), ([4, 7], "CLASSIC")])

    def test_unlisted_or_other_role_champion_untouched(self):
        self.settings({"MIDDLE": {"picks": [{"id": A, "spells": [4, 14], "runes": "55"}]},
                       "TOP": {"picks": [{"id": B, "spells": [4, 12], "runes": "56"}]}})
        for role, champ in (("MIDDLE", X), ("MIDDLE", B), ("TOP", A)):
            with self.subTest(role=role, champ=champ):
                self.reset_done()
                self.spell_calls.clear()
                sim = self.run_cs(Sim(self.locked_session(role, champ)))
                self.assertEqual(self.spell_calls, [])
                self.assertEqual(sim.calls, [])

    def test_failures_are_logged_not_raised(self):
        self.settings({"MIDDLE": {"picks": [{"id": A, "spells": [4, 14], "runes": "recommended"}]}})
        for spell_result, rec_result, want in [
            ({"code": "SPELLS_REJECTED", "text": "x", "params": {}}, (409, {}), ["runes_need_page", "spells_failed"]),
            (None, (500, {}), ["runes_failed", "spells_set"]),
            (None, (200, {}), ["runes_applied", "spells_set"]),
        ]:
            with self.subTest(want=want):
                self.reset_done()
                server._auto_events.clear()
                self.spell_result, self.rec_result = spell_result, rec_result
                self.run_cs(Sim(self.locked_session("MIDDLE", A)))
                self.assertEqual(self.codes(), want)

    def test_deleted_rune_page_logged(self):
        self.settings({"MIDDLE": {"picks": [{"id": A, "runes": "55"}]}})
        sim = Sim(self.locked_session("MIDDLE", A))
        sim.request = lambda m, p, b=None, raw=False, timeout=5: (404, {"message": "no page"})
        self.run_cs(sim)
        self.assertEqual(self.codes(), ["rune_page_failed"])


class SessionCombos(Base):
    def test_new_session_without_ids_starts_fresh(self):
        """Dodge/requeue: runs again on a new select even if the session id is missing or unchanged."""
        self.settings({"MIDDLE": {"picks": [A]}})
        sim = Sim(session("MIDDLE", [[act(1, "pick")]], gid=0))
        server.lcu = sim
        with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: "ChampSelect" if p == "/lol-gameflow/v1/gameflow-phase" else Sim.get(sim, p)):
            server._auto["enabled"] = True
            server.autopilot_tick()
            # a player dodged: back to the lobby
        sim.session = None
        with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: "Lobby" if p == "/lol-gameflow/v1/gameflow-phase" else None):
            server.autopilot_tick()
        sim.session = session("MIDDLE", [[act(1, "pick")]], gid=0)
        with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: "ChampSelect" if p == "/lol-gameflow/v1/gameflow-phase" else Sim.get(sim, p)):
            server.autopilot_tick()
        self.assertEqual(sim.patches(), [(1, {"championId": A, "completed": True})] * 2)

    def test_null_session_lists_do_not_raise(self):
        """The client can send null actions / myTeam / theirTeam (e.g. while champ select starts)."""
        self.settings({"MIDDLE": {"picks": [A], "bans": [B]}})
        for field in ("actions", "myTeam", "theirTeam"):
            with self.subTest(field=field):
                self.reset_done()
                server._auto_events.clear()
                raw = session("MIDDLE", [[act(1, "pick")]])
                raw[field] = None
                sim = Sim(raw)
                server.lcu = sim
                with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: "ChampSelect"
                                       if p == "/lol-gameflow/v1/gameflow-phase" else Sim.get(sim, p)), \
                        mock.patch.object(server.PUSH, "active", return_value=False):
                    server._auto["enabled"] = True
                    server.autopilot_tick()
                    self.assertNotIn("error", self.codes())
                    server.my_champ_info()
                    self.assertEqual(server.reroll()[0], 409)
                    self.assertEqual(server.bench_swap(A)[0], 409)

    def test_lock_failure_is_retried_then_given_up(self):
        self.settings({"MIDDLE": {"picks": [A, B]}})
        sim = Sim(session("MIDDLE", [[act(9, "pick")]]), fail=[500, 500, 500, 500])
        for _ in range(6):
            self.run_cs(sim)
        self.assertEqual(len(sim.patches()), 3, "en fazla 3 deneme")
        self.assertEqual(self.codes().count("champ_lock_failed"), 3)

    def test_lock_failure_then_success(self):
        self.settings({"MIDDLE": {"picks": [A, B]}})
        sim = Sim(session("MIDDLE", [[act(9, "pick")]]), fail=[500])
        self.run_cs(sim)
        self.run_cs(sim)
        self.assertEqual(sim.patches(), [(9, {"championId": A, "completed": True})] * 2)
        self.assertIn("champ_locked", self.codes())

    def test_disabled_does_nothing_anywhere(self):
        self.settings({r: {"picks": [A], "bans": [B]} for r in ROLES}, enabled=False)
        for phase in ("ReadyCheck", "ChampSelect"):
            with self.subTest(phase=phase):
                calls = []
                fake = mock.Mock()
                fake.get.side_effect = lambda p, timeout=5: phase if p.endswith("gameflow-phase") else (
                    {"playerResponse": "None"} if "ready-check" in p else session("TOP", [[act(9, "pick")]]))
                fake.request.side_effect = lambda *a, **k: calls.append(a) or (204, None)
                server.lcu = fake
                with mock.patch.object(server.PUSH, "active", return_value=False):
                    server.autopilot_tick()
                self.assertEqual(calls, [])


class ReadyCheckCombos(Base):
    def test_matrix(self):
        for enabled, accept, response in itertools.product([True, False], [True, False],
                                                           ["None", "Accepted", "Declined"]):
            with self.subTest(enabled=enabled, accept=accept, response=response):
                self.settings({}, enabled=enabled, auto_accept=accept)
                calls = []
                fake = mock.Mock()
                fake.get.side_effect = lambda p, timeout=5: "ReadyCheck" if p.endswith("gameflow-phase") else {"playerResponse": response}
                fake.request.side_effect = lambda *a, **k: calls.append(a[:2]) or (204, None)
                server.lcu = fake
                with mock.patch.object(server.PUSH, "active", return_value=False):
                    server.autopilot_tick()
                want = [("POST", "/lol-matchmaking/v1/ready-check/accept")] if enabled and accept and response == "None" else []
                self.assertEqual(calls, want)


class PushCombos(unittest.TestCase):
    """Notification: if auto mode will handle the turn, the turn notification is marked 'auto'; otherwise not."""

    def test_matrix(self):
        for role, has_picks, has_bans, enabled in itertools.product(ROLES + [""], [True, False], [True, False], [True, False]):
            with self.subTest(role=role, picks=has_picks, bans=has_bans, enabled=enabled):
                s = ap.validate({"enabled": enabled, "roles": {r: {"picks": [A] if has_picks else [],
                                                                   "bans": [B] if has_bans else []} for r in ROLES}})
                self.assertEqual(push_events.autopilot_handles(push_events.PICK_TURN, s, role),
                                 bool(enabled and has_picks and role))
                self.assertEqual(push_events.autopilot_handles(push_events.BAN_TURN, s, role),
                                 bool(enabled and has_bans and role))


class SettingsCombos(unittest.TestCase):
    def test_spells_runes_matrix(self):
        spell_opts = [[], [4], [4, 14], [11, 4], [4, 4], [4, 14, 7], ["4", "14"], [0, 14], None]
        rune_opts = ["none", "recommended", "55", 55, "", None, "abc", "-1"]
        for role, spells, runes in itertools.product(ROLES, spell_opts, rune_opts):
            with self.subTest(role=role, spells=spells, runes=runes):
                raw = {"roles": {role: {"picks": [{"id": A, "spells": spells, "runes": runes}]}}}
                clean = [int(x) for x in (spells or []) if int(x) > 0]
                clean = list(dict.fromkeys(clean))[:2]
                bad_spells = len(clean) == 1
                smite_missing = role == "JUNGLE" and len(clean) == 2 and 11 not in clean
                rune_str = str(runes if runes is not None else "none")
                bad_runes = not (rune_str in ("none", "recommended") or rune_str.isdigit())
                if bad_spells or smite_missing or bad_runes:
                    with self.assertRaises(ap.InvalidSettings):
                        ap.validate(raw)
                    # loading from disk does not fail, it drops the bad part
                    pick = ap.load(raw)["roles"][role]["picks"][0]
                    self.assertEqual(pick["spells"], [] if bad_spells or smite_missing else clean)
                    self.assertEqual(pick["runes"], "none" if bad_runes else rune_str)
                else:
                    pick = ap.validate(raw)["roles"][role]["picks"][0]
                    self.assertEqual(pick, {"id": A, "spells": clean, "runes": rune_str})

    def test_saved_settings_round_trip(self):
        for role in ROLES:
            raw = {"enabled": True, "autoAccept": False, "roles": {role: {
                "picks": [{"id": A, "spells": [11, 4] if role == "JUNGLE" else [4, 14], "runes": "recommended"},
                          {"id": B, "spells": [], "runes": "none"}], "bans": [C, X]}}}
            once = ap.validate(raw)
            self.assertEqual(ap.validate(once), once)
            self.assertEqual(ap.load(once), once)

    def test_duplicates_and_limits(self):
        s = ap.validate({"roles": {"TOP": {"picks": [A, A, {"id": A}, B, C, X], "bans": [A, A, B, C, X, 0, -3, "x"]}}})
        self.assertEqual([p["id"] for p in s["roles"]["TOP"]["picks"]], [A, B, C])
        self.assertEqual(s["roles"]["TOP"]["bans"], [A, B, C])

    def test_save_endpoint_combos(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(server, "AUTO_FILE", os.path.join(d, "a.json")):
            saved = dict(server._auto)
            try:
                for body, status in [({"roles": {}}, 200), ({"picks": [A]}, 400),
                                     ({"roles": {"JUNGLE": {"picks": [{"id": A, "spells": [4, 14]}]}}}, 400),
                                     ({"roles": {"JUNGLE": {"picks": [{"id": A, "spells": [4, 11]}]}}}, 200)]:
                    with self.subTest(body=body):
                        st, res = server.save_autopilot(body)
                        self.assertEqual(st, status)
                        if status == 200:
                            self.assertEqual(server.load_autopilot(), server._auto)
            finally:
                server._auto.clear()
                server._auto.update(saved)

    def test_save_replaces_settings_in_one_step_and_writes_atomically(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(server, "AUTO_FILE", os.path.join(d, "a.json")):
            saved = dict(server._auto)
            before = server._auto
            snapshot = dict(before)
            try:
                st, _ = server.save_autopilot({"enabled": True, "roles": {"TOP": {"picks": [A]}}})
                self.assertEqual(st, 200)
                self.assertIsNot(server._auto, before, "settings are swapped, not cleared and refilled")
                self.assertEqual(before, snapshot, "a reader holding the old settings sees them unchanged")
                self.assertEqual(os.listdir(d), ["a.json"], "no temporary file is left")
                with mock.patch.object(server.json, "dump", side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        server.save_autopilot({"enabled": False, "roles": {}})
                self.assertEqual(os.listdir(d), ["a.json"])
                self.assertTrue(server.load_autopilot()["enabled"], "the old file stays whole after a failed write")
                self.assertTrue(server._auto["enabled"], "and the old settings stay in use")
            finally:
                server._auto.clear()
                server._auto.update(saved)


if __name__ == "__main__":
    unittest.main()
