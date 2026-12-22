"""League Remote - detection of notification events (pure logic, does not touch the LCU).

The autopilot loop (server.autopilot_loop) reads the gameflow phase, the ready check state and the
champ select session once a second; this module turns those snapshots into notification events.
The background service in the Android app applies the same rules
(contract: docs/API.md → Notifications).

| event         | when                                                                | dedupe key             |
|---------------|---------------------------------------------------------------------|------------------------|
| `ready_check` | phase became `ReadyCheck` and my response is `None`                 | phase entry time       |
| `ban_turn`    | my `ban` action is `isInProgress`, not completed, not PLANNING      | action id              |
| `pick_turn`   | same for `pick`                                                     | action id              |
| `game_start`  | moved from queue / ready check / champ select / loading screen into a running match | transition time |

Action ids restart in every champ select, so the seen ones are reset when the session (gameId)
changes. If autopilot will handle the event itself it is still reported, but with `auto=True`
(`*_AUTO` body).
"""

import time

import kumanda_autopilot as auto_settings

READY_CHECK = "ready_check"
BAN_TURN = "ban_turn"
PICK_TURN = "pick_turn"
GAME_START = "game_start"
EVENTS = (READY_CHECK, BAN_TURN, PICK_TURN, GAME_START)
# Events that are off unless the registration names them: old apps that do not know them have no text (l10n).
OPT_IN_EVENTS = (GAME_START,)
# Not a client phase: the server passes it while the client says "in game" but the match has not started yet (loading
# screen), so "game started" is sent when the match clock runs, not when the loading screen opens.
LOADING = "GameLoading"
PRE_GAME = ("Matchmaking", "ReadyCheck", "ChampSelect", LOADING)
IN_GAME = ("GameStart", "InProgress", "Reconnect")
GAME_START_TTL = 60

READY_CHECK_TTL = 15  # s: the ready check screen stays up ~12 s
MIN_TURN_TTL = 10


class PushEvent(dict):
    """{event, dedupe, auto, seconds, expiresIn}. A dict, so it goes into JSON/logs easily."""

    @property
    def event(self):
        return self["event"]


def timer_seconds(timer, now=None):
    """Seconds left on the champ select timer (same math as server.time_left)."""
    timer = timer or {}
    if timer.get("isInfinite"):
        return 0
    left = timer.get("adjustedTimeLeftInPhase") or 0
    stamp = timer.get("internalNowInEpochMs")
    if stamp:
        left -= (time.time() if now is None else now) * 1000 - stamp
    return max(0, int(left / 1000))


def my_turn_actions(session):
    """My in-progress, uncompleted ban/pick actions (my turn). Empty during PLANNING."""
    if not session:
        return []
    if (session.get("timer") or {}).get("phase") == "PLANNING":
        return []  # intent phase: not a turn
    me = session.get("localPlayerCellId")
    out = []
    for group in session.get("actions") or []:
        for a in group or []:
            if a.get("actorCellId") != me or a.get("completed") or not a.get("isInProgress"):
                continue
            if a.get("type") in ("ban", "pick") and a.get("id") is not None:
                out.append(a)
    return out


def my_position(session):
    """The role assigned to me in champ select ("MIDDLE"…); "" in modes without roles."""
    session = session or {}
    me = session.get("localPlayerCellId")
    mine = next((p for p in session.get("myTeam") or [] if p.get("cellId") == me), {})
    return str(mine.get("assignedPosition") or "").upper()


def autopilot_handles(event, settings, position=None):
    """Will autopilot handle this event itself (based on settings and the assigned role)?"""
    settings = settings or {}
    if event == READY_CHECK:  # auto accept, independent of autopilot
        return bool(settings.get("autoAccept"))
    if not settings.get("enabled"):
        return False
    if "roles" in settings:
        picks, bans = auto_settings.lists_for(settings, position)
    else:  # old single-list settings
        picks, bans = settings.get("picks"), settings.get("bans")
    if event == BAN_TURN:
        return bool(bans)
    if event == PICK_TURN:
        return bool(picks)
    return False


class EventDetector:
    """Derives new events from successive snapshots; never returns the same event twice."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.phase = None
        self.ready_since = None  # time ReadyCheck was entered (dedupe key)
        self.ready_sent = None
        self.session = None
        self.seen_actions = set()

    def update(self, phase, ready_check=None, session=None, autopilot=None, now=None):
        """One loop step. `phase`: gameflow phase (None if the client is closed), `ready_check`:
        /lol-matchmaking/v1/ready-check, `session`: /lol-champ-select/v1/session,
        `autopilot`: autopilot settings. Returns the list of new events."""
        now = time.time() if now is None else now
        events = []

        # --- Match found ---
        if phase == "ReadyCheck":
            if self.phase != "ReadyCheck" or self.ready_since is None:
                self.ready_since = int(now)
            rc = ready_check or {}
            if rc.get("playerResponse") == "None" and self.ready_sent != self.ready_since:
                self.ready_sent = self.ready_since
                events.append(PushEvent(event=READY_CHECK, dedupe=str(self.ready_since),
                                        auto=autopilot_handles(READY_CHECK, autopilot),
                                        seconds=None, expiresIn=READY_CHECK_TTL))
        else:
            self.ready_since = None

        # --- Ban / pick turn ---
        if phase == "ChampSelect" and session:
            sid = session.get("gameId") or session.get("id")
            if sid != self.session:
                self.session, self.seen_actions = sid, set()
            for a in my_turn_actions(session):
                if a["id"] in self.seen_actions:
                    continue
                self.seen_actions.add(a["id"])
                kind = BAN_TURN if a["type"] == "ban" else PICK_TURN
                secs = timer_seconds(session.get("timer"), now)
                events.append(PushEvent(event=kind, dedupe=str(a["id"]),
                                        auto=autopilot_handles(kind, autopilot, my_position(session)),
                                        seconds=secs, expiresIn=max(MIN_TURN_TTL, secs)))
        elif phase != "ChampSelect":
            # Left champ select (e.g. someone dodged): start over even if the new one has the same gameId
            self.session, self.seen_actions = None, set()

        # --- Game started (only on a transition from pre-game; reconnect or in game at startup does not count) ---
        if phase in IN_GAME and self.phase in PRE_GAME:
            events.append(PushEvent(event=GAME_START, dedupe=str(int(now)), auto=False, seconds=None,
                                    expiresIn=GAME_START_TTL))

        self.phase = phase
        return events
