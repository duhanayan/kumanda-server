#!/usr/bin/env python3
"""End to end: the desktop app as a program, a fake League client beside it, and this script as the phone.

    python scripts/e2e_fake_client.py --app "dist/League Remote/League Remote.exe"     (packaged app)
    python scripts/e2e_fake_client.py --source                                          (python kumanda_desktop.py)

Nothing is patched or imported from the app: it is started like a user starts it, finds the fake client with its
own discovery (process list and lockfile on Windows, process arguments on macOS and Linux), and this script talks
to it only over the phone API on its port. It plays one full game:

    pair -> main menu -> ranked lobby -> roles -> queue -> match found -> accept -> draft champion select
    (ban, pick, lock, spells, rune page) -> loading -> game running -> game over -> play again -> leave

and fails with the step name when the app's state is not what a phone must see. At the end the fake client must
not have been asked for anything it does not know.

The app gets its own empty data folder and port; telemetry, updates, the push relay and start at login are off.
The fake's in-game data service listens on port 2999, the fixed port the app reads (so no real game may run on the
same computer during this script).
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fakeclient.process import FakeProcess  # noqa: E402


class Phone:
    """The phone app's side of the API."""

    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.key = None

    def call(self, method, path, body=None, timeout=20):
        headers = {"Accept": "application/json", "X-Kumanda-Device": "e2e phone", "X-Kumanda-Lang": "en"}
        if self.key:
            headers["X-Key"] = self.key
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw) if raw else None
            except ValueError:
                return e.code, raw.decode("utf-8", "replace")

    def state(self):
        status, body = self.call("GET", "/api/state")
        if status != 200:
            raise AssertionError(f"/api/state answered {status}: {body}")
        return body

    def action(self, type_, **args):
        status, body = self.call("POST", "/api/action", {"type": type_, **args})
        if status != 200 or not (body or {}).get("ok"):
            raise AssertionError(f"command {type_} {args} failed: HTTP {status} {body}")
        return body


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(what, check, timeout=30.0, every=0.25):
    """Returns check()'s first truthy value; fails with `what` and the last value seen."""
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = check()
        except (OSError, AssertionError, urllib.error.URLError) as e:
            last = e
        else:
            if last:
                return last
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout:.0f} s waiting for: {what} (last seen: {str(last)[:300]})")


def start_app(args, port, data_dir, log):
    env = dict(os.environ, KUMANDA_DATA_DIR=data_dir, KUMANDA_TELEMETRY="off", KUMANDA_NO_UPDATE="1",
               KUMANDA_NO_AUTOSTART="1", KUMANDA_PUSH_RELAY="off", PORT=str(port))
    if args.source:
        cmd = [sys.executable, os.path.join(ROOT, "kumanda_desktop.py"), "--background", "--port", str(port)]
    else:
        cmd = [os.path.abspath(args.app), "--background", "--port", str(port)]
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=data_dir)


def play(phone, fake, step):
    def phase(expected, timeout=20.0):
        return wait_for(f"phase {expected}", lambda: (lambda s: s if s.get("phase") == expected else None)(phone.state()),
                        timeout)

    step("hello without a key")
    status, hello = phone.call("GET", "/api/hello")
    assert status == 200 and hello.get("app") == "kumanda", hello
    assert hello.get("version") and hello.get("minAppVersion"), hello

    step("pair like a phone (no phone connected yet: approved at once)")
    status, req = phone.call("POST", "/api/pair-request", {"device": "e2e phone"})
    assert status == 201 and req.get("id"), (status, req)
    answer = wait_for("the pairing answer", lambda: (lambda r: r[1] if r[0] == 200 and r[1].get("status") == "approved"
                                                     else None)(phone.call("GET", f"/api/pair-request?id={req['id']}")))
    phone.key = answer["key"]
    assert phone.key, "no key in the approved pairing answer"

    step("a wrong key is refused")
    good, phone.key = phone.key, "wrong-key"
    status, _ = phone.call("GET", "/api/state")
    assert status == 401, status
    phone.key = good

    step("the app finds the client by itself")
    st = wait_for("connected to the League client", lambda: (lambda s: s if s.get("connected") else None)(phone.state()), 40)
    assert st["phase"] == "None" and st["summoner"]["name"], st
    assert st["serverVersion"] and st["minAppVersion"], st

    step("lists the phone needs")
    for path in ("/api/queues", "/api/champions", "/api/spells", "/api/rune-tree", "/api/game-version", "/api/friends"):
        status, body = phone.call("GET", path)
        assert status == 200 and body, (path, status, str(body)[:120])

    step("ranked lobby and roles")
    phone.action("create_lobby", queueId=420)
    st = phase("Lobby")
    assert st["lobby"]["queueId"] == 420 and st["lobby"]["isLeader"], st["lobby"]
    phone.action("positions", first="MIDDLE", second="BOTTOM")
    wait_for("roles applied", lambda: (lambda lob: lob.get("pos1") == "MIDDLE" and lob.get("pos2") == "BOTTOM")
             (phone.state().get("lobby") or {}))

    step("queue, cancel, queue again")
    phone.action("search_start")
    phase("Matchmaking")
    phone.action("search_cancel")
    phase("Lobby")
    phone.action("search_start")
    phase("Matchmaking")

    step("match found, accept")
    fake.control("POST", "match_found", {})
    st = phase("ReadyCheck")
    assert st["readyCheck"]["response"] == "None", st["readyCheck"]
    phone.action("accept")
    wait_for("accept shown", lambda: phone.state()["readyCheck"]["response"] == "Accepted")
    fake.control("POST", "ready_check_others", {"answer": "accept"})

    step("draft champion select: ban, pick, lock, spells")
    st = phase("ChampSelect")
    cs = st["champSelect"]
    assert cs["hasBans"] and len(cs["myTeam"]) == 5, {k: cs.get(k) for k in ("hasBans", "timerPhase")}
    banned = picked = intent = None
    for _ in range(200):  # turns of ten players; the others act through the fake
        st = phone.state()
        cs = st.get("champSelect")
        if not cs:
            if st.get("phase") != "ChampSelect":
                raise AssertionError(f"champion select ended early: phase {st.get('phase')}, "
                                     f"ban {banned}, pick {picked}, intent {intent}")
            time.sleep(0.1)
            continue
        mine = cs.get("myAction")
        if mine and mine.get("intent"):
            # Planning: nobody's turn yet; a hover tells the team what the player wants. A lock is refused here.
            if not intent:
                intent = cs["allowed"][-1]
                phone.action("hover", actionId=mine["id"], championId=intent)
                wait_for("the intent shown", lambda: phone.state()["champSelect"]["myChampionId"] == intent)
                # End the planning time once. The app's view lags a moment behind the client, so stepping the clock
                # on every look would run the following turns out as well.
                fake.control("POST", "advance", {"seconds": 30})
            time.sleep(0.2)
        elif mine and mine.get("type") == "ban" and not banned:
            banned = next(c for c in cs["allowed"] if c != intent)
            phone.action("hover", actionId=mine["id"], championId=banned)
            phone.action("lock", actionId=mine["id"], championId=banned)
        elif mine and mine.get("type") == "pick" and not picked:
            picked = intent if intent in cs["allowed"] else cs["allowed"][-1]
            phone.action("hover", actionId=mine["id"], championId=picked)
            phone.action("lock", actionId=mine["id"], championId=picked)
            phone.action("spells", spell1=4, spell2=14)
            break
        else:
            fake.control("POST", "champ_select_others_act", {})
            time.sleep(0.1)
    assert banned and picked, f"never got a ban and a pick turn (ban {banned}, pick {picked})"
    cs = wait_for("own pick locked", lambda: (lambda c: c if c and c.get("myChampionId") == picked else None)
                  (phone.state().get("champSelect")))
    assert banned in (cs.get("bans") or []), f"the ban {banned} is not in the ban list {cs.get('bans')}"

    step("rune pages")
    status, runes = phone.call("GET", "/api/runes")
    assert status == 200 and runes.get("pages"), (status, str(runes)[:200])
    if runes.get("recommended"):
        phone.action("apply_runes", index=0, withSpells=False)

    step("everyone locks, the game loads, then really starts")
    fake.control("POST", "champ_select_finish", {})
    st = wait_for("the game phase", lambda: (lambda s: s if s.get("phase") in ("GameStart", "InProgress") else None)
                  (phone.state()), 30)
    fake.control("POST", "game_loaded", {})
    st = wait_for("the running game", lambda: (lambda s: s if s.get("phase") == "InProgress"
                                               and (s.get("game") or {}).get("loaded") else None)(phone.state()), 40)
    assert st["game"].get("gameTime") is not None, st["game"]

    step("game over, play again, leave")
    fake.control("POST", "game_end", {"win": True})
    wait_for("after the game", lambda: (lambda s: s if s.get("phase") in ("WaitingForStats", "PreEndOfGame", "EndOfGame")
                                        else None)(phone.state()), 30)
    wait_for("the end of game screen", lambda: phone.state().get("phase") == "EndOfGame", 30)
    phone.action("play_again")
    phase("Lobby", 30)
    phone.action("leave_lobby")
    phase("None")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--app", help="the packaged app's executable")
    which.add_argument("--source", action="store_true", help="run kumanda_desktop.py with this Python")
    ap.add_argument("--keep", action="store_true", help="keep the data folder and the app log")
    args = ap.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="league-remote-e2e-")
    data_dir = os.path.join(tmp, "data")
    os.makedirs(data_dir)
    log_path = os.path.join(tmp, "app.log")
    port = free_port()
    steps = []

    def step(name):
        steps.append(name)
        print(f"[{len(steps):2d}] {name}", flush=True)

    app = None
    ok = False
    fake = FakeProcess(mode="real", rate=1.0, live=True, extra_args=["--live-port=2999"])
    try:
        fake.start()
        print(f"fake client: port {fake.port}, in-game service port {fake.live_port}", flush=True)
        with open(log_path, "w", encoding="utf-8") as log:
            app = start_app(args, port, data_dir, log)
            phone = Phone(port)
            wait_for("the app's phone API", lambda: phone.call("GET", "/api/hello")[0] == 200, 60)
            play(phone, fake, step)

            fake_state = fake.control("GET", "state")
            unknown = fake.control("GET", "unknown")
            if unknown:
                raise AssertionError(f"the app asked the client for things the fake does not know: {unknown}")
            print(f"fake client saw {len(fake.control('GET', 'requests'))} requests, none unknown; "
                  f"event listeners: {fake_state.get('listeners')}", flush=True)

            step("the client closes: the app says so; it opens again: the app finds it")
            fake.stop()
            wait_for("the app noticing the closed client", lambda: phone.state().get("connected") is False, 40)
            fake = FakeProcess(mode="real", rate=1.0, live=True, extra_args=["--live-port=2999"])
            fake.start()
            wait_for("the app finding the reopened client", lambda: phone.state().get("connected") is True, 60)
            ok = True
            print(f"OK: {len(steps)} steps", flush=True)
    except AssertionError as e:
        print(f"FAILED at step {len(steps)} ({steps[-1] if steps else 'start'}): {e}", flush=True)
    finally:
        try:
            fake.stop()
        except Exception:  # noqa: BLE001
            pass
        if app is not None:
            app.terminate()
            try:
                app.wait(timeout=15)
            except subprocess.TimeoutExpired:
                app.kill()
        if not ok or args.keep:
            try:
                with open(log_path, encoding="utf-8", errors="replace") as f:
                    tail = f.read()[-4000:]
                print("---- app output (last lines) ----\n" + tail, flush=True)
            except OSError:
                pass
            print(f"data folder kept: {tmp}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
