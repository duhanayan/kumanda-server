"""The control API of the fake client: `/__fake/...` on the client's own port (same password).

    GET  /__fake/state                 the whole world (World.state)
    GET  /__fake/requests              requests received, in order: [{method, path, status, known}]
    GET  /__fake/unknown               requests no route knew: ["GET /path", ...]
    GET  /__fake/events?since=N        events announced after sequence number N
    GET  /__fake/routes                the endpoint table
    POST /__fake/<function>            calls a function of the world with the JSON body as its arguments

The functions are the ones listed in FUNCTIONS: the same ones a test in the same process calls on `fake.world`.
The answer is `{"ok": true, "result": ...}` or 400 `{"ok": false, "error": "..."}`. Requests to `/__fake/` are not
part of the request log.
"""

import json
import threading
import urllib.parse

PREFIX = "/__fake/"
# name -> one line for the README
FUNCTIONS = {
    "configure": "settings: mode (real or fixed), rate, timings, others_auto, others_ready, match_found_after, ...",
    "advance": "steps the clock: {seconds}",
    "force_phase": "sets the game flow phase with nothing else changed: {phase}",
    "match_found": "a match is found, now or in {delay} world seconds",
    "ready_check_others": "the other players answer the ready check: {answer: accept or decline}",
    "champ_select_act": "another player hovers or locks: {cell_id, champion_id, lock}",
    "champ_select_others_act": "every other player completes the action waiting for them",
    "champ_select_finish": "locks everyone and starts the game",
    "champ_select_someone_dodges": "another player leaves champion select",
    "champ_select_swap_incoming": "a teammate asks to swap: {kind: trade, order or position, cell_id}",
    "champ_select_swap_answer": "a teammate answers the player's swap request: {field, swap_id, accept}",
    "game_loaded": "the loading screen ends, the match clock starts",
    "game_process_gone": "the game program closed: phase Reconnect",
    "game_end": "the match ends: {win, stats}",
    "set_penalty": "{kind: queue_lockout, low_priority, ranked_restriction, warning, ban or none, seconds, games, ...}",
    "lobby_add_member": "another player joins the lobby: {summoner_id, team}",
    "lobby_remove_member": "{summoner_id}",
    "lobby_member_ready": "{summoner_id, ready}",
    "receive_invitation": "a friend invites the player: {from_summoner_id, queue_id}",
    "receive_message": "a friend writes: {body, from_summoner_id}",
    "set_friend": "a friend's presence: {summoner_id, availability, game_status}",
    "add_fault": "makes requests slow or fail: {pattern, method, delay, status, body, times}",
    "clear_faults": "removes every fault",
    "slow_start": "the next {requests} requests take {seconds} real seconds each",
    "clear_logs": "empties the request log and the unknown list",
}


def handle(fake, method, target, raw_body):
    """(status, payload bytes) for a control request."""
    path, _, qs = target.partition("?")
    name = path[len(PREFIX):].strip("/")
    world = fake.world
    query = {k: v[-1] for k, v in urllib.parse.parse_qs(qs).items()}
    try:
        if method == "GET":
            if name == "state":
                result = {**world.state(), "port": fake.port, "livePort": fake.live_port,
                          "listeners": fake.listener_count()}
            elif name == "requests":
                result = world.request_log()
            elif name == "unknown":
                result = world.unknown_paths()
            elif name == "events":
                result = world.events_since(int(query.get("since") or 0))
            elif name == "routes":
                result = [{"method": m, "path": t, "doc": d, "source": s} for m, t, d, s in world.route_table()]
            else:
                return 404, _json({"ok": False, "error": f"no such control resource: {name}"})
            return 200, _json(result)
        if method != "POST":
            return 405, _json({"ok": False, "error": "use GET or POST"})
        args = json.loads(raw_body) if raw_body else {}
        if not isinstance(args, dict):
            raise ValueError("the body must be a JSON object of arguments")
        if name == "shutdown":
            # Answer first, then stop: the caller is one of the connections that will be closed.
            threading.Timer(0.05, fake.stop).start()
            return 200, _json({"ok": True, "result": None})
        if name == "drop_listeners":
            return 200, _json({"ok": True, "result": fake.drop_listeners()})
        if name not in FUNCTIONS:
            return 404, _json({"ok": False, "error": f"no such function: {name}"})
        return 200, _json({"ok": True, "result": getattr(world, name)(**args)})
    except Exception as e:  # noqa: BLE001 - the caller made the mistake; say what it was
        return 400, _json({"ok": False, "error": f"{type(e).__name__}: {e}"})


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str).encode()
