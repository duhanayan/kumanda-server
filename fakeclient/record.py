"""Records what a real, running League client answers, so the fake client can be checked against it.

    python -m fakeclient.record --out <folder> --label <name> [--events SECONDS]

Reads the client's port and password from its process arguments (never printed), asks every endpoint in READS
and stores each answer as it came in `<folder>/raw/<label>/`. With `--events` it also listens to the client's
event stream for that long and stores the events. Raw recordings hold the signed-in player's names, ids, friends
and chat: keep them out of git. `python -m fakeclient.sanitize` makes the copy that may be committed.

Only GET requests are sent. Nothing in the client is changed.
"""

import argparse
import base64
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Every endpoint the desktop app reads (server.py, kumanda_outcome.py), plus a few it only reaches through a
# prefix. "{name}" parts are filled from earlier answers (see fill()).
READS = [
    "/system/v1/builds",
    "/riotclient/region-locale",
    "/lol-gameflow/v1/gameflow-phase",
    "/lol-gameflow/v1/session",
    "/lol-gameflow/v1/availability",
    "/lol-summoner/v1/current-summoner",
    "/lol-summoner/v1/summoners/{summonerId}",
    "/lol-summoner/v2/summoners/puuid/{puuid}",
    "/lol-summoner/v2/summoners?ids={summonerIds}",
    "/lol-chat/v1/me",
    "/lol-chat/v1/friends",
    "/lol-chat/v1/friend-groups",
    "/lol-chat/v1/friend-requests",
    "/lol-chat/v1/conversations",
    "/lol-chat/v1/conversations/active",
    "/lol-chat/v1/conversations/{conversationId}/messages",
    "/lol-lobby/v2/lobby",
    "/lol-lobby/v2/lobby/invitations",
    "/lol-lobby/v2/lobby/members",
    "/lol-lobby/v2/lobby/matchmaking/search-state",
    "/lol-lobby/v2/lobby/custom/available-bots",
    "/lol-lobby/v2/lobby/members/localMember/position-preferences",
    "/lol-lobby/v1/lobby/members/localMember/player-slots",
    "/lol-lobby/v2/received-invitations",
    "/lol-lobby/v2/eligibility/party",
    "/lol-lobby-team-builder/v1/matchmaking",
    "/lol-lobby-team-builder/champ-select/v1/subset-champion-list",
    "/lol-matchmaking/v1/search",
    "/lol-matchmaking/v1/ready-check",
    "/lol-champ-select/v1/session",
    "/lol-champ-select/v1/skin-carousel-skins",
    "/lol-champ-select/v1/pickable-champion-ids",
    "/lol-champ-select/v1/bannable-champion-ids",
    "/lol-champ-select/v1/disabled-champion-ids",
    "/lol-champ-select/v1/all-grid-champions",
    "/lol-champ-select/v1/current-champion",
    "/lol-champ-select/v1/session/my-selection",
    "/lol-champ-select/v1/session/timer",
    "/lol-champ-select/v1/session/trades",
    "/lol-champ-select/v1/session/champion-swaps",
    "/lol-champ-select/v1/session/pick-order-swaps",
    "/lol-champ-select/v1/session/position-swaps",
    "/lol-champions/v1/owned-champions-minimal",
    "/lol-champion-mastery/v1/{puuid}/champion-mastery",
    "/lol-perks/v1/pages",
    "/lol-perks/v1/currentpage",
    "/lol-perks/v1/inventory",
    "/lol-perks/v1/perks",
    "/lol-perks/v1/styles",
    "/lol-perks/v1/recommended-champion-positions",
    "/lol-perks/v1/recommended-pages/champion/{championId}/position/NONE/map/11",
    "/lol-perks/v1/recommended-pages/champion/{championId}/position/MIDDLE/map/11",
    "/lol-perks/v1/recommended-pages/champion/{championId}/position/NONE/map/12",
    "/lol-perks/v1/quick-play-selections/champion/{championId}/position/MIDDLE",
    "/lol-game-queues/v1/queues",
    "/lol-leaver-buster/v1/notifications",
    "/lol-leaver-buster/v1/ranked-restriction",
    "/lol-player-behavior/v1/ban",
    "/lol-ranked/v1/ranked-stats/{puuid}",
    "/lol-ranked/v1/current-ranked-stats",
    "/lol-match-history/v1/recently-played-summoners",
    "/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex=5",
    "/lol-match-history/v1/games/{gameId}",
    "/lol-end-of-game/v1/eog-stats-block",
    "/lol-pre-end-of-game/v1/currentSequenceEvent",
    "/lol-game-data/assets/v1/champion-summary.json",
    "/lol-game-data/assets/v1/perks.json",
    "/lol-game-data/assets/v1/perkstyles.json",
    "/lol-game-data/assets/v1/summoner-spells.json",
    "/lol-game-data/assets/v1/queues.json",
    "/lol-game-data/assets/v1/maps.json",
]
# Binary files: only the size and type are stored.
BINARY = ["/lol-game-data/assets/v1/champion-icons/{championId}.png",
          "/lol-game-data/assets/v1/profile-icons/{profileIconId}.jpg"]


def find_client():
    """(port, password) of the running client, read like server.py does. None when it is not running."""
    if sys.platform.startswith("win"):
        ps = "Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" | ForEach-Object { $_.CommandLine }"
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=15, errors="replace").stdout
    else:
        out = subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True, timeout=10).stdout
    for line in out.splitlines():
        if "LeagueClientUx" not in line or "--app-port=" not in line or "fakeclient" in line:
            continue
        port = re.search(r"--app-port=\"?(\d+)", line)
        token = re.search(r"--remoting-auth-token=\"?([\w-]+)", line)
        if port and token:
            return int(port.group(1)), token.group(1)
    return None


class Client:
    def __init__(self, port, password):
        self.port, self.password = port, password
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.auth = "Basic " + base64.b64encode(f"riot:{password}".encode()).decode()

    def get(self, path, timeout=30):
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}",
                                     headers={"Authorization": self.auth, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()


def slug(path):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", path.strip("/"))[:150]


def fill(path, known):
    """Replaces {name} parts; None when a needed value is not known yet."""
    for name in re.findall(r"\{(\w+)\}", path):
        if known.get(name) in (None, ""):
            return None
        path = path.replace("{" + name + "}", urllib.parse.quote(str(known[name]), safe=""))
    return path


def learn(path, data, known):
    """Picks ids out of answers so later paths can be filled."""
    if path == "/lol-summoner/v1/current-summoner" and isinstance(data, dict):
        known.update(puuid=data.get("puuid"), summonerId=data.get("summonerId"),
                     profileIconId=data.get("profileIconId"), summonerIds=json.dumps([data.get("summonerId")]))
    elif path == "/lol-chat/v1/conversations" and isinstance(data, list) and data:
        known.setdefault("conversationId", data[0].get("id"))
    elif path.startswith("/lol-match-history/v1/products/lol/") and isinstance(data, dict):
        games = (data.get("games") or {}).get("games") or []
        if games:
            known.setdefault("gameId", games[0].get("gameId"))
    elif path == "/lol-champ-select/v1/session" and isinstance(data, dict):
        me = next((p for p in data.get("myTeam") or [] if p.get("cellId") == data.get("localPlayerCellId")), None)
        if me and me.get("championId"):
            known["championId"] = me["championId"]


def record(out, label, events_seconds=0, help_too=False):
    found = find_client()
    if not found:
        raise SystemExit("The League client is not running.")
    client = Client(*found)
    folder = os.path.join(out, "raw", label)
    os.makedirs(folder, exist_ok=True)
    events, stream = [], None
    if events_seconds:
        import kumanda_lcu_events
        lock = threading.Lock()

        def on_event(uri, event_type, data):
            with lock:
                events.append({"t": round(time.time(), 3), "uri": uri, "eventType": event_type, "data": data})
        stream = kumanda_lcu_events.EventStream(lambda: found, on_event)
        threading.Thread(target=stream.run, daemon=True).start()

    known = {"championId": 1}
    index = []
    for template in READS:
        path = fill(template, known)
        if path is None:
            index.append({"template": template, "skipped": "value not known"})
            continue
        status, ctype, body = client.get(path)
        try:
            data = json.loads(body) if body else None
            ok_json = True
        except ValueError:
            data, ok_json = None, False
        learn(path.split("?")[0] if "{" not in template else template.split("{")[0].rstrip("/") or path, data, known)
        learn(path, data, known)
        name = slug(template)
        with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as f:
            json.dump({"template": template, "status": status, "contentType": ctype,
                       "body": data if ok_json else body.decode("utf-8", "replace")}, f, ensure_ascii=False, indent=1)
        index.append({"template": template, "status": status, "bytes": len(body), "file": name + ".json"})
    for template in BINARY:
        path = fill(template, known)
        if path:
            status, ctype, body = client.get(path)
            index.append({"template": template, "status": status, "bytes": len(body), "contentType": ctype,
                          "magic": body[:8].hex()})
    if help_too:
        for path, name in (("/help?format=Full", "help-full.json"),):
            status, _, body = client.get(path, timeout=120)
            with open(os.path.join(out, "raw", name), "wb") as f:
                f.write(body)
            index.append({"template": path, "status": status, "bytes": len(body), "file": "../" + name})
    if stream:
        time.sleep(events_seconds)
        stream.stop()
        with open(os.path.join(folder, "events.jsonl"), "w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    with open(os.path.join(folder, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1)
    return index, len(events)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, help="folder for the recordings (outside the repository)")
    ap.add_argument("--label", required=True, help="name of this recording, for example the phase: none, lobby")
    ap.add_argument("--events", type=float, default=0, help="also record the event stream for this many seconds")
    ap.add_argument("--help-schema", action="store_true", help="also store the client's full API description")
    args = ap.parse_args(argv)
    index, n_events = record(args.out, args.label, args.events, args.help_schema)
    by = {}
    for row in index:
        by[row.get("status", "skipped")] = by.get(row.get("status", "skipped"), 0) + 1
    print(f"{args.label}: {len(index)} endpoints, by status {by}, {n_events} events")
    for row in index:
        if row.get("status") not in (200, 204, None):
            print(f"  {row.get('status')}  {row['template']}")


if __name__ == "__main__":
    main()
