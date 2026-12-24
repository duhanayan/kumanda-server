"""Turns raw recordings of a real League client into a copy that can be committed.

    python -m fakeclient.sanitize --raw <folder>/raw [--raw <other>/raw ...] --out fakeclient/data/recorded

Raw recordings (fakeclient.record, fakeclient.explore) hold the signed-in player's Riot ID, ids, friends, chat,
match history and session tokens. This rewrites them so the shapes and the game data stay and the person goes:

- every name, Riot ID, puuid, summoner id, account id, chat id, party id and game id found under a known field
  is replaced by a made-up one, the same one everywhere it occurs (also inside other strings and in paths);
- passwords, tokens, signed chat tickets and server addresses are blanked;
- chat texts become "message", notes and status texts are emptied;
- friends, conversations, messages, match history and mastery are cut to a few entries, ranks and owned champions
  are replaced by fixed made-up values.

After writing, every output file is searched for every original value that was replaced. If one is still there
the run fails and names the file, never the value.
"""

import argparse
import gzip
import hashlib
import json
import os
import re
import sys

# Fields whose string value is a secret: blanked, never mapped.
SECRET_KEYS = {"password", "multiuserchatpassword", "lobbypassword", "jwt", "bustedleaveraccesstoken",
               "spectatorkey", "observerserverip", "serverip", "encryptionkey", "handshaketoken", "idtoken",
               "accesstoken", "entitlementstoken", "token", "userauthtoken", "summonertoken", "sessiontoken"}
# Fields that name a person: mapped to "Player N" / "TAG".
NAME_KEYS = {"gamename", "summonername", "summonerinternalname", "tosummonername", "riotidgamename", "riotid",
             "customlobbyname", "lobbyname", "summonerdisplayname"}
TAG_KEYS = {"tagline", "gametag", "riotidtagline"}
# Only personal when the object also carries an id of a person (game data uses the same field names).
NAME_KEYS_IF_PERSON = {"name", "displayname", "internalname"}
PERSON_MARKERS = {"puuid", "summonerid", "accountid", "pid"}
# Free text written by people: emptied or replaced.
TEXT_KEYS = {"note": "", "statusmessage": "", "body": "message"}
# String ids of people, rooms and games.
ID_STRING_KEYS = {"puuid", "frompuuid", "topuuid", "obfuscatedpuuid", "fromobfuscatedpuuid", "pid", "frompid",
                  "fromid", "multiuserchatid", "partyid", "invitationid", "discordid", "chatid", "chatroomid",
                  "lobbyid", "platformgameid", "invitationidentifier"}
ID_STRING_LIST_KEYS = {"puuids"}
# Numeric ids of people and games.
ID_NUMBER_KEYS = {"summonerid", "accountid", "currentaccountid", "fromsummonerid", "tosummonerid", "inviterid",
                  "dodgerid", "gameid", "fromobfuscatedsummonerid", "obfuscatedsummonerid", "originalaccountnumber",
                  "originalaccountid"}
ID_NUMBER_LIST_KEYS = {"summonerids", "declinerids", "dodgeids", "penalizedsummonerids", "membersummonerids",
                       "invitedsummonerids", "allowedsummonerids"}

JWT = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*")
IPV4 = re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}")

# Events are only kept for the parts of the client the desktop app works with. The rest (settings, voice, store,
# messaging, other people's presence) is not needed and is where unexpected personal data would hide.
EVENT_PREFIXES = ("/lol-gameflow/", "/lol-lobby/", "/lol-lobby-team-builder/", "/lol-matchmaking/",
                  "/lol-champ-select/", "/lol-perks/", "/lol-summoner/", "/lol-game-queues/", "/lol-leaver-buster/")

# How many entries of a personal list are kept, by endpoint (matched on the recorded template).
TRIM = (("/lol-chat/v1/friends", 3), ("/lol-chat/v1/conversations/", 3), ("/lol-chat/v1/conversations", 2),
        ("/lol-match-history/v1/recently-played-summoners", 3), ("/lol-champion-mastery/", 8),
        ("/lol-chat/v1/friend-requests", 2), ("/lol-lobby/v2/received-invitations", 2))


class Mapper:
    """Remembers which made-up value stands for which real one."""

    def __init__(self):
        self.strings = {}   # real -> made up
        self.numbers = {}

    def name(self, real):
        if not isinstance(real, str) or not real.strip():
            return real
        if real not in self.strings:
            self.strings[real] = f"Player {len([v for v in self.strings.values() if v.startswith('Player ')]) + 1}"
        return self.strings[real]

    def tag(self, real):
        if not isinstance(real, str) or not real.strip():
            return real
        if real not in self.strings:
            self.strings[real] = f"T{len([v for v in self.strings.values() if re.fullmatch(r'T[0-9]+', v)]) + 1:03d}"
        return self.strings[real]

    def ident(self, real):
        if not isinstance(real, str) or not real.strip():
            return real
        if real not in self.strings:
            n = len([v for v in self.strings.values() if v.startswith("00000000-")]) + 1
            self.strings[real] = f"00000000-0000-4000-8000-{n:012d}"
        return self.strings[real]

    def number(self, real):
        if isinstance(real, bool) or not isinstance(real, int) or real <= 0:
            return real
        if real not in self.numbers:
            self.numbers[real] = 1000 + len(self.numbers) + 1
        return self.numbers[real]


def collect(x, m, path=""):
    """First pass: learn every personal value under a known field."""
    if isinstance(x, dict):
        lower = {k.lower() for k in x}
        person = bool(lower & PERSON_MARKERS) or "/lol-chat/" in path
        for k, v in x.items():
            kl = k.lower()
            if kl in NAME_KEYS or (kl in NAME_KEYS_IF_PERSON and person):
                if isinstance(v, str) and "#" in v and kl == "riotid":
                    game, _, tag = v.partition("#")
                    m.name(game)
                    m.tag(tag)
                m.name(v)
            elif kl in TAG_KEYS:
                m.tag(v)
            elif kl in ID_STRING_KEYS or (kl == "id" and isinstance(v, str) and ("@" in v or person)):
                m.ident(v)
                if isinstance(v, str) and "@" in v:
                    m.ident(v.split("@")[0])
            elif kl in ID_STRING_LIST_KEYS and isinstance(v, list):
                for item in v:
                    m.ident(item)
            elif kl in ID_NUMBER_KEYS or kl.endswith(("summonerid", "accountid")):
                m.number(v)
            elif (kl in ID_NUMBER_LIST_KEYS or kl.endswith(("summonerids", "accountids"))) and isinstance(v, list):
                for item in v:
                    m.number(item)
            collect(v, m, path)
    elif isinstance(x, list):
        for v in x:
            collect(v, m, path)


def scrub_text(s, m, pattern):
    if not s:
        return s
    s = JWT.sub("redacted.jwt", s)
    s = EMAIL.sub("player@example.invalid", s) if "@" in s and "pvp.net" not in s else s
    s = IPV4.sub("10.0.0.1", s)
    if pattern:
        s = pattern.sub(lambda mo: m.strings[mo.group(0)], s)
    return s


def scrub(x, m, pattern, numbers_text, path=""):
    """Second pass: rewrite."""
    if isinstance(x, dict):
        out = {}
        person = bool({k.lower() for k in x} & PERSON_MARKERS)
        for k, v in x.items():
            kl = k.lower()
            if kl in SECRET_KEYS or kl.endswith("token") or kl.endswith("password"):
                out[k] = "" if isinstance(v, str) else scrub(v, m, pattern, numbers_text, path) if isinstance(v, (dict, list)) else v
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[k] = 0
                continue
            if kl in TEXT_KEYS and isinstance(v, str):
                out[k] = TEXT_KEYS[kl] if v else v
                continue
            if isinstance(v, str) and v in m.strings and (
                    kl in NAME_KEYS or kl in TAG_KEYS or kl in ID_STRING_KEYS or kl == "id"
                    or (kl in NAME_KEYS_IF_PERSON and (person or "/lol-chat/" in path))):
                out[k] = m.strings[v]
                continue
            if kl == "riotid" and isinstance(v, str) and "#" in v:
                game, _, tag = v.partition("#")
                out[k] = f"{m.strings.get(game, game)}#{m.strings.get(tag, tag)}"
                continue
            if kl in ID_STRING_LIST_KEYS and isinstance(v, list):
                out[k] = [m.strings.get(i, i) if isinstance(i, str) else i for i in v]
                continue
            if (kl in ID_NUMBER_KEYS or kl.endswith(("summonerid", "accountid"))) and isinstance(v, int) and not isinstance(v, bool):
                out[k] = m.numbers.get(v, v)
                continue
            if (kl in ID_NUMBER_LIST_KEYS or kl.endswith(("summonerids", "accountids"))) and isinstance(v, list):
                out[k] = [m.numbers.get(i, i) for i in v]
                continue
            out[scrub_text(k, m, pattern) if isinstance(k, str) else k] = scrub(v, m, pattern, numbers_text, path)
        return out
    if isinstance(x, list):
        return [scrub(v, m, pattern, numbers_text, path) for v in x]
    if isinstance(x, str):
        s = scrub_text(x, m, pattern)
        if numbers_text:
            s = numbers_text.sub(lambda mo: str(m.numbers[int(mo.group(0))]), s)
        return s
    return x


def reshape(template, body):
    """Per endpoint: cut personal lists short and replace values that describe the player with fixed ones."""
    if template.startswith("/lol-chat/v1/friends") and isinstance(body, list):
        body = body[:3]
    for prefix, keep in TRIM:
        if template.startswith(prefix) and isinstance(body, list):
            body = body[:keep]
            break
    if template.startswith("/lol-match-history/v1/products/") and isinstance(body, dict):
        games = (body.get("games") or {}).get("games")
        if isinstance(games, list):
            body["games"]["games"] = games[:2]
            body["games"]["gameCount"] = len(body["games"]["games"])
    if template.startswith("/lol-champions/v1/owned-champions-minimal") and isinstance(body, list):
        for c in body:
            own = c.get("ownership")
            if isinstance(own, dict):
                own["owned"] = c.get("id", 0) % 3 != 0  # made up: two thirds owned, by id
                if isinstance(own.get("rental"), dict):
                    own["rental"].update(rented=False)
            c["purchased"] = 0 if "purchased" in c else c.get("purchased")
            if c.get("purchased") is None:
                c.pop("purchased", None)
    if template.startswith("/lol-champion-mastery/") and isinstance(body, list):
        for i, c in enumerate(body):
            c.update(championId=[1, 22, 103, 99, 51, 222, 412, 64][i % 8], championPoints=100000 - 10000 * i,
                     championLevel=max(1, 10 - i), lastPlayTime=1766500000000 - i * 86400000)
    if template.startswith("/lol-ranked/") and isinstance(body, (dict, list)):
        def rank(x):
            if isinstance(x, dict):
                if "tier" in x and x.get("tier") not in ("", "NONE", None, "UNRANKED"):
                    x.update(tier="GOLD", division="II", leaguePoints=50, wins=20, losses=18)
                for k in ("highestTier", "previousSeasonHighestTier", "previousSeasonEndTier"):
                    if x.get(k) not in ("", "NONE", None, "UNRANKED"):
                        x[k] = "GOLD"
                for v in x.values():
                    rank(v)
            elif isinstance(x, list):
                for v in x:
                    rank(v)
        rank(body)
    if template.startswith("/lol-summoner/") and isinstance(body, (dict, list)):
        for s in body if isinstance(body, list) else [body]:
            if isinstance(s, dict) and "summonerLevel" in s:
                s.update(summonerLevel=100, xpSinceLastLevel=1000, xpUntilNextLevel=2000, percentCompleteForNextLevel=33,
                         profileIconId=29)
    return body


def load_steps(raw):
    """Yields (step name, template, status, body) for every recorded answer under one raw folder."""
    for step in sorted(os.listdir(raw)):
        folder = os.path.join(raw, step)
        if not os.path.isdir(folder) or step.startswith("live"):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json") or name in ("index.json", "state.json"):
                continue
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and "template" in d:
                yield step, d["template"], d.get("status"), d.get("body")


def load_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--raw", action="append", required=True, help="a raw folder (repeat for several runs)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-events", type=int, default=600)
    args = ap.parse_args(argv)

    runs = []
    for i, raw in enumerate(args.raw):
        prefix = f"run{i + 1}"
        runs.append({"prefix": prefix, "raw": raw, "answers": list(load_steps(raw)),
                     "trace": load_lines(os.path.join(raw, "trace.jsonl")),
                     "events": load_lines(os.path.join(raw, "events.jsonl")),
                     "steps": load_lines(os.path.join(raw, "steps.jsonl")),
                     "states": {}, "live": {}})
        for step in sorted(os.listdir(raw)):
            state = os.path.join(raw, step, "state.json")
            if os.path.exists(state):
                with open(state, encoding="utf-8") as f:
                    runs[-1]["states"][step] = json.load(f)
            if step.startswith("live"):
                for name in sorted(os.listdir(os.path.join(raw, step))):
                    with open(os.path.join(raw, step, name), "rb") as f:
                        data = f.read()
                    try:
                        runs[-1]["live"][name] = json.loads(data)
                    except ValueError:
                        pass

    m = Mapper()
    for run in runs:
        for _, template, _, body in run["answers"]:
            collect(body, m, template)
        for row in run["trace"]:
            collect(row.get("body"), m, row.get("path", ""))
            collect(row.get("answer"), m, row.get("path", ""))
        for row in run["events"]:
            collect(row.get("data"), m, row.get("uri") or "")
        for state in run["states"].values():
            collect(state, m)
        for name, data in run["live"].items():
            collect(data, m, "/liveclientdata/" + name)
            if name.startswith("activeplayername") and isinstance(data, str):
                game, _, tag = data.partition("#")
                m.name(data)
                m.name(game)
                m.tag(tag)

    # Inside other text (chat ids, paths, combined fields) only values that cannot be an ordinary word or number are
    # replaced: at least 6 characters, not all digits, and not a word of the game's own data (a player can be
    # called like a champion). Shorter ones are replaced under their own field only.
    vocabulary = ""
    for run in runs:
        for _, template, _, body in run["answers"]:
            if template.startswith("/lol-game-data/") or template.startswith("/lol-game-queues/"):
                vocabulary += json.dumps(body, ensure_ascii=False)
    safe = sorted((s for s in m.strings if len(s) >= 6 and not s.isdigit() and s not in vocabulary),
                  key=len, reverse=True)
    pattern = (re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(s) for s in safe) + r")(?![A-Za-z0-9])")
               if safe else None)
    big_numbers = sorted((str(n) for n in m.numbers if n >= 10 ** 7), key=len, reverse=True)
    numbers_text = re.compile(r"(?<!\d)(" + "|".join(big_numbers) + r")(?!\d)") if big_numbers else None

    os.makedirs(os.path.join(args.out, "blobs"), exist_ok=True)
    written = []

    def put(obj):
        text = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        name = hashlib.sha1(text.encode()).hexdigest()[:16] + ".json.gz"
        path = os.path.join(args.out, "blobs", name)
        if not os.path.exists(path):
            # mtime=0 and a fixed name: the same content always gives the same bytes (clean git diffs)
            with open(path, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=9) as z:
                z.write(text.encode("utf-8"))
        written.append(path)
        return name

    def save(name, obj):
        path = os.path.join(args.out, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=1)
        written.append(path)

    index = {"runs": {}}
    for run in runs:
        steps = {}
        for step, template, status, body in run["answers"]:
            clean = scrub(reshape(template, body), m, pattern, numbers_text, template)
            steps.setdefault(step, {})[template] = {"status": status, "blob": put(clean)}
        trace = [{"method": r["method"], "path": scrub_text(r["path"], m, pattern), "status": r["status"],
                  "body": scrub(r.get("body"), m, pattern, numbers_text, r["path"]),
                  "answer": scrub(r.get("answer"), m, pattern, numbers_text, r["path"])} for r in run["trace"]]
        t0 = run["events"][0]["t"] if run["events"] else 0
        kept = [e for e in run["events"] if (e.get("uri") or "").startswith(EVENT_PREFIXES)]
        events = [{"t": round(e["t"] - t0, 3), "uri": scrub_text(e.get("uri") or "", m, pattern),
                   "eventType": e.get("eventType"),
                   "data": scrub(e.get("data"), m, pattern, numbers_text, e.get("uri") or "")}
                  for e in kept[:args.max_events]]
        timeline = [{"t": round(s["t"] - t0, 3) if t0 else 0, **{k: scrub(v, m, pattern, numbers_text) for k, v in s.items() if k != "t"}}
                    for s in run["steps"]]
        index["runs"][run["prefix"]] = {
            "steps": steps,
            "states": {step: put(scrub(state, m, pattern, numbers_text)) for step, state in run["states"].items()},
            "trace": put(trace), "events": put(events), "timeline": put(timeline),
            "live": {name: put(scrub(data, m, pattern, numbers_text, "/liveclientdata/")) for name, data in run["live"].items()},
        }
    for run in runs:
        help_path = os.path.join(run["raw"], "help-full.json")
        if os.path.exists(help_path):
            with open(help_path, encoding="utf-8") as f:
                full = json.load(f)
            slim = {"types": full.get("types"),
                    "functions": [{k: fn.get(k) for k in ("name", "arguments", "returns")} for fn in full.get("functions", [])],
                    "events": [{k: ev.get(k) for k in ("name", "type")} for ev in full.get("events", [])]}
            index["schema"] = put(slim)
            break
    save("index.json", index)

    # Proof: none of the replaced values is left anywhere in what was written.
    needles = safe + big_numbers
    check = (re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(s) for s in sorted(needles, key=len, reverse=True))
                        + r")(?![A-Za-z0-9])") if needles else None)
    leaks = 0
    for path in sorted(set(written)):
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as f:
                text = f.read()
        else:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        found = len(check.findall(text)) if check else 0
        found += len(JWT.findall(text))
        if found:
            leaks += found
            print(f"LEAK: {found} personal value(s) left in {os.path.relpath(path, args.out)}")
    size = sum(os.path.getsize(p) for p in set(written))
    print(f"{len(set(written))} files, {size // 1024} KB; replaced {len(m.strings)} texts and {len(m.numbers)} numbers "
          f"({len(safe)} texts and {len(big_numbers)} numbers also inside other text); leaks found: {leaks}")
    if leaks:
        sys.exit(1)


if __name__ == "__main__":
    main()
