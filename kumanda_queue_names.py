"""Game mode (queue) names in the phone's language.

The League client only knows the queue names in its own language. When the phone uses another
language, the official translations come from CommunityDragon's copy of the client game data
(`rcp-be-lol-game-data/global/<locale>/v1/queues.json`). Names are fetched once per language in the
background and cached; until they arrive (or if the fetch fails) the client's own names are used.
"""

import json
import threading
import time
import urllib.request

CDRAGON = "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/{}/v1/queues.json"
TTL = 12 * 3600          # refresh once in a while: new events add queues
RETRY_AFTER = 10 * 60    # after a failed fetch
TIMEOUT = 6
MAX_BYTES = 4 * 1024 * 1024

# Language tag (app: "tr", "zh_TW"; web: "tr_TR") -> Riot locale folder
RIOT_LOCALES = {
    "ar": "ar_ae", "cs": "cs_cz", "de": "de_de", "el": "el_gr", "en": "default", "es": "es_es",
    "es_mx": "es_mx", "fr": "fr_fr", "hu": "hu_hu", "id": "id_id", "it": "it_it", "ja": "ja_jp",
    "ko": "ko_kr", "pl": "pl_pl", "pt": "pt_br", "ro": "ro_ro", "ru": "ru_ru", "th": "th_th",
    "tr": "tr_tr", "vi": "vi_vn", "zh": "zh_cn", "zh_tw": "zh_tw",
}
KNOWN = set(RIOT_LOCALES.values()) | {"en_gb", "en_au", "es_ar", "zh_my"}


def riot_locale(tag):
    """'tr', 'tr_TR', 'tr-tr', 'zh_TW', 'en_US' -> Riot folder ('tr_tr', 'zh_tw', 'default'); unknown -> None."""
    if not tag:
        return None
    t = str(tag).strip().replace("-", "_").lower()
    if t in ("en_us", "en"):
        return "default"
    if t in KNOWN:
        return t
    if t in RIOT_LOCALES:
        return RIOT_LOCALES[t]
    lang = t.split("_")[0]
    return RIOT_LOCALES.get(lang)


def parse(data):
    """queues.json (list or {id: queue}) -> {id: name}. Uses the same field order as the server's
    client names (description, then name, then shortName)."""
    items = data.values() if isinstance(data, dict) else data if isinstance(data, list) else []
    names = {}
    for q in items:
        if not isinstance(q, dict):
            continue
        try:
            qid = int(q.get("id"))
        except (TypeError, ValueError):
            continue
        name = q.get("description") or q.get("name") or q.get("shortName")
        if isinstance(name, str) and name.strip():
            names[qid] = name.strip()
    return names


def fetch(locale):
    req = urllib.request.Request(CDRAGON.format(locale), headers={"User-Agent": "LeagueRemote"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return parse(json.loads(r.read(MAX_BYTES + 1)[:MAX_BYTES]))


class QueueNames:
    """Per-locale cache. [fetcher] and [clock] are replaceable in tests."""

    def __init__(self, fetcher=fetch, clock=time.monotonic):
        self._fetch = fetcher
        self._clock = clock
        self._lock = threading.Lock()
        self._names = {}     # locale -> {id: name}
        self._at = {}        # locale -> time of last successful fetch
        self._failed = {}    # locale -> time of last failure
        self._pending = {}   # locale -> Event while a fetch runs

    def _stale(self, locale, now):
        if locale in self._pending:
            return False
        if locale in self._failed and now - self._failed[locale] < RETRY_AFTER:
            return False
        return locale not in self._at or now - self._at[locale] > TTL

    def _run(self, locale, done):
        try:
            names = self._fetch(locale)
            with self._lock:
                if names:
                    self._names[locale] = names
                    self._at[locale] = self._clock()
                    self._failed.pop(locale, None)
                else:
                    self._failed[locale] = self._clock()
        except Exception:  # noqa: BLE001 - offline, blocked, bad JSON: keep the client's names
            with self._lock:
                self._failed[locale] = self._clock()
        finally:
            with self._lock:
                self._pending.pop(locale, None)
            done.set()

    def get(self, locale, wait=0.0):
        """{id: name} for [locale], or None if not (yet) known. Starts a background fetch when needed;
        [wait] seconds: how long to wait for it (0 = never block)."""
        if not locale:
            return None
        with self._lock:
            now = self._clock()
            if self._stale(locale, now):
                done = threading.Event()
                self._pending[locale] = done
                threading.Thread(target=self._run, args=(locale, done), name="kumanda-queue-names",
                                 daemon=True).start()
            done = self._pending.get(locale)
            names = self._names.get(locale)
        if names is None and done is not None and wait > 0:
            done.wait(wait)
            with self._lock:
                names = self._names.get(locale)
        return names
