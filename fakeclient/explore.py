"""Walks a real League client through the commands the desktop app sends and records everything.

    python -m fakeclient.explore --out <folder> --yes-change-the-client

This CHANGES the signed-in account's client for a moment: it opens and leaves lobbies, opens custom games with a
bot, enters and cancels their champion select, and creates and deletes one rune page. It never starts a queue,
never answers a ready check, never locks or hovers a champion, never sends a chat message or an invitation. Use it
on a test account, or on an account whose owner asked for it.

Learned the hard way on 2026-12-24: in a custom game, `cancel-champ-select` answers 204 and the client goes back
to the main menu, but the game is NOT cancelled. The client keeps a search in state "Found" (queue 3100), the
champion select runs on unseen, and when its timer ends a hovered champion is locked and the game starts. So this
walk never hovers, and after leaving a champion select it deletes that search and waits until it is gone.

It imports the desktop's own `server` module and sends each command through `server.do_action`, so the requests
are exactly the ones the app makes. For every step it stores:
- the write requests and the client's answers (`trace.jsonl`),
- what the client answers on every read endpoint afterwards (`fakeclient.record`, one folder per step),
- the state the desktop builds for the phone (`state.json` in that folder),
- the client's events for the whole walk (`events.jsonl`).

The recordings contain the player's names, ids and friends: keep them out of git and run `fakeclient.sanitize`.
"""

import argparse
import json
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--yes-change-the-client", action="store_true", required=True)
    ap.add_argument("--only", default="", help="comma separated tour parts: queues,custom,runes")
    args = ap.parse_args(argv)

    os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp(prefix="fakeclient-explore-"))
    os.environ["KUMANDA_TELEMETRY"] = "off"
    import kumanda_lcu_events
    import server
    from fakeclient import record

    found = record.find_client()
    if not found:
        raise SystemExit("The League client is not running.")
    raw = os.path.join(args.out, "raw")
    os.makedirs(raw, exist_ok=True)
    trace = open(os.path.join(raw, "trace.jsonl"), "a", encoding="utf-8")
    steps = open(os.path.join(raw, "steps.jsonl"), "a", encoding="utf-8")
    lock = threading.Lock()

    events = open(os.path.join(raw, "events.jsonl"), "a", encoding="utf-8")

    def on_event(uri, event_type, data):
        with lock:
            events.write(json.dumps({"t": round(time.time(), 3), "uri": uri, "eventType": event_type, "data": data},
                                    ensure_ascii=False) + "\n")
    stream = kumanda_lcu_events.EventStream(lambda: found, on_event)
    threading.Thread(target=stream.run, daemon=True).start()

    original = server.lcu.request

    def traced(method, path, body=None, **kw):
        result = original(method, path, body, **kw)
        if method != "GET":
            status, data = result
            with lock:
                trace.write(json.dumps({"t": round(time.time(), 3), "method": method, "path": path, "body": body,
                                        "status": status, "answer": data}, ensure_ascii=False, default=str) + "\n")
                trace.flush()
        return result
    server.lcu.request = traced

    counter = [0]

    def snap(label):
        counter[0] += 1
        name = f"{counter[0]:02d}-{label}"
        record.record(args.out, name)
        try:
            state = server.build_state()
        except Exception as e:  # noqa: BLE001 - the walk goes on, the failure is the finding
            state = {"error": repr(e)}
        with open(os.path.join(raw, name, "state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1, default=str)
        phase = state.get("phase") if isinstance(state, dict) else None
        with lock:
            steps.write(json.dumps({"t": round(time.time(), 3), "step": name, "phase": phase}) + "\n")
            steps.flush()
        print(f"  recorded {name} (phase {phase})", flush=True)

    def act(label, action, wait=1.2):
        """One phone command through the desktop's own code; the answer is printed without names."""
        try:
            status, data = server.do_action(action)
        except Exception as e:  # noqa: BLE001
            status, data = "EXC", repr(e)
        code = data.get("code") or data.get("errorCode") or data.get("message") if isinstance(data, dict) else ""
        print(f"{label}: {action.get('type')} -> {status} {str(code)[:80]}", flush=True)
        with lock:
            steps.write(json.dumps({"t": round(time.time(), 3), "action": action, "status": status}, default=str) + "\n")
        time.sleep(wait)
        return status, data

    def phase():
        return server.lcu.get("/lol-gameflow/v1/gameflow-phase")

    def leave():
        """Back to the main menu, whatever it takes: a champion select must never run into its timer."""
        if phase() == "ChampSelect":
            act("leave", {"type": "quit_champselect"}, wait=2.5)
        if phase() == "ChampSelect":
            server.lcu.request("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select")
            time.sleep(2.0)
        if phase() == "ChampSelect":
            server.lcu.request("DELETE", "/lol-lobby/v2/lobby")
            time.sleep(2.0)
        if phase() in ("Lobby", "Matchmaking"):
            act("leave", {"type": "leave_lobby"}, wait=1.5)
        # The search a cancelled custom champion select leaves behind (see the module text).
        for _ in range(5):
            if server.lcu.get("/lol-matchmaking/v1/search") is None:
                break
            server.lcu.request("DELETE", "/lol-matchmaking/v1/search")
            time.sleep(1.5)
        else:
            print("WARNING: a matchmaking search is still there", flush=True)
        if phase() not in ("None", None):
            print(f"WARNING: still in phase {phase()}", flush=True)

    only = {x for x in args.only.split(",") if x}
    try:
        snap("start")

        if not only or "queues" in only:
            queues = server.lcu.get("/lol-game-queues/v1/queues") or []
            open_ids = {q["id"] for q in queues if q.get("queueAvailability") == "Available"}
            for qid, name in ((420, "ranked-solo"), (440, "ranked-flex"), (400, "draft"), (480, "swiftplay"),
                              (490, "quickplay"), (450, "aram"), (1700, "arena"), (1090, "tft")):
                if qid not in open_ids:
                    print(f"queue {qid} ({name}) is not available, skipped")
                    continue
                status, _ = act(f"lobby {name}", {"type": "create_lobby", "queueId": qid}, wait=2.0)
                if status not in (200, 201, 204):
                    continue
                snap(f"lobby-{name}")
                if qid in (420, 440, 400):
                    act("roles", {"type": "positions", "first": "MIDDLE", "second": "BOTTOM"}, wait=1.5)
                    snap(f"lobby-{name}-roles")
                    act("roles", {"type": "positions", "first": "FILL", "second": "UNSELECTED"}, wait=1.0)
                leave()
            snap("after-queues")

        if not only or "custom" in only:
            for preset, pick in (("sr", "blind"), ("sr", "draft"), ("sr", "tournament"), ("aram", "blind"),
                                 ("practice", "blind")):
                status, _ = act(f"custom {preset}/{pick}", {"type": "create_custom", "preset": preset,
                                                             "pickType": pick}, wait=2.5)
                if status not in (200, 201, 204):
                    continue
                snap(f"custom-{preset}-{pick}")
                if preset != "practice":
                    bots = server.lcu.get("/lol-lobby/v2/lobby/custom/available-bots") or []
                    champ = bots[0]["id"] if bots else 1
                    act("bot", {"type": "bot_add", "team": "200", "championId": champ, "difficulty": "RSINTRO",
                                "position": "TOP"}, wait=1.5)
                    snap(f"custom-{preset}-{pick}-bot")
                    lobby = server.lcu.get("/lol-lobby/v2/lobby") or {}
                    bot = next((m for m in (lobby.get("gameConfig") or {}).get("customTeam200") or []
                                if m.get("isBot")), None)
                    if bot and len(bots) > 1:
                        act("bot", {"type": "bot_update", "botUuid": bot.get("botUuid"),
                                    "internalName": bot.get("summonerInternalName"), "team": "200",
                                    "championId": bots[1]["id"], "difficulty": "RSBEGINNER", "position": "MIDDLE"},
                            wait=1.5)
                        snap(f"custom-{preset}-{pick}-bot-changed")
                # Champion select: look, hover, and leave well before any timer could lock something in.
                started = time.time()
                status, _ = act("start", {"type": "start_custom"}, wait=3.0)
                if phase() == "ChampSelect":
                    snap(f"champselect-{preset}-{pick}")
                    if time.time() - started < 20:
                        act("spells", {"type": "spells", "spell1": 4, "spell2": 14}, wait=1.0)
                    leave()
                    snap(f"after-champselect-{preset}-{pick}")
                leave()
            snap("after-custom")

        if not only or "runes" in only:
            pages = server.lcu.get("/lol-perks/v1/pages") or []
            current = next((p for p in pages if p.get("current")), None)
            inventory = server.lcu.get("/lol-perks/v1/inventory") or {}
            source = next((p for p in pages if p.get("isValid") and len(p.get("selectedPerkIds") or []) == 9), None)
            if source and inventory.get("canAddCustomPage"):
                status, data = act("rune page", {"type": "save_page", "pageId": "new", "name": "zz fakeclient probe",
                                                 "primaryStyleId": source["primaryStyleId"],
                                                 "subStyleId": source["subStyleId"],
                                                 "selectedPerkIds": source["selectedPerkIds"]}, wait=1.5)
                snap("runes-new-page")
                made = next((p for p in server.lcu.get("/lol-perks/v1/pages") or []
                             if p.get("name") == "zz fakeclient probe"), None)
                if made:
                    act("rune page", {"type": "save_page", "pageId": made["id"], "name": "zz fakeclient probe 2",
                                      "primaryStyleId": source["primaryStyleId"], "subStyleId": source["subStyleId"],
                                      "selectedPerkIds": source["selectedPerkIds"]}, wait=1.2)
                    snap("runes-page-changed")
                    server.lcu.request("DELETE", f"/lol-perks/v1/pages/{made['id']}")
                    time.sleep(1.0)
            else:
                print("no free rune page slot (or no valid page to copy): rune page creation skipped")
            if current:
                act("rune page", {"type": "rune_page", "pageId": current["id"]}, wait=1.0)
            snap("after-runes")
    finally:
        try:
            leave()
        finally:
            time.sleep(1.0)
            stream.stop()
            for f in (trace, steps, events):
                f.close()
    print("done")


if __name__ == "__main__":
    main()
