"""Replays a recorded walk on the fake client, the way the recording tools walked the real one.

A recorded run is a timeline of commands (each sent a few write requests, kept in the trace) and of steps (at each
the recorder asked every endpoint in `record.READS`). `Replay` sends the same writes, asks the same reads in the same
order, and gives each back with the real client's answer next to it. Reads have side effects on the real client
(see fakeclient/perks.py), so even reads whose answers are not compared must be sent.
"""

import json
import urllib.parse

from fakeclient import record, recorded

# How many write requests of the trace each command of the walk sent.
WRITES_PER_ACTION = {"bot_update": 2}


class Replay:
    """`request(method, path, body)` must return (status, data) of the client under test."""

    def __init__(self, request, run="run1"):
        self.request = request
        self.run = run
        self.trace = recorded.trace(run)
        self.timeline = recorded.timeline(run)
        self.known = {"championId": 1}
        self.bot_ids = {}  # recorded bot id -> the id the client under test gave its bot
        self._next = 0

    def read_all(self, step=None):
        """Asks every recorded endpoint. Yields (template, path, expected or None, (status, data))."""
        expected = recorded.answers(step, self.run) if step else {}
        for template in record.READS:
            path = record.fill(template, self.known)
            if path is None:
                continue
            status, data = self.request("GET", path, None)
            record.learn(template.split("{")[0].rstrip("/") or path, data, self.known)
            record.learn(path, data, self.known)
            want = None
            if template in expected:
                entry = expected[template]
                want = (entry["status"], recorded.blob(entry["blob"]))
            yield template, path, want, (status, data)

    def _translate(self, text):
        for old, new in self.bot_ids.items():
            text = text.replace(old, new)
        return text

    def writes(self, action):
        """Sends the write requests the walk sent for one command. Yields (recorded entry, (status, data))."""
        count = WRITES_PER_ACTION.get(action.get("type"), 1)
        for _ in range(count):
            entry = self.trace[self._next]
            self._next += 1
            if action.get("type") == "bot_update" and action.get("botUuid") not in self.bot_ids:
                status, lobby = self.request("GET", "/lol-lobby/v2/lobby", None)
                bots = [m["botUuid"] for t in ("customTeam100", "customTeam200")
                        for m in lobby["gameConfig"][t] if m["isBot"]] if status == 200 else []
                if bots:
                    self.bot_ids[action["botUuid"]] = bots[-1]
            path = self._translate(entry["path"])
            body = entry["body"]
            if path == "/lol-perks/v1/currentpage" and entry["method"] == "PUT":
                # The walk made the page current that already was: ids of temporary pages differ per client.
                status, page = self.request("GET", path, None)
                body = page["id"] if status == 200 else body
            elif body is not None:
                body = json.loads(self._translate(json.dumps(body)))
            yield entry, self.request(entry["method"], path, body)

    def walk(self):
        """Yields ("action", action dict, [(recorded entry, answer)]) and ("step", step name, read_all generator)."""
        for item in self.timeline:
            if "action" in item:
                yield "action", item["action"], list(self.writes(item["action"]))
            else:
                yield "step", item["step"], self.read_all(item["step"])


def segment_events(run="run2", tail=0.9):
    """The recorded events of a run by what caused them: [(kind, name or action, [events])] in timeline order.

    An event belongs to the command whose answer was logged right after it (commands are logged when they return),
    or to the command logged up to `tail` seconds before it (the client keeps announcing for a moment). Events
    during a step (while the recorder was reading) belong to that step: they are side effects of reads."""
    timeline = recorded.timeline(run)
    events = recorded.events(run)
    out = [("action" if "action" in item else "step", item.get("action") or item["step"], []) for item in timeline]
    times = [item["t"] for item in timeline]
    for e in events:
        after = next((i for i, t in enumerate(times) if t >= e["t"]), None)
        before = None if after == 0 else (len(times) - 1 if after is None else after - 1)
        if before is not None and "action" in timeline[before] and e["t"] - times[before] <= tail:
            out[before][2].append(e)
        elif after is not None:
            out[after][2].append(e)
        else:
            out[before][2].append(e)
    return out


def quote_path(path):
    return urllib.parse.quote(path, safe="/:@-._~!$&'()*+,;=%?[]")
