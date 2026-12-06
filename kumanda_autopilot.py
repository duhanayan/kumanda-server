"""Auto mode settings: per-role pick and ban lists, spells and runes per champion.

Settings (saved to autopilot.json, sent to / received from the phone):

    {"version": 3, "enabled": bool, "autoAccept": bool,
     "roles": {"TOP": {"picks": [{"id": 103, "spells": [4, 14], "runes": "recommended"}, ...],
                       "bans": [238, 157]},
               "JUNGLE": {...}, "MIDDLE": {...}, "BOTTOM": {...}, "UTILITY": {...}}}

* At most 3 picks and 3 bans per role, in priority order.
* `spells`: [] (leave the client's spells alone) or two spell ids. Jungle picks with spells must
  include Smite (11).
* `runes`: "none" (leave alone), "recommended" or a rune page id as a string.
* In champion select the server uses the list of the role it was assigned; modes without assigned
  roles (ARAM, blind pick, Arena…) get no picks or bans.
* `autoAccept` works on its own: it accepts found matches even while `enabled` (auto pick/ban) is off.
  Up to version 2 it only worked with `enabled`, so older settings (from disk or from an older app,
  which sends no `version`) carry over as `enabled and autoAccept`: nobody starts auto-accepting
  without having asked for it.

Older settings (version 1: one `picks`/`bans` list plus one `spells`/`runes` for everything) keep
only `enabled` and `autoAccept`; every role starts empty, so nothing is picked until the user sets it.
"""

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
MAX_PICKS = 3
MAX_BANS = 3
SMITE = 11


class InvalidSettings(ValueError):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code
        self.text = text


def empty_roles():
    return {r: {"picks": [], "bans": []} for r in ROLES}


VERSION = 3


def defaults():
    return {"version": VERSION, "enabled": False, "autoAccept": False, "roles": empty_roles()}


def _accept(raw):
    """`autoAccept` in the version 3 meaning (independent of `enabled`)."""
    accept = bool(raw.get("autoAccept", True))
    try:
        version = int(raw.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    return accept if version >= 3 else accept and bool(raw.get("enabled"))


def _ids(v, n):
    out = []
    for x in v or []:
        try:
            x = int(x)
        except (TypeError, ValueError):
            continue
        if x > 0 and x not in out:
            out.append(x)
    return out[:n]


def _runes(v):
    v = str(v if v is not None else "none")
    return v if v in ("none", "recommended") or v.isdigit() else None


def _pick(p, strict, role=None):
    """{"id", "spells", "runes"} or None. [strict]: raise on bad spells/runes instead of dropping them."""
    if isinstance(p, (int, str)):
        p = {"id": p}
    if not isinstance(p, dict):
        return None
    try:
        cid = int(p.get("id"))
    except (TypeError, ValueError):
        return None
    if cid <= 0:
        return None
    spells = _ids(p.get("spells"), 2)
    if len(spells) == 1:
        if strict:
            raise InvalidSettings("AUTOPILOT_NEED_TWO_SPELLS", "İki büyü seçmelisin")
        spells = []
    if role == "JUNGLE" and spells and SMITE not in spells:
        if strict:
            raise InvalidSettings("AUTOPILOT_JUNGLE_NEEDS_SMITE", "Ormanda Çarp seçili olmalı")
        spells = []
    runes = _runes(p.get("runes"))
    if runes is None:
        if strict:
            raise InvalidSettings("AUTOPILOT_INVALID_RUNES", "Geçersiz rün seçimi")
        runes = "none"
    return {"id": cid, "spells": spells, "runes": runes}


def _roles(raw, strict):
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for r in ROLES:
        cur = raw.get(r) if isinstance(raw.get(r), dict) else {}
        picks = []
        for p in cur.get("picks") or []:
            p = _pick(p, strict, r)
            if p and all(q["id"] != p["id"] for q in picks):
                picks.append(p)
        out[r] = {"picks": picks[:MAX_PICKS], "bans": _ids(cur.get("bans"), MAX_BANS)}
    return out


def migrate(old):
    """Version 1 → 3: only the switches carry over; roles start empty."""
    return {"version": VERSION, "enabled": bool(old.get("enabled")), "autoAccept": _accept(old),
            "roles": empty_roles()}


def load(raw):
    """Whatever is on disk → valid version 3 settings (never raises)."""
    if not isinstance(raw, dict):
        return defaults()
    if "roles" not in raw:
        return migrate(raw)
    return {"version": VERSION, "enabled": bool(raw.get("enabled")), "autoAccept": _accept(raw),
            "roles": _roles(raw.get("roles"), strict=False)}


def validate(raw):
    """Settings from the phone → valid version 3 settings. Raises InvalidSettings."""
    if not isinstance(raw, dict) or "roles" not in raw:
        raise InvalidSettings("AUTOPILOT_OLD_APP", "Bu ayarlar eski bir uygulamadan geldi; uygulamayı güncelle")
    return {"version": VERSION, "enabled": bool(raw.get("enabled")), "autoAccept": _accept(raw),
            "roles": _roles(raw.get("roles"), strict=True)}


def role_of(position):
    """Client's assignedPosition ("middle", "UTILITY", "") → one of ROLES or None."""
    p = str(position or "").upper()
    return p if p in ROLES else None


def lists_for(settings, position):
    """(picks, bans) for the assigned position; ([], []) when there is no role."""
    r = role_of(position)
    if not r:
        return [], []
    cur = (settings.get("roles") or {}).get(r) or {}
    return list(cur.get("picks") or []), list(cur.get("bans") or [])


def pick_entry(settings, position, champion_id):
    """The pick entry (spells, runes) for the locked champion in this role's list, or None."""
    picks, _ = lists_for(settings, position)
    return next((p for p in picks if p["id"] == champion_id), None)


def first_picks(settings):
    """{role: champion id} of each role's first pick (for the lobby strip)."""
    roles = settings.get("roles") or {}
    return {r: roles[r]["picks"][0]["id"] for r in ROLES if roles.get(r, {}).get("picks")}
