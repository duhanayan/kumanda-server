"""Command outcome check: catches the client (LCU) saying "ok" to a command without the wanted result happening.

After important commands from the phone (invite, accept, lock, runes, team switch...) we wait briefly and look at
the client state. If the wanted result is not seen we look once more; if it is still missing, an "unexpected
result" (`UNEXPECTED_RESULT`) report goes to telemetry. The report holds only the command name and short codes for
the expected and observed state: no player/champion ids, names or text.

Three verdicts:
- "ok": the wanted result was seen.
- "bad": the client state is clearly different (e.g. accept was acknowledged but the response is "None").
- "moot": undecidable or no longer meaningful (phase changed, no lobby, client closed). No report.

Pure functions work through `get(path)` (tests pass a fake client); timing lives in `Checker`.
"""
import threading
import time

FIRST_DELAY = 2.5  # s: lets the client update its state (upper limit when the client's events are available)
SECOND_DELAY = 3.0  # s: one more look if the first missed it (the client sometimes updates late)

LOBBY = "/lol-lobby/v2/lobby"
SESSION = "/lol-champ-select/v1/session"
READY_CHECK = "/lol-matchmaking/v1/ready-check"
SEARCH_STATE = "/lol-lobby/v2/lobby/matchmaking/search-state"
PHASE = "/lol-gameflow/v1/gameflow-phase"
INVITATIONS = "/lol-lobby/v2/lobby/invitations"
CURRENT_PAGE = "/lol-perks/v1/currentpage"

OK, BAD, MOOT = "ok", "bad", "moot"


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _code(v):
    """Short state code for the report (letters, digits, underscore only)."""
    s = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(v if v is not None else "none"))
    return s[:40] or "none"


# ---------------------------------------------------------------------------
# Reads from the client state
# ---------------------------------------------------------------------------
def _my_cell(session):
    if not isinstance(session, dict):
        return None
    cid = session.get("localPlayerCellId")
    return next((c for c in session.get("myTeam") or [] if isinstance(c, dict) and c.get("cellId") == cid), None)


def _action(session, action_id):
    if not isinstance(session, dict):
        return None
    for group in session.get("actions") or []:
        for act in group or []:
            if isinstance(act, dict) and act.get("id") == action_id:
                return act
    return None


def _my_team(lobby):
    """My team in a custom game (100/200) or None."""
    if not isinstance(lobby, dict):
        return None
    lm = lobby.get("localMember") or {}
    gc = lobby.get("gameConfig") or {}
    for team in (100, 200):
        for m in gc.get(f"customTeam{team}") or []:
            if isinstance(m, dict) and ((lm.get("puuid") and m.get("puuid") == lm.get("puuid"))
                                        or (lm.get("summonerId") and m.get("summonerId") == lm.get("summonerId"))):
                return team
    return None


def _member(lobby, sid):
    if not isinstance(lobby, dict):
        return None
    gc = lobby.get("gameConfig") or {}
    for m in (lobby.get("members") or []) + (gc.get("customTeam100") or []) + (gc.get("customTeam200") or []):
        if isinstance(m, dict) and m.get("summonerId") == sid:
            return m
    return None


# ---------------------------------------------------------------------------
# Commands: state taken before (if needed) and the check done after
# ---------------------------------------------------------------------------
def snapshot(a, get):
    """State before the command, for commands whose result can only be judged against it."""
    t = a.get("type")
    if t == "custom_switch_team":
        return {"team": _my_team(get(LOBBY))}
    if t == "reroll":
        cell = _my_cell(get(SESSION))
        return {"champion": cell.get("championId") if cell else None}
    return None


def check(a, get, before=None):
    """(verdict, expected, observed), or None for an unchecked command."""
    t = a.get("type")
    fn = _CHECKS.get(t)
    if fn is None:
        return None
    try:
        return fn(a, get, before or {})
    except (KeyError, TypeError, ValueError, AttributeError):
        return MOOT, "-", "unreadable"


def _create_lobby(a, get, _):
    want = _int(a.get("queueId"))
    lb = get(LOBBY)
    if not isinstance(lb, dict):
        return BAD, "lobby", "no_lobby"
    have = _int((lb.get("gameConfig") or {}).get("queueId"))
    return (OK if have == want else BAD), "lobby_queue", "other_queue" if have != want else "same_queue"


def _leave_lobby(a, get, _):
    lb = get(LOBBY)
    return (OK, "no_lobby", "no_lobby") if not isinstance(lb, dict) else (BAD, "no_lobby", "still_in_lobby")


def _positions(a, get, _):
    lb = get(LOBBY)
    if not isinstance(lb, dict):
        return MOOT, "positions", "no_lobby"
    lm = lb.get("localMember") or {}
    first, second = lm.get("firstPositionPreference"), lm.get("secondPositionPreference")
    if first == a.get("first", "UNSELECTED") and second == a.get("second", "UNSELECTED"):
        return OK, "positions", "same"
    return BAD, "positions", "differs"


SEARCHING_PHASES = {"Matchmaking", "ReadyCheck", "ChampSelect", "GameStart", "InProgress"}


def _search_start(a, get, _):
    phase = get(PHASE)
    if phase in SEARCHING_PHASES:
        return OK, "searching", _code(phase)
    st = get(SEARCH_STATE)
    if not isinstance(st, dict):
        return MOOT, "searching", "no_search_state"
    state = st.get("searchState")
    if state in ("Searching", "Found"):
        return OK, "searching", _code(state)
    errors = [_code(e.get("errorType")) for e in st.get("errors") or [] if isinstance(e, dict)]
    return BAD, "searching", _code(state) + ("/" + ",".join(errors[:3]) if errors else "")


def _search_cancel(a, get, _):
    phase = get(PHASE)
    if phase in ("ReadyCheck", "ChampSelect", "GameStart", "InProgress"):
        return MOOT, "not_searching", _code(phase)  # match found before the cancel arrived
    st = get(SEARCH_STATE)
    state = st.get("searchState") if isinstance(st, dict) else None
    return (BAD, "not_searching", "searching") if state == "Searching" else (OK, "not_searching", _code(state))


def _ready_check(answer):
    def fn(a, get, _):
        rc = get(READY_CHECK)
        if not isinstance(rc, dict) or rc.get("state") != "InProgress":
            return MOOT, answer.lower(), "no_ready_check"  # over: everyone accepted or someone declined
        response = rc.get("playerResponse")
        return (OK if response == answer else BAD), answer.lower(), _code(response)
    return fn


def _hover(a, get, _):
    act = _action(get(SESSION), _int(a.get("actionId")))
    if not act:
        return MOOT, "hovered", "no_action"
    if act.get("completed"):
        return MOOT, "hovered", "completed"
    return (OK, "hovered", "same") if act.get("championId") == _int(a.get("championId")) \
        else (BAD, "hovered", "other_champion")


def _lock(a, get, _):
    act = _action(get(SESSION), _int(a.get("actionId")))
    if not act:
        return MOOT, "locked", "no_action"
    if not act.get("completed"):
        return BAD, "locked", "not_completed"
    return (OK, "locked", "same") if act.get("championId") == _int(a.get("championId")) \
        else (BAD, "locked", "other_champion")


def _cell_field(field, key, expected_name):
    def fn(a, get, _):
        cell = _my_cell(get(SESSION))
        if not cell:
            return MOOT, expected_name, "no_session"
        return (OK, expected_name, "same") if cell.get(field) == _int(a.get(key)) else (BAD, expected_name, "differs")
    return fn


def _spells(a, get, _):
    cell = _my_cell(get(SESSION))
    if not cell:
        return MOOT, "spells", "no_session"
    want = (_int(a.get("spell1")), _int(a.get("spell2")))
    return (OK, "spells", "same") if (cell.get("spell1Id"), cell.get("spell2Id")) == want else (BAD, "spells", "differs")


def _rune_page(a, get, _):
    page = get(CURRENT_PAGE)
    if not isinstance(page, dict):
        return MOOT, "rune_page", "no_page"
    return (OK, "rune_page", "same") if page.get("id") == _int(a.get("pageId")) else (BAD, "rune_page", "other_page")


def _reroll(a, get, before):
    cell = _my_cell(get(SESSION))
    if not cell or before.get("champion") is None:
        return MOOT, "new_champion", "no_session"
    return (OK, "new_champion", "changed") if cell.get("championId") != before["champion"] \
        else (BAD, "new_champion", "unchanged")


def _invite(a, get, _):
    sid = _int(a.get("summonerId"))
    lb = get(LOBBY)
    if not isinstance(lb, dict):
        return MOOT, "invited", "no_lobby"
    if _member(lb, sid):
        return OK, "invited", "joined"
    invs = get(INVITATIONS)
    mine = [i for i in invs or [] if isinstance(i, dict) and i.get("toSummonerId") == sid]
    if not mine:
        return BAD, "invited", "no_invitation"
    state = mine[-1].get("state")
    return (BAD if state == "Error" else OK), "invited", _code(state)


def _invite_answer(a, get, _):
    if a.get("op") != "accept":
        return None
    lb = get(LOBBY)
    return (OK, "in_lobby", "in_lobby") if isinstance(lb, dict) else (BAD, "in_lobby", "no_lobby")


def _custom_switch_team(a, get, before):
    lb = get(LOBBY)
    if not isinstance(lb, dict):
        return MOOT, "other_team", "no_lobby"
    team, old = _my_team(lb), before.get("team")
    if old is None or team is None:
        return MOOT, "other_team", "team_unknown"
    return (OK, "other_team", "switched") if team != old else (BAD, "other_team", "same_team")


def _member_action(a, get, _):
    sid = _int(a.get("summonerId"))
    lb = get(LOBBY)
    if not isinstance(lb, dict):
        return MOOT, "member", "no_lobby"
    m = _member(lb, sid)
    t = a.get("type")
    if t == "member_kick":
        return (OK, "kicked", "gone") if m is None else (BAD, "kicked", "still_in_lobby")
    if m is None:
        return MOOT, "member", "left"
    if t == "member_promote":
        lm = lb.get("localMember") or {}
        return (OK, "promoted", "leader_changed") if not lm.get("isLeader") else (BAD, "promoted", "still_leader")
    want = a.get("op") == "grant"
    have = bool(m.get("allowedInviteOthers"))
    expected = "can_invite" if want else "cannot_invite"
    return (OK, expected, "same") if have == want else (BAD, expected, "unchanged")


_CHECKS = {
    "create_lobby": _create_lobby,
    "leave_lobby": _leave_lobby,
    "positions": _positions,
    "search_start": _search_start,
    "search_cancel": _search_cancel,
    "accept": _ready_check("Accepted"),
    "decline": _ready_check("Declined"),
    "hover": _hover,
    "lock": _lock,
    "spells": _spells,
    "skin": _cell_field("selectedSkinId", "skinId", "skin"),
    "bench_swap": _cell_field("championId", "championId", "bench_champion"),
    "reroll": _reroll,
    "rune_page": _rune_page,
    "invite": _invite,
    "invite_answer": _invite_answer,
    "custom_switch_team": _custom_switch_team,
    "member_kick": _member_action,
    "member_promote": _member_action,
    "member_invite": _member_action,
}

CHECKED = frozenset(_CHECKS)

# Client resources whose change shows a command's result: with the event stream, the first look happens at the first
# such event (FIRST_DELAY at most) instead of always after FIRST_DELAY.
_LOBBY_EVENTS = ("/lol-lobby/",)
_CHAMP_SELECT_EVENTS = ("/lol-champ-select/",)
EVENT_PREFIXES = {
    "create_lobby": _LOBBY_EVENTS, "leave_lobby": _LOBBY_EVENTS, "positions": _LOBBY_EVENTS,
    "search_start": ("/lol-lobby/v2/lobby/matchmaking/", "/lol-matchmaking/", "/lol-gameflow/"),
    "search_cancel": ("/lol-lobby/v2/lobby/matchmaking/", "/lol-matchmaking/", "/lol-gameflow/"),
    "accept": ("/lol-matchmaking/",), "decline": ("/lol-matchmaking/",),
    "rune_page": ("/lol-perks/",), "apply_runes": ("/lol-perks/",),
    "invite": _LOBBY_EVENTS, "invite_answer": _LOBBY_EVENTS, "custom_switch_team": _LOBBY_EVENTS,
    "member_kick": _LOBBY_EVENTS, "member_promote": _LOBBY_EVENTS, "member_invite": _LOBBY_EVENTS,
}


class Checker:
    """Checks in the background after a command; calls [report] if both looks miss the result.

    report(name, expected, observed, after_ms). A newer command of the same type drops the older check
    (e.g. two hovers in a row: only the last one matters).
    """

    def __init__(self, get, report, first=FIRST_DELAY, second=SECOND_DELAY, timer=threading.Timer, wait_event=None):
        self.get = get
        self.report = report
        self.first = first
        self.second = second
        self.timer = timer
        # wait_event(prefixes, timeout): waits for a client event (sleeps `timeout` without the event stream).
        # Given: the first look runs at the command's first relevant event, FIRST_DELAY at the latest.
        self.wait_event = wait_event
        self._lock = threading.Lock()
        self._seq = {}

    def before(self, a):
        if a.get("type") not in ("custom_switch_team", "reroll"):
            return None
        try:
            return snapshot(a, self.get)
        except Exception:  # noqa: BLE001  (client closed etc.: no check)
            return None

    def schedule(self, a, before=None):
        t = a.get("type")
        if t not in CHECKED:
            return
        with self._lock:
            seq = self._seq.get(t, 0) + 1
            self._seq[t] = seq
        if self.wait_event is not None:
            threading.Thread(target=self._run_on_event, args=(a, before, seq), name="outcome", daemon=True).start()
            return
        self._start(self.first, a, before, seq, retry=True)

    def _run_on_event(self, a, before, seq):
        t0 = time.monotonic()
        try:
            self.wait_event(EVENT_PREFIXES.get(a.get("type"), _LOBBY_EVENTS + _CHAMP_SELECT_EVENTS), self.first)
        except Exception:  # noqa: BLE001 - fall back to the fixed wait
            time.sleep(max(0.0, self.first - (time.monotonic() - t0)))
        self._run(a, before, seq, retry=True, waited=time.monotonic() - t0)

    def _start(self, delay, a, before, seq, retry, waited=None):
        timer = self.timer(delay, self._run, args=(a, before, seq, retry, waited))
        timer.daemon = True
        timer.start()

    def _current(self, t, seq):
        with self._lock:
            return self._seq.get(t) == seq

    def _run(self, a, before, seq, retry, waited=None):
        """`waited`: seconds already waited before the first look (default: the fixed first delay)."""
        t = a.get("type")
        if not self._current(t, seq):
            return
        try:
            result = check(a, self.get, before)
        except Exception:  # noqa: BLE001  (client closed, timeout: no verdict)
            return
        if not result or result[0] != BAD:
            return
        if retry:
            self._start(self.second, a, before, seq, retry=False, waited=self.first if waited is None else waited)
            return
        if self._current(t, seq):
            _, expected, observed = result
            first = self.first if waited is None else waited
            self.report(str(t), expected, observed, int((first + self.second) * 1000))
