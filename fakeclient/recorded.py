"""Reads the sanitized recordings of a real League client (see fakeclient.sanitize).

`index.json` lists, for every run and every step of the recording walk, what the real client answered on each
endpoint; the answers themselves are gzip files in `blobs/`, shared between steps when they were identical.
"""

import functools
import gzip
import json
import os

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "recorded")


@functools.lru_cache(maxsize=None)
def index():
    with open(os.path.join(HERE, "index.json"), encoding="utf-8") as f:
        return json.load(f)


@functools.lru_cache(maxsize=512)
def _blob_text(name):
    with gzip.open(os.path.join(HERE, "blobs", name), "rt", encoding="utf-8") as f:
        return f.read()


def blob(name):
    """A fresh copy of one stored answer (callers may change it)."""
    return json.loads(_blob_text(name))


def steps(run="run1"):
    return list(index()["runs"][run]["steps"])


def answers(step, run="run1"):
    """{endpoint template: {"status": int, "blob": name}} for one step."""
    return index()["runs"][run]["steps"][step]


def answer(step, template, run="run1"):
    """(status, body) the real client gave for `template` at `step`."""
    entry = answers(step, run)[template]
    return entry["status"], blob(entry["blob"])


def state(step, run="run1"):
    """What the desktop's own build_state() returned at that step, against the real client."""
    return blob(index()["runs"][run]["states"][step])


def trace(run="run1"):
    """The write requests of the walk with the client's answers, in order."""
    return blob(index()["runs"][run]["trace"])


def events(run="run2"):
    """The client's events during the walk: [{"t", "uri", "eventType", "data"}]."""
    return blob(index()["runs"][run]["events"])


def timeline(run="run1"):
    return blob(index()["runs"][run]["timeline"])


def live(name, run="run1"):
    """An answer of the in-game data service on port 2999 (name as recorded, for example "allgamedata.json")."""
    return blob(index()["runs"][run]["live"][name])


def schema():
    """The client's own API description: {"types", "functions", "events"}."""
    return blob(index()["schema"])
