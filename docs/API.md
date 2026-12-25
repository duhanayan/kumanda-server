# League Remote desktop API

By default the server listens on `http://<computer-ip>:8765`.

## Authentication

Every `/api/*` request carries the access key:

- Header: `X-Key: <key>` (preferred), or
- Query: `?k=<key>` (required for `/icon` and `/asset`, since images are loaded with `<img>`)

Wrong/missing key → `401 {"message": "Wrong access key", "code": "BAD_KEY"}`.
Client closed → `503 {"message": "League client not found", "code": "CLIENT_NOT_FOUND"}`.

(The server's `message` texts are in Turkish; see [Language support](#language-support).)

## Pairing via QR code

The desktop app (and `python3 server.py` in the terminal) shows this address as a QR code:

```
https://leagueremote.com/pair#v=1&hosts=192.168.1.4,10.0.0.12&port=8765&key=C5l36E25&name=DUHAN-PC
```

Desktops before 1.7.3 wrote `https://kumanda.site/pair#...` (phone app 1.6.0 knew only that host). Phone apps 1.7.0 and
later accept both hosts; `kumanda.site` redirects to `leagueremote.com` (the fragment survives the redirect) until that
domain is retired. The parameters are in the fragment (after `#`), so a browser never sends them to the website.
With the phone app installed, the link opens it directly (iOS Universal Link / Android App Link). Without it, the
`/pair` page opens the App Store on an iPhone and shows the download page elsewhere (Android: until the Play Store
listing is public). Phone apps also accept the older form `kumanda://pair?<same parameters>`; app versions
before 1.5.1 only understand that older form.

| Parameter | Meaning |
|---|---|
| `v` | Contract version, `1`. On a major version it doesn't recognize, the app should say "update the app". |
| `hosts` | The computer's local network IPv4 addresses, comma-separated, most likely first: the default route's interface first; loopback, `169.254.*` and virtual adapters (docker, vEthernet/WSL, utun/VPN, VirtualBox/VMware…) are skipped. |
| `port` | Server port (default 8765). |
| `key` | Access key (URL-encoded). |
| `name` | The computer's name (URL-encoded, optional). |

The app tries each address in turn (or in parallel, with a ~2.5 s timeout) with `GET /api/state` + `X-Key`:
`200` or `503 CLIENT_NOT_FOUND` = paired, `401` = old key (QR code was regenerated), none = "are you on the same Wi-Fi?".
It stores the full `hosts` list; when the saved address becomes unreachable, it tries the others once.

**Key rotation:** "Generate new code" on the desktop writes the new key immediately, and the old key gets `401` from that moment;
phones need to scan the QR code again.

### Desktop endpoints (this computer only)

For the desktop window (`/desktop.html`). They **don't require** the access key, but only accept requests that come from
`127.0.0.1`, have a `Host` header of `127.0.0.1`/`localhost` and carry the `X-Kumanda-Desktop: 1` header;
all others get `403 LOCAL_ONLY`. `desktop.*` files also return `404` when requested from the network.

| Endpoint | Returns |
|---|---|
| `GET /api/desktop/info` | `{name, hosts, port, key, pairUrl, qrSvg, webUrl, connected, phase, phones, phone, summoner, pairRequests, pushUi, version, update}`. `version`: the app version (`"1.4.0"`). `update`: `null` when automatic updates are off (running from source, `KUMANDA_NO_UPDATE=1`), otherwise `{state, version, progress, requested}` (`progress`: 0..100 while downloading when the size is known, else `null`; `requested`: the connected phone asked for this update) with `state` one of `idle`, `checking`, `downloading`, `ready` (downloaded, waiting for a good moment), `installing`, `available` (newer version exists but this copy can't replace itself) or `error`. `qrSvg`: inline SVG drawn with segno (`null` if segno is missing). `phone`: the connected phone `{name, web}` or `null` (see "One phone"); `phones`: 0/1 (legacy field). `summoner`: the player signed in to the client `{name, tag, icon}` or `null`. `phase`: `null` if the client is closed. |
| `POST /api/desktop/rotate-key` | Generates a new key; the response is the new `info`. |
| `GET /api/desktop/push` | Notification status: `{configured, via: "relay" \| "key" \| null, depsMissing: [...], keyId, teamId, hasKey, devices: [{id, name, platform, env, events, updatedAt, liveActivity}], lastError: {status, reason, time} \| null, lastOk}`. The private key's contents and device tokens are **not returned**; `id` is the first 12 characters of the token's hash. |
| `POST /api/desktop/push/config` | `{keyId, teamId, p8?}` → new status. `p8`: the text of the .p8 file (≤ 16 KB); if omitted, the saved key is kept and only the IDs change. Errors: `400 PUSH_BAD_IDS / PUSH_BAD_KEY_FILE / PUSH_NEED_KEY_FILE / PUSH_DEPS_MISSING`. |
| `POST /api/desktop/push/clear` | Deletes the key and `apns.json` → new status. |
| `POST /api/desktop/push/test` | Sends `PUSH_TEST` to all devices and waits ≤ 15 s for the results: `{results: [{id, name, ok, status, reason, removed?}], status}`. Errors: `400 PUSH_NOT_CONFIGURED / PUSH_DEPS_MISSING / PUSH_NO_DEVICES`. |
| `POST /api/desktop/push/remove-device` | `{id}` → deletes the device → new status. |
| `GET /api/desktop/telemetry` | `{errors, perf, active, queued, sent}`: the Diagnostics switches (see "Telemetry"). `active`: a report server is configured (the section is hidden otherwise). |
| `POST /api/desktop/telemetry` | `{errors?: bool, perf?: bool}` → new status. Turning both off deletes the install id and the queue. |

## Notifications (iPhone, APNs)

Contract v1. Notifications for four events, even while the phone is locked: **match found**, **ban turn**, **pick turn**, **game start**.
The server sends notifications to iPhone via APNs; the Android app doesn't use server notifications and applies the same
detection rules over `/api/state` in its own background service.

### Events

The server's autopilot loop (once a second; also while autopilot is off, if there is a device to notify and an APNs
key) reads the client and derives events from the same snapshot before autopilot acts:

| event | when | dedupe key (`dedupe`) |
|---|---|---|
| `ready_check` | Phase became `ReadyCheck` and my `playerResponse` is `None` | Time the phase was entered (epoch s) |
| `ban_turn` | In champion select my `ban` action is `isInProgress` and not completed; the timer is **not** `PLANNING` (the hover phase doesn't count) | Action `id` |
| `pick_turn` | Same for `pick` | Action `id` |
| `game_start` | The match clock starts after `Matchmaking` / `ReadyCheck` / `ChampSelect` (the client enters `InProgress` on the loading screen; the desktop waits for the game's live data service to report the match running, at most 5 minutes) (not on reconnecting, nor when the desktop starts mid-game) | Transition time |

No second notification is sent for the same dedupe key. Because action IDs restart (from 0) in every champion select,
the seen set is reset when the select session changes or champion select is left.
If autopilot will handle the event itself (match accept on / preset ban / preset pick), the notification is still
sent, but with the `*_AUTO` body.

Each event plays a sound bundled in the iPhone app: `ready_check` and `push_test` → `kumanda_match.caf`,
`ban_turn` → `kumanda_ban.caf`, `pick_turn` → `kumanda_pick.caf` (`aps.sound`; also sent to the push relay as
`sound`). An app without these files plays the default sound. `game_start` plays the default sound.

### Registration (requires `X-Key`)

```jsonc
// POST /api/push/register
{"platform": "ios", "token": "<hex device token>", "env": "sandbox" | "production",
 "bundleId": "com.duhanayan.kumanda", "name": "<device name>",
 "events": {"ready_check": true, "ban_turn": true, "pick_turn": true},
 "liveActivity": true, "activityToken": "<hex>", "activityStartToken": "<hex>"}
// → {"ok": true, "configured": bool}       configured = notifications can be sent (push relay or a local APNs key)
```

- `liveActivity` (default `true`): the phone wants the Live Activity (Lock Screen / Dynamic Island).
- `loadingPhase` (default `false`): the app knows the activity phase `loading` (loading screen). Only such phones get
  it; for the others the last champion select state stays until `started`.
  `activityToken`: push token of the Live Activity that is running now (update/end); `activityStartToken`:
  push-to-start token (iOS 17.2+), used once per queue to start the activity when the app isn't running.
  Both optional, 32–200 hex characters; omitted or empty clears them. The phone re-registers when either changes.

- If the same token registers again, the registration is updated (name, environment, event preferences). At most 20 devices; beyond that the oldest is dropped.
- Missing fields: `env` → `production`, `bundleId` → `com.duhanayan.kumanda`, an event not in `events` → `true`,
  except `game_start` → `false` (apps that don't send it don't have its text).
- Without notification permission the iOS app (after 1.6.0) still registers, with every event `false`: Live Activities
  don't need notification permission, so such a phone gets only the Live Activity (start, updates, end), never an alert.
- Invalid body: `400 {"code": "PUSH_INVALID_REGISTRATION", "params": {"field": "platform"|"token"|"env"|"bundleId"|"events"|"body"}}`.
  `platform` is `ios` or `android`; an iOS `token` is 64–512 hexadecimal characters.

#### Android (FCM)

```jsonc
// POST /api/push/register
{"platform": "android", "token": "<FCM registration token>", "bundleId": "com.duhanayan.kumanda",
 "name": "<device name>", "events": {...}, "appState": "foreground", "liveActivity": true}
```

- `token`: the Firebase Cloud Messaging registration token, 100–4096 characters of `A-Z a-z 0-9 _ : -`, case
  sensitive (never lowercased; presence and unregister use it as sent). `env` is always `production`;
  `activityToken` / `activityStartToken` are ignored.
- Android phones are reached only through the push relay (FCM credentials live there); a local APNs key doesn't help.
  `configured` in the reply is `true` only when the relay is on.
- Delivery rules are the same as on iOS. `liveActivity: true` means the app's ongoing notification (the Android
  counterpart of the Live Activity, an Android 16 "Live Update" where available): the desktop sends `update`s to the
  device token itself (no push-to-start step) and an `end` only to a device that got an update in that queue.
- `410` / `400 BadDeviceToken` from the relay (FCM `UNREGISTERED` / invalid token) remove the device, also for
  activity updates (on Android the device token is the activity token).
- `POST /api/push/presence` `{"token": "...", "appState": "foreground" | "background" | "closed", "liveActivity": bool?}`
  → `{"ok": true}`; `404 PUSH_NOT_REGISTERED` if the token isn't registered (register again), `400`
  (`field: appState`) for a missing or unknown state. `state` is accepted as an alias of `appState`. The phone sends it when it comes to the foreground, goes to the background or closes;
  `register` also accepts `appState`. `liveActivity` is iOS' "Live Activities" setting for the app.

  What a device gets depends on that state:

  | app | sent |
  |---|---|
  | foreground | nothing (the app shows it itself) |
  | background, Live Activity on (and an activity or push-to-start token) | only the Live Activity (Dynamic Island / Lock Screen) |
  | background, Live Activity off | only the alert notification |
  | closed, or in the background for more than 6 hours | nothing |
  | never reported an `appState` (legacy app, 1.6.0 and older) | as before: the alert, plus the Live Activity if it is on and has a token |

  iOS doesn't tell an app when the user swipes it away while it is suspended, so "background" expires after
  6 hours (`PRESENCE_LEASE`); the app reports again every time it comes to the foreground. Once a device has
  reported a state, re-registering without `appState` keeps the last reported state. Live Activity `end` is always sent so no stale activity stays on screen.
  `POST /api/push/test` (desktop) ignores these rules.
- `POST /api/push/unregister` `{"token": "..."}` → `{"ok": true}` (even if there is no registration).
- `GET /api/push/status` → `{"configured": bool, "devices": [{"name", "platform", "events"}]}` (no tokens returned).

Registrations are stored in `push_devices.json` (0600) in the data folder. If APNs returns `410` or `400 BadDeviceToken`, the device is removed.

### Push relay (default)

Without a local APNs key, notifications go through the League Remote push relay (`relay/main.ts`, a Cloudflare Worker), so the
developer's APNs key never ships to users' computers. The relay is stateless: it stores and logs nothing and
builds every payload itself from a fixed vocabulary (the localization keys and Live Activity phases below), so it
can't be used to push arbitrary text. Address: `KUMANDA_PUSH_RELAY` (default `https://push.leagueremote.com`;
`off` disables it, only `https://` or `http://localhost` are accepted). Plain HTTPS via `urllib`: no extra packages.

- `POST /v1/notify` `{token, env, event, auto, seconds?, host, dedupe}` → APNs alert (same payload as below).
- `POST /v1/activity` `{token, env, event: "start"|"update"|"end", state, host}` → Live Activity push.
- Both with `"platform": "android"` (no `env`, no `sound`) → a data-only FCM HTTP v1 message instead
  (`relay/fcm.ts`): `{k: "1", type: "notify"|"activity", event, ...}` with string values only; the app builds the
  text from its own resources. Priority `HIGH` for alerts, ends and alerted updates, `NORMAL` for silent updates.
  `503 {"error": "fcm-unconfigured"}` until the relay has `FCM_SERVICE_ACCOUNT`.
- Reply: `200 {status: 200}` or `502 {status, reason}` with APNs' status (`410` → token dropped), `400` bad field,
  `429` rate limit (40/min per token, 300/min per IP).

See `relay/README.md` for deployment.

### Live Activity

While a device has an activity token, the autopilot loop (1 s) turns each client snapshot into the activity's
content state (`kumanda_live_activity.py`) and sends it only when something visible changes:

```jsonc
{"phase": "queue" | "found" | "accepted" | "ban" | "pick" | "waiting" | "locked" | "finalizing" | "loading" | "started",
 "since": 1765000000,      // epoch s: when the queue started (stopwatch)
 "deadline": 1765000030,   // epoch s, optional: end of the accept timer / champ-select timer
 "queue": "Ranked Solo/Duo", "champion": "Ahri", "auto": false}
```

Game start ends the activity with `phase: "started"`: a phone in the background first gets an update with an alert
(`PUSH_GAME_START_*`, default sound; an end event can't carry an alert), then, 3 s later so that the alert stays readable in the Dynamic Island, `event: end` dismissed after 60 s. A phone
in the foreground gets only the end (the app shows it itself); an app that never reported its state (1.6.0) doesn't
know `started` and gets the end with the last content. Lobby or the client closing ends the activity with the last
content (`event: end`, dismissed after 30 s). Topic
`<bundleId>.push-type.liveactivity`, `apns-push-type: liveactivity`, priority 10 for start/end, for an update that alerts and for an update that shows another phase than the one before (the relay request carries `urgent: true` for it); priority 5 only for an update inside the same phase (a moved timer).
Only the player's own turn, own champion and timers the client already shows are included.

### APNs key (optional, developers)

Token-based authentication: `AuthKey_<KEYID>.p8` (P-256) downloaded from App Store Connect → Users and Access →
Integrations → Keys, plus the Key ID and Team ID. The data folder holds `apns.json` `{"keyId", "teamId", "keyPath"}`
and a 0600 copy of the key, `apns_key.p8`. To set it up:

- Desktop window → **Notifications**: choose the .p8 file, enter the Key ID / Team ID, **Save**; **Send test notification**.
- Windowless: `python3 server.py --apns-key ~/Downloads/AuthKey_ABC123DEFG.p8 --apns-key-id ABC123DEFG --apns-team-id DEF123GHIJ`
  (saves and starts the server; if no key is given, the saved key is kept and only the IDs change).

The same key is valid in both environments; the device's registered `env` decides which server
(`api.sandbox.push.apple.com` / `api.push.apple.com`) is used. The JWT (ES256, `{alg, kid}` / `{iss, iat}`) is cached for 45 min.
Dependencies are `httpx[http2]` and `cryptography`; if they aren't installed, the server still starts and uses the relay.

### Notification sent

```json
{"aps": {"alert": {"title-loc-key": "PUSH_READY_CHECK_TITLE", "loc-key": "PUSH_READY_CHECK_BODY", "loc-args": []},
         "sound": "kumanda_match.caf", "category": "READY_CHECK", "interruption-level": "time-sensitive", "thread-id": "kumanda"},
 "kumanda": {"event": "ready_check", "host": "192.168.1.4:8765"}}
```

Headers: `apns-push-type: alert`, `apns-priority: 10`, `apns-topic: <bundleId>`,
`apns-collapse-id: <event>-<dedupe>`, `apns-expiration`: now + 15 s for `ready_check`, and for turn events
now + the remaining time (at least 10 s). `kumanda.host`: the first local network address and port at which the phone can reach the server.
Sending happens in the background on a single thread with a queue (it doesn't block the loop; 5 s connect and 10 s request
timeouts). On `429/500/503` and network errors it retries once; on `403 ExpiredProviderToken` it refreshes the JWT and retries
once; other `403`s (e.g. `InvalidProviderToken`: Key ID / Team ID / key mismatch) are logged and show up as `lastError`
in the desktop status.

| event | `title-loc-key` | `loc-key` | `loc-args` | `category` |
|---|---|---|---|---|
| `ready_check` | `PUSH_READY_CHECK_TITLE` | `PUSH_READY_CHECK_BODY` / `PUSH_READY_CHECK_BODY_AUTO` | `[]` | `READY_CHECK` (actions `ACCEPT`, `DECLINE`) |
| `ban_turn` | `PUSH_BAN_TURN_TITLE` | `PUSH_BAN_TURN_BODY` / `PUSH_BAN_TURN_BODY_AUTO` | `["<seconds left>"]` / `[]` | `TURN` |
| `pick_turn` | `PUSH_PICK_TURN_TITLE` | `PUSH_PICK_TURN_BODY` / `PUSH_PICK_TURN_BODY_AUTO` | `["<seconds left>"]` / `[]` | `TURN` |
| `push_test` | `PUSH_TEST_TITLE` | `PUSH_TEST_BODY` | `[]` | none (`interruption-level: active`) |
| `game_start` | `PUSH_GAME_START_TITLE` | `PUSH_GAME_START_BODY` | `[]` | none (`interruption-level: active`) |

Full list of localization keys (in the iOS app's `Localizable.strings`, in 22 languages):
`PUSH_READY_CHECK_TITLE`, `PUSH_READY_CHECK_BODY`, `PUSH_READY_CHECK_BODY_AUTO`, `PUSH_BAN_TURN_TITLE`,
`PUSH_BAN_TURN_BODY`, `PUSH_BAN_TURN_BODY_AUTO`, `PUSH_PICK_TURN_TITLE`, `PUSH_PICK_TURN_BODY`,
`PUSH_PICK_TURN_BODY_AUTO`, `PUSH_TEST_TITLE`, `PUSH_TEST_BODY`.

## Language support

Texts generated by the server (errors, mode groups, analysis tags, autopilot
logs…) are in Turkish and **stay as they are** for backward compatibility. Each one comes with
a language-independent **code** (and `params` where needed); the client translates the code into
its own language and falls back to the Turkish text for codes it doesn't recognize. Names that come from the
client (LCU) (queue names, champion, spell, rune and skin names) are already in the client's language and carry no code.
`/api/state` → `locale` gives the client's language (e.g. `"tr_TR"`). Code tables: [Codes](#codes).

## Read endpoints (GET)

| Endpoint | Returns |
|---|---|
| `/api/state` | The current state that drives the app's entire screen (below). Held until it changes when the app sends `since` (see Held state requests); otherwise polled. |
| `/api/game-version` | The connected League client's version: `{version}` (e.g. `"15.24.712.1234"`, empty if the client did not say). The app refreshes its stored game images when it changes. |
| `/api/queues` | Playable modes: `[{id?, custom?, name, nameCode?, group, groupCode}]`. If `custom` is present (`sr`, `aram`, `practice`), the mode is created with `create_custom`; these have a `nameCode` (server-generated name) and `pickTypes` (pick types to choose from when creating; empty = not asked). `groupCode`: `ranked normal aram arena tft bots custom`. |
| `/api/champions` | `[{id, name, positions: ["TOP"…]}]` (sorted by name). |
| `/api/spells` | Spells selectable in the current mode: `[{id, name, icon}]` (`icon` → `/asset`). `?mode=CLASSIC` lists another mode's spells instead (Auto mode uses Summoner's Rift spells whatever mode the client is on). |
| `/api/runes` | `{pages: [...], canAdd, recommended: [...]}` (in champion select). `?champion=<id>&position=<TOP…>` gives the recommendations for that champion and role on Summoner's Rift instead (Swiftplay slots, Auto mode), also outside champion select. |
| `/api/rune-tree` | Trees for the rune editor: `[{id, name, icon, allowedSubStyles, slots: [{type, perks: [{id,name,icon,desc}]}]}]`. |
| `/api/skins` | Owned skins of the locked-in champion: `{skins: [{id,name,tile,chromas:[{id,name,color,preview}]}], lockedCount}`. |
| `/api/analysis` | Pre-game analysis: `{status: "idle"|"loading"|"ready"|"nodata"|"unsupported", done, total, data: {teams: [...]}}`. `unsupported`: Teamfight Tactics game (no player analysis). `?test=<gameId>` tries it with a past match (only with `KUMANDA_DEV=1`; otherwise ignored). Player: `rank: {queue, queueCode: "solo"|"flex", tier, division, lp}`, `tags: [{text, kind: "good"|"bad"|"info", code, params}]`, `icon` (profile icon; `0` for bots and when unknown). `data` is also sent while `loading`: finished players are filled in, players still being analyzed have only basic info and `pending: true` (team `avgRank` only when `ready`). |
| `/api/friends` | Friends (online first). |
| `/api/changes` | Which social lists changed (see Change feed for the social lists). |
| `/api/conversations` | Chats (group chats first): `[{id, type, group, name, nameCode, tag, icon, unread, last}]`. `nameCode` only in group chats. `icon`: the other person's profile icon in one-on-one chats (`0` in group chats and when unknown). |
| `/api/messages?id=<chat>` | Last 100 messages `[{id, body, time, mine, system, from, fromIcon, notice}]`. `fromIcon`: the sender's profile icon on other people's chat messages (`0` on your own messages, on notices and when not found). `system` = a notice to show centered; recognized notices have `notice: {code, name}` (otherwise `null`). |
| `/api/recent-players` | Recently played with (for invites): `[{summonerId, name, tag, championId, icon, time}]`. `icon` is the profile icon (`0` if not found). |
| `/api/bots` | Bots that can be added in a custom game `[{id, difficulties}]`. |
| `/api/autopilot` | `{settings, events: [{time, text, code, params}], pages: [{id, name, keystone, secondary}]}` (`keystone` / `secondary`: rune icons). |
| `/icon/<championId>` | Champion icon (PNG). |
| `/asset?p=/lol-game-data/assets/...` | The client's game images (spells, runes, profile icons, skins). Only this prefix is accepted. |

**Profile icons.** The `icon` / `fromIcon` fields are profile icon IDs; the image is at
`/asset?p=/lol-game-data/assets/v1/profile-icons/<id>.jpg`. `0` (or a negative value,
as in the friend list) means "unknown": the client should show initials.
These fields were added later; older servers don't send them, and clients should treat
them as `0` if missing. The server looks up name/icon info from the client by puuid or summonerId
with caching (15 min; not-found entries aren't asked again for 1 min), and uses a single
batch request for recent players.
| `/api/pair-info` | Pairing info: `{"v": 1, "name": "DUHAN-PC", "hosts": ["192.168.1.4", "10.0.0.12"], "port": 8765}`. Works even while the client is closed. The app uses it after connecting to refresh the address list (see [Pairing via QR code](#pairing-via-qr-code)). |

### Held state requests

`GET /api/state?since=<rev>&wait=<seconds>` waits until the state differs from `<rev>` and then answers at once;
after `wait` seconds (capped at 6) it answers the unchanged state. Changes in self-ticking fields (`timeInQueue`,
`timeLeft`, `timer`, `gameTime`, `loadingSeconds`) alone do not end the wait: the app counts them down locally.

- The desktop holds requests only while it listens to the League client's event stream (`live: true`). Then the app
  sends the next request right away, with the `rev` it just got. Changes reach the phone within ~0.1 s; an unchanged
  screen costs one request per 6 s.
- When `live` is false (client closed, stream down) the desktop answers at once and the app polls on its own interval.
- Old desktops ignore `since` / `wait` and send no `rev`: the app polls them as before. Old apps never send `since`.
- The event stream only wakes waiting requests; the state is always read from the client over HTTP, as before.

### Change feed for the social lists

`GET /api/changes?topics=friends,chat&since=<token>&wait=<seconds>` answers
`{"token": "...", "changed": ["chat"], "live": true}`: which of the topics changed since `<token>`. While the event
stream is up it waits until one of them changes (at most 6 s). An empty or unknown token (for example from before a
restart) reports every topic as changed. The app reloads only the lists that changed, so a new message or a friend
coming online shows at once, and while `live` is true its own list timers slow down to 15 s. `live: false`: answered
at once, the app keeps its 2.5 s timers. Old desktops answer 404 and the app polls as before. Commands from the phone
do not mark a list as changed, except `send_message`, which marks `chat`; refused requests (wrong key, another phone)
wake nothing.

### Desktop window

`GET /api/desktop/info?since=<rev>&wait=<seconds>` (local window only) waits the same way until the window's data
changes (pair request, phone connected, League client found, phase), at most 6 s. It answers with `rev`. It holds even
without the event stream, because pair requests and phone changes come as requests to this server.

### Background loops

With the event stream up, the auto mode / notification loop runs when the client reports a change, and at least every
1 s in ready check and champion select (timed picks, Live Activity) and every 5 s otherwise; the analysis loop runs on
a change and at least every 2 s in champion select or until the match analysis has started, every 10 s otherwise. Without the stream both run on
their old fixed intervals (1 s and 2 s). While the League client is closed and nobody is looking (no phone request, the
window hidden), the auto mode / notification loop checks for the client every 30 s (auto accept or auto mode on) or
60 s (notifications only), and the keep-awake check every 60 s instead of 20 s; they wake at once when the phone or
the window starts asking. Keep-awake also runs at once on a game phase event.

### `/api/state`

```jsonc
{
  "connected": true,                 // if false, only serverName, serverVersion and launch (see Launching) are present;
                                     // also when the client closes while the state is being read (never a 503)
  "serverName": "DUHAN-PC",          // the computer's name (in the app: "Connected: DUHAN-PC"); always present
  "serverVersion": "1.4.0",          // League Remote desktop version ("" when unknown); always present
  "minAppVersion": "1.6.0",          // oldest phone app this desktop works with (see Version handshake); always present
  "testComputer": true,              // only on a developer's own computer (an empty file `test-computer` in the data
                                     // folder): the phone leaves itself out of the usage statistics; otherwise absent
  "desktopUpdate": {"state": "idle", "version": null},   // self-update state (see Version handshake); always present
  "rev": "3f9a1c0b7d2e",             // fingerprint of this state (see Held state requests); always present
  "live": true,                      // the desktop listens to the client's event stream: the next request may be held
  "phase": "Lobby",                  // None | Lobby | Matchmaking | ReadyCheck | ChampSelect |
                                     // GameStart | InProgress | Reconnect | PreEndOfGame | WaitingForStats | EndOfGame
  "locale": "tr_TR",                 // the client's language (/riotclient/region-locale), null if unknown
  "summoner": {"name": "…", "tag": "EUW", "icon": 3501},   // icon: profile icon (0 if unknown)
  "social": {"unread": 0, "invites": [{"id", "from", "fromId", "fromCode",   // fromCode: "unknown_friend" | null
                                       "fromIcon",                         // inviter's profile icon (0 if unknown)
                                       "queue", "queueNameCode", "queueNameParams"}]},
  "autopilot": {"enabled": false, "last": {"time", "text", "code", "params"} | null,
                "firstPicks": {"MIDDLE": 103, ...}},   // each role's first pick (lobby strip)

  "lobby": {                         // in Lobby/Matchmaking/ReadyCheck
    "queueId": 420, "queueName": "Ranked Solo/Duo", "isCustom": false,
    "queueNameCode": null,           // code if the name was generated by the server (e.g. "custom_sr"), null if it's the client's name
    "queueNameParams": null,         // {"id": 1234} for queue_unknown
    "pickType": null,                // custom games: "blind" | "draft" | "allRandom" | "tournament"
    "pickTypes": [],                 // custom games: types the leader can switch to (empty = can't change)
    "tft": false,                    // Teamfight Tactics lobby (no roles, no champion select; up to 8 players)
    "showPositions": true, "pos1": "MIDDLE", "pos2": "TOP",
    "quickPlay": false,              // Swiftplay: no role preference; instead two slots (role + champion), see `set_slot`
    "slots": [{"position": "MIDDLE", "championId": 103, "skinId": 103000, "spell1": 14, "spell2": 4,
               "keystone": "Electrocute", "keystoneIcon": "/lol-game-data/…", "secondaryIcon": "/lol-game-data/…"}, {...}],
                                     // only when quickPlay: always 2; position "" / championId 0 = not chosen yet;
                                     // keystone/icons = the slot's runes ("" when none)
    "scarcePositions": ["UTILITY", "JUNGLE"],
                                     // Swiftplay: priority roles; one of your picks must be one of them
                                     //   (restriction QPPlayerScarcePositionCoverageRestriction)
    "slotChampions": [1, 103],       // only when quickPlay: champions you can put in a slot (owned, free, rented)
    "isLeader": true, "maxSize": 5, "maxTeam": 5,
    "memberActions": true,           // this server knows member_kick / member_promote / member_invite (absent on 1.6.4
                                     //   and older; the app hides the member actions then)
    "switchTeam": true,              // this server knows custom_switch_team (absent on older servers)
    "chatId": "…",                   // lobby chat room (the chat id starts with this)
    "restrictions": [{"code": "QPPartyPositionCoverageRestriction", "puuids": [...], "args": {}}],
                                     // + League Remote's own "PlayersNotReady" code: in the Lobby phase, players who haven't
                                     //   returned to the lobby yet (ready: false); queueing would give INVALID_PLAYER
    "members": [{
      "name", "icon", "puuid", "summonerId", "isMe", "isLeader", "pos1", "pos2",
      "canInvite": true,             // may invite others (the leader always can; see member_invite)
      "team": 100 | 200 | null,      // team in a custom game
      "bot": false, "champion": 0, "botUuid", "internalName", "difficulty", "botPosition"
    }]
  },
  "search": {"timeInQueue": 83, "estimate": 140},          // Matchmaking
  "penalty": {                       // None/Lobby/Matchmaking; only when there is a penalty
    "queueLockout": {"seconds": 272, "reason": "QUEUE_DODGER", "mine": false, "name": "Friend"},  // queue lockout
    "lowPriority": {"seconds": 241, "total": 300, "reason": "LEAVER_BUSTED", "mine": true, "names": []},
    "rankedRestriction": {"games": 2},           // normal games to play before ranked
    "warnings": [{"type": "PunishmentIncurred", "games": 5}],  // warnings awaiting acknowledgement on the computer
    "ban": {"permanent": false, "seconds": 86400, "reason": "…"}
  },
  "readyCheck": {"response": "None"|"Accepted"|"Declined", "timer": 3},  // ReadyCheck (12 s)

  "champSelect": {                   // ChampSelect
    "myAction": {"id", "type": "pick"|"ban", "championId", "intent": bool} | null,
    "allowed": [championId],         // pickable/bannable; null if there is no myAction
    "myTeam": [{"cellId", "championId", "locked", "acting": "pick"|"ban"|null,
                "position": "MIDDLE", "isMe", "name", "bot": bool, "spells": [4, 14],
                "swaps": {"position"|"order"|"trade": {"id", "state"}}}],
    "theirTeam": [{"championId", "locked", "acting", "position",
                   "name": "…"|"",     // name only if the client shows it; hidden (HIDDEN) names are always ""
                   "bot": bool}],      // if the client explicitly reports a bot (isHumanoid / visible player without an account)
                                     // Without a name the app shows "Bot" or, by theirTeam order, "Enemy 1", "Enemy 2"…
    "bans": [championId],            // banned champions of both teams (ids above 0 only)
    "bansMine": [...], "bansTheirs": [...],  // one value per ban slot of the team, in the client's order: a champion id,
                                     // -1 = the player banned nothing, 0 = that ban is still open
    "myChampionId", "myPosition", "spells": [4, 14], "skinId", "skinSelectable",
    "timerPhase": "PLANNING"|"BAN_PICK"|"FINALIZATION", "timeLeft": 24, "timeTotal": 30,
    "currentActionType": "ban"|"pick"|null,  // type of the actions currently in progress (not completed); null during planning
    "canQuit": bool,                 // whether the client shows the "Quit" button (custom game: true, matchmade: false)
    "side": "blue"|"red", "queueName": "…", "queueNameCode": null, "queueNameParams": null,
    "hasBans": true, "hasRunes": true, "hasSpells": true, // whether the mode has ban / rune / spell selection
                                     // (blind pick, ARAM, custom game: no bans; Arena, Swarm: no runes or spells)
    "bench": [{"championId", "isPriority": bool, "owned": bool}] | null,
                                     // ARAM "Available champions": champions nobody has picked
                                     // (session benchEnabled → benchChampions); null if there is no bench.
                                     // owned: false if the player can't play it (not owned, free or rented)
    "subset": [championId] | null,   // new ARAM: the 2–3 champions offered at the start of selection; only while
                                     // my pick action is in progress and allowSubsetChampionPicks is on
                                     // (GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list)
    "rerollsRemaining": 0            // rerolls left (0 if allowRerolling is off)
  },
  "game": {"loaded": true, "gameTime": 81, "tft": false}   // GameStart/InProgress/Reconnect; tft: Teamfight Tactics game
                                     // on the loading screen: {"loaded": false, "loadingSeconds": 37}
                                     // "loaded" = the in-game "GameStart" event arrived (loading finished); loading
                                     // percentage isn't available from any local API
}
```

Role values are always uppercase: `TOP JUNGLE MIDDLE BOTTOM UTILITY FILL UNSELECTED`.
Swap `state`: `AVAILABLE | SENT | RECEIVED | INVALID | BUSY`.

## Commands (POST `/api/action`)

Body: `{"type": "<command>", ...}`. The response is always 200:

```jsonc
{"ok": bool, "status": <client status code>, "message": <message | null>, "spells": <note | null>,
 "code": <server error code | null>,   // only if the message was generated by the server; null for LCU messages
 "params": {...},                     // if any (e.g. UNKNOWN_COMMAND → {"type"})
 "spellsCode": <spell note code | null>, "spellsParams": {...}}  // apply_runes + withSpells
```

If the request can't be parsed (the body must be a JSON object), or a required field is missing or has the wrong
type (e.g. a `null`/empty `conversationId`, `invitationId` or `botUuid`, a non-text message `body`, a bot `team` other
than `"100"`/`"200"`): `400 {"ok": false, "message": "Bad request", "code": "BAD_REQUEST"}`;
if the client is closed: `503 {"ok": false, "message": "…", "code": "CLIENT_NOT_FOUND"}`.

| type | Fields | Description |
|---|---|---|
| `create_lobby` | `queueId` | Create a lobby / change mode |
| `quit_champselect` | - | Cancels champion select in a custom game; everyone returns to the lobby (`POST /lol-lobby/v1/lobby/custom/cancel-champ-select`). `409 QUIT_NOT_ALLOWED` if `canQuit` is false |
| `create_custom` | `preset`: `sr`/`aram`/`practice`, optional `pickType` (one of the mode's `pickTypes`, default `blind`) | Custom game / practice tool. Bad pick type → `400 UNKNOWN_PICK_TYPE` |
| `change_pick_type` | `pickType` | Custom lobby leader: the client can't change the pick type of a created lobby, so the lobby is closed and reopened with the same mode and the bots added back (other players leave). Response adds `botsMissing` (bots that couldn't be re-added). Errors: `NOT_CUSTOM_LOBBY`, `NOT_LEADER`, `UNKNOWN_PICK_TYPE` |
| `start_custom` | - | Start the custom game. If the client accepts the request but the lobby does not leave the `Lobby` phase within 3 s (for example tournament draft with an empty enemy team), the answer is `409 CUSTOM_START_FAILED` |
| `leave_lobby` | - | |
| `positions` | `first`, `second` | Role preference |
| `set_slot` | `index` (0 or 1), `position` (TOP/JUNGLE/MIDDLE/BOTTOM/UTILITY) and/or `championId` | Swiftplay slot. If the other slot has that role, the two slots swap roles. The changed slot gets the client's suggested runes for the champion and role, and spells for the role (Smite in the jungle). → `400 INVALID_SLOT`, `INVALID_POSITION`, `INVALID_CHAMPION`, `SLOT_CHAMPION_TAKEN` (champion is in the other slot), `CHAMPION_NOT_OWNED`. Optional `runes`: `"recommended"`, a rune page id, or `{perkIds, primaryStyleId, subStyleId}`; optional `spells`: `[spell1, spell2]` (two different ids). These are applied after the role/champion change; changing only spells keeps the runes. → `400 INVALID_RUNES`, `INVALID_SPELLS`, `404 RUNE_PAGE_NOT_FOUND` |
| `search_start` / `search_cancel` | - | Queue |
| `accept` / `decline` | - | Match found |
| `hover` | `actionId`, `championId` | Hover / show |
| `lock` | `actionId`, `championId` | Lock in/ban (`-1` = no ban). In ARAM, picking from a `subset` card is also this |
| `spells` | `spell1`, `spell2` | |
| `rune_page` | `pageId` | Active page |
| `apply_runes` | `index`, `withSpells`, `overwritePageId?` | Recommended runes. Like the client, they go to the temporary (recommended) page (`isTemporary`, `recommendationChampionId`, `recommendationIndex`; reused if one exists), so the player's own pages are untouched and no free page is needed. Only if the client rejects that: the page this path used last (remembered by id while the app runs) or one an earlier version created (name starts with "League Remote" or "Kumanda"), else a new page, else `overwritePageId`; with no free page `message: "need_overwrite"`, `code: "NEED_OVERWRITE"` (409). A page that is written to keeps its name, whatever it is; a new page is named like the client names its own ("Annie - Electrocute") |
| `save_page` | `pageId` (can be `"new"`), `name?`, `primaryStyleId`, `subStyleId`, `selectedPerkIds[9]` | Rune editor. `name` is what the user typed. Without it (or with a name starting with "Kumanda", which apps up to 1.7.2 fill in by themselves) an existing page keeps its name and a new page is named after its keystone |
| `skin` | `skinId` | Skin/chroma |
| `swap` | `kind`: position/order/trade, `id`, `op`: request/accept/decline/cancel | Swap |
| `bench_swap` | `championId` | ARAM: swap my champion with a champion on the bench (`POST /lol-champ-select/v1/session/bench/swap/{championId}`). `409 BENCH_CHAMPION_UNAVAILABLE` if the champion isn't on the bench, `409 CHAMPION_NOT_OWNED` if the player can't play it |
| `reroll` | - | ARAM: reroll (`POST /lol-champ-select/v1/session/my-selection/reroll`). `409 REROLL_NOT_ALLOWED` if `rerollsRemaining` is 0 |
| `send_message` | `conversationId`, `body`, `group` | |
| `invite` | `summonerId` | Invite to lobby. `403 NO_INVITE_PERMISSION` when you are neither the leader nor allowed to invite (the client is not asked); `409 INVITE_FAILED` when the client answers with the invitation in the `Error` state |
| `invite_answer` | `invitationId`, `op`: accept/decline | |
| `bot_add` | `team` ("100"/"200"), `championId`, `difficulty`, `position?` | Custom game |
| `bot_update` | `botUuid`, `internalName`, `team`, `championId`, `difficulty`, `position` | |
| `bot_remove` | `botUuid`, `internalName`, `team` | |
| `autopilot_save` | `settings`: `{version: 3, enabled, autoAccept, roles: {TOP\|JUNGLE\|MIDDLE\|BOTTOM\|UTILITY: {picks: [{id, spells[0\|2], runes}] (≤3), bans[≤3]}}}`; `runes`: `"none"`, `"recommended"` or a page id. `autoAccept` accepts found matches on its own, even while `enabled` (auto pick/ban) is off; settings without `version: 3` (older apps, older saved settings) are read as `autoAccept = enabled and autoAccept`, so nobody starts auto-accepting without asking. In champion select the assigned role's lists are used; modes without roles get no picks or bans. Spells and runes are applied only after the pick is locked, for the locked champion's entry. Champions banned, picked by the enemy, or picked or hovered by a teammate are skipped (your own hover is never banned); during planning a champion is hovered only if you haven't hovered one yourself; a failed lock is retried up to 3 times; everything resets when champion select ends (also after a dodge). Jungle picks with spells must include Smite (11) → otherwise `400 AUTOPILOT_JUNGLE_NEEDS_SMITE`. Settings without `roles` (old app) → `400 AUTOPILOT_OLD_APP`; old saved settings keep only `enabled`/`autoAccept` (roles start empty) | |
| `custom_switch_team` | - | Custom game: move yourself to the other team (`POST /lol-lobby/v2/lobby/team/TEAM1` or `TEAM2`, the same call as the client's own join button; a spectator joins the first team with room). `409 NOT_CUSTOM_LOBBY` outside a custom lobby, `409 NOT_IN_LOBBY` without a lobby, `409 TEAM_FULL` (`params.team`: 100 or 200) when the other team already has `maxTeamSize` players and bots. Check `lobby.switchTeam` before offering it |
| `member_kick` | `summonerId` | Lobby leader: remove another player from the lobby (`POST /lol-lobby/v2/lobby/members/{summonerId}/kick`) |
| `member_promote` | `summonerId` | Lobby leader: make another player the lobby owner (`POST /lol-lobby/v2/lobby/members/{summonerId}/promote`) |
| `member_invite` | `summonerId`, `op`: `grant`/`revoke` | Lobby leader: allow or stop another player inviting (`POST /lol-lobby/v2/lobby/members/{summonerId}/grant-invite` / `revoke-invite`) |
| `play_again` | - | |

Member commands (`member_*`): `403 NOT_LEADER` if you aren't the lobby leader, `409 NOT_IN_LOBBY` without a lobby,
`404 MEMBER_NOT_FOUND` if `summonerId` isn't another (non-bot) player in the lobby, `400 INVALID_OP` for a bad
`member_invite` op, `400 BAD_REQUEST` without a numeric `summonerId`. Like every command they need `X-Key` and follow
the one-phone rule. Check `lobby.memberActions` before offering them.

Bot difficulties: `RSINTRO`, `RSBEGINNER`, `RSINTERMEDIATE`.
Common error codes: `GATEKEEPER_RESTRICTED`, `INVALID_LOBBY`, `INVALID_PERMISSIONS`.

## Version handshake

The phone app (App Store) and the desktop app (updates itself from GitHub every 2 hours) can drift apart.

- **App too old.** The desktop sends `minAppVersion` (server constant `MIN_APP_VERSION`) in `/api/hello` (no key) and
  `/api/state`. An app older than that shows a blocking "Update required" screen whose only button opens the store page.
  Bump `MIN_APP_VERSION` by hand only in a desktop release that really breaks older apps. Apps that predate this field
  (1.6.0 and older) ignore it.
- **Desktop too old.** The app has its own minimum desktop version. If `serverVersion` is lower it calls
  `POST /api/update/check` (key and the one-phone rule required, body ignored) → `200 {"ok": true, "started": bool,
  "state", "version"}`. This only moves the regular GitHub release check forward: the phone cannot pass a URL or a
  version, the desktop still installs only the latest GitHub release whose SHA-256 digest matches. At most one check per
  5 minutes (`kumanda_update.REQUEST_COOLDOWN`); a call inside that window just returns the current state. An update
  requested this way installs even though the phone is connected (the normal checks wait while a phone is in
  lobby/queue/champ select); the desktop then quits, swaps itself and starts again (macOS and Windows).
- `desktopUpdate.state` (also in `/api/state`): `idle` (no newer release) | `checking` | `downloading` | `ready` |
  `installing` | `available` (newer release exists but this copy can't replace itself, e.g. a read-only install) |
  `error` (offline, bad download) | `unsupported` (running from source or with `KUMANDA_NO_UPDATE=1`).
  `idle`, `available`, `error` and `unsupported` after a request mean the user has to update the desktop by hand.

## Launching the League client (POST `/api/client/launch`)

Requires `X-Key` and follows the [one phone](#one-phone) rule like `/api/action`. Body: `{}` (ignored).
When the League client isn't running, the server starts it through the Riot Client and returns right away;
the phone then waits for `/api/state` to report `connected: true` (the client can take a minute).

Until then, `/api/state` with `connected: false` carries the launch stage for up to 10 minutes after the launch:

```jsonc
{"connected": false, "launch": {"stage": "riot_client"}}  // the Riot Client is starting
{"connected": false, "launch": {"stage": "sign_in"}}      // the Riot Client is open, waiting for sign-in
{"connected": false, "launch": {"stage": "league"}}       // League is starting (or updating)
```

If the Riot Client is already open, the server asks it to start League through its local API (port and password
from its lockfile, `POST /product-launcher/v1/products/league_of_legends/patchlines/live`); a new Riot Client
process would only bring its window forward. Otherwise it starts the Riot Client as below and, once the Riot
Client is up and signed in (`GET /rso-auth/v1/authorization` → `200`), asks it to start League, for up to 5 minutes.

```jsonc
{"ok": true,  "status": "launching"}        // started now, or already started in the last 90 s (not started again)
{"ok": true,  "status": "already_running"}  // the League client is already up
{"ok": false, "status": "not_found"}        // no Riot Client install was found (or the OS isn't Windows/macOS)
```

`500 CLIENT_LAUNCH_FAILED` if the process couldn't be started.

- **Windows:** `RiotClientServices.exe --launch-product=league_of_legends --launch-patchline=live`. The path is
  taken from `C:\ProgramData\Riot Games\RiotClientInstalls.json` (`rc_live`, `rc_default`, `rc_beta`), then from
  the League uninstall entry in the registry (`HKCU`/`HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\Riot Game league_of_legends.live`
  → `UninstallString`), then from the default folders (`C:\Riot Games\Riot Client\`, `C:\Program Files\Riot Games\Riot Client\`,
  `C:\Program Files (x86)\Riot Games\Riot Client\`). The process is detached and opens no console window.
- **macOS:** `Riot Client.app/Contents/MacOS/RiotClientServices` with the same arguments; the app is taken from
  `/Users/Shared/Riot Games/RiotClientInstalls.json` or `/Users/Shared/Riot Games/Riot Client.app`.

## Codes

The tables below give the English meaning of each code. The texts the server actually sends (`message`, `text`, names)
are the Turkish equivalents (see [Language support](#language-support)).

### Error codes (`code`)

In error bodies (`{"message", "code", "params"?}`) and command responses.

| Code | Message | params |
|---|---|---|
| `BAD_KEY` | Wrong access key | |
| `CLIENT_NOT_FOUND` | League client not found | |
| `CLIENT_LAUNCH_FAILED` | The League client couldn't be started (`500`, `/api/client/launch`) | |
| `BAD_REQUEST` | Bad request: the body is not a JSON object, or a command field is missing or has the wrong type. Any other error inside a command is `500 INTERNAL` | |
| `BODY_TOO_LARGE` | Request body too large (`413`, POST bodies over 64 KiB; was `BAD_REQUEST` before) | |
| `CLIENT_TIMEOUT` | Command response only: the League client did not answer in time (`status` `504`, `message` empty) | |
| `NOT_FOUND` | Not found | |
| `NO_CONVERSATION` | No chat selected | |
| `LOCAL_ONLY` | Only available from this computer (`403`, desktop endpoints) | |
| `INTERNAL` | Unexpected server error (`500`; details in `error.log` in the data folder) | |
| `PHONE_BUSY` | Another phone is connected (`409`, see [One phone](#one-phone)) | `device` |
| `PHONE_KICKED` | This phone was disconnected from the computer (`409`) | |
| `PAIR_BUSY` | Too many pending pairing requests (`429`) | |
| `PAIR_EXPIRED` | Pairing request not found or expired (`404`, desktop) | |
| `INVALID_PATH` | Invalid path | |
| `ASSET_NOT_FOUND` | Image not found | |
| `ICON_NOT_FOUND` | Icon not found | |
| `UNKNOWN_COMMAND` | Unknown command: … | `type` |
| `UNKNOWN_CUSTOM_MODE` | Unknown custom mode | |
| `UNKNOWN_PICK_TYPE` | The custom mode doesn't have this pick type | |
| `NOT_CUSTOM_LOBBY` | Not in a custom game lobby | |
| `CUSTOM_START_FAILED` | The client accepted `start_custom` but did not start the game | |
| `NOT_LEADER` | Only the lobby leader can do this | |
| `NOT_IN_LOBBY` | You aren't in a lobby (`409`, `member_*`) | |
| `TEAM_FULL` | The other team is full (`409`, `custom_switch_team`) | `team` |
| `NO_INVITE_PERMISSION` | You are not allowed to invite in this lobby (`403`, `invite`) | |
| `INVITE_FAILED` | The client did not send the invitation (`409`, `invite`) | |
| `MEMBER_NOT_FOUND` | This player isn't in the lobby (`404`, `member_*`) | |
| `INVALID_POSITION` | Invalid role | |
| `SPELLS_NOT_ALLOWED` | These spells can't be selected in this mode | |
| `INVALID_OP` | Invalid operation | |
| `INVALID_SWAP` | Invalid swap request | |
| `BENCH_CHAMPION_UNAVAILABLE` | This champion isn't on the bench | `championId` |
| `CHAMPION_NOT_OWNED` | The player can't play this champion (not owned, free or rented) | `championId` |
| `REROLL_NOT_ALLOWED` | You have no rerolls | |
| `QUIT_NOT_ALLOWED` | You can't quit this champion select (`409`) | |
| `RUNES_INVALID` | Rune selection is incomplete or breaks the rules | |
| `CANNOT_ADD_PAGE` | Can't create a new page; save to an existing page | |
| `PAGE_NOT_EDITABLE` | This page can't be edited | |
| `PICK_CHAMPION_FIRST` | Pick a champion first | |
| `RECOMMENDATION_NOT_FOUND` | Recommendation not found | |
| `NEED_OVERWRITE` | `need_overwrite` (409; the app should ask for a page) | |
| `SKIN_NOT_SELECTABLE` | This skin can't be selected | |
| `EMPTY_MESSAGE` | Can't send an empty message | |
| `MESSAGE_TOO_LONG` | Message is too long | `max` |
| `AUTOPILOT_INVALID_RUNES` | Invalid rune selection | |
| `AUTOPILOT_NEED_TWO_SPELLS` | You must pick two spells | |
| `AUTOPILOT_OLD_APP` | Settings came from an older app; update the app | |
| `AUTOPILOT_JUNGLE_NEEDS_SMITE` | A jungle pick has two spells without Smite | |
| `PUSH_INVALID_REGISTRATION` | Invalid notification registration | `field` |
| `PUSH_BAD_IDS` | Key ID and Team ID must be 10 characters (uppercase letters and digits) (desktop) | |
| `PUSH_BAD_KEY_FILE` | Invalid key file (.p8 expected) (desktop) | |
| `PUSH_NEED_KEY_FILE` | Choose the .p8 key file first (desktop) | |
| `PUSH_DEPS_MISSING` | Notification components are missing (desktop) | |
| `PUSH_NOT_CONFIGURED` | No notification key (desktop) | |
| `PUSH_NO_DEVICES` | No registered devices (desktop) | |

If `code` is null, `message` is the client's (LCU's) own message; common ones:
`GATEKEEPER_RESTRICTED`, `INVALID_LOBBY`, `INVALID_PERMISSIONS`, `LOBBY_NOT_FOUND`,
`INVALID_PARTY_SIZE`, `QUEUE_NOT_ENABLED`, `SUMMONER_NOT_FOUND`, `INVITE_FAILED`.

### Spell note (`spellsCode`)

| Code | Meaning | params |
|---|---|---|
| `SPELLS_NO_DATA` | The recommendation has no spell info | |
| `SPELLS_NOT_IN_MODE` | The recommended spells can't be selected in this mode | `spell1`, `spell2` |
| `SPELLS_REJECTED` | The client didn't accept them | `detail` |

### Mode groups (`groupCode`)

`ranked` Ranked · `normal` Normal · `aram` ARAM · `arena` Arena and events ·
`tft` Teamfight Tactics (normal, ranked, Hyper Roll, Double Up…; no champion select) · `bots` Versus AI · `custom` Custom games and practice

### Server mode names (`nameCode` / `queueNameCode`)

| Code | Name | Client queue ID |
|---|---|---|
| `custom_sr` | Summoner's Rift, custom game | 3100 |
| `custom_draft` | Summoner's Rift, custom game (draft) | 3110 |
| `custom_all_random` | Summoner's Rift, custom game (all random) | 3120 |
| `custom_tournament` | Summoner's Rift, custom game (tournament draft) | 3130 |
| `practice` | Practice Tool | 3140 |
| `custom_aram` | ARAM, custom game | 3200 |
| `custom_aram_draft` | ARAM, custom game (draft) | 3210 |
| `custom_aram_all_random` | ARAM, custom game (all random) | 3220 |
| `custom_aram_tournament` | ARAM, custom game (tournament draft) | 3230 |
| `custom_aram_mayhem` | ARAM: Mayhem, custom game | 3270 |
| `custom` | Custom game (unknown custom game) | |
| `queue_unknown` | Mode {id} (`params: {"id"}`) | |

For queue IDs not in the table, the client's own (localized) name is used first.

### Ranked queue (`rank.queueCode`)

`solo` (Solo/Duo) · `flex` (Flex)

### Analysis tags (`tags[].code`)

| Code | Meaning | kind | params |
|---|---|---|---|
| `new_on_champ` | New on this champion | bad | |
| `main_champ` | Main champion | good | |
| `champ_expert` | Champion expert | good | |
| `champ_long_break` | Hasn't played this champion in a long time | info | |
| `win_streak` | {n} win streak | good | `n` |
| `loss_streak` | {n} loss streak | bad | `n` |
| `in_form` | In form | good | |
| `out_of_form` | Out of form | bad | |
| `good_on_champ` | Good on this champion | good | |
| `no_recent_games` | No recent match data | info | |

### Chat

Group chat `nameCode`: `champ_select` · `lobby` · `post_game` · `club` · `group`.

Notice `notice.code` (`name` = the player involved, empty if none):

| Code | Meaning |
|---|---|
| `you_party_owner` | You're now the lobby leader. |
| `party_owner` | {name} is now the lobby leader. |
| `joined_lobby` | {name} joined the lobby. |
| `left_lobby` | {name} left the lobby. |
| `kicked_lobby` | {name} was kicked from the lobby. |
| `joined_room` / `you_joined_room` | {name} joined / You joined |
| `left_room` / `you_left_room` | {name} left / You left |

Invitation: `fromCode: "unknown_friend"` → name not found ("A friend").

### Autopilot logs (`events[].code`, `autopilot.last.code`)

| Code | Meaning | params |
|---|---|---|
| `autopilot_enabled` | Autopilot turned on | |
| `settings_saved` | Settings saved | |
| `match_accepted` | Match accepted | |
| `match_accept_failed` | Couldn't accept the match ({status}) | `status` |
| `spells_set` | Spells set | |
| `spells_failed` | Couldn't set spells: … | `reason` (spell note code) + that code's params |
| `champ_hovered` | {champion} hovered | `championId`, `champion` |
| `champ_banned` / `champ_ban_failed` | {champion} banned / couldn't be banned ({status}) | `championId`, `champion`, `status`? |
| `champ_locked` / `champ_lock_failed` | {champion} locked in / couldn't be locked in ({status}) | `championId`, `champion`, `status`? |
| `no_champion_left` | No suitable champion left; the ban/pick is up to you | `kind`: `ban`/`pick` |
| `runes_applied` | Recommended runes applied | |
| `runes_failed` | Couldn't apply runes ({status}) | `status` |
| `runes_need_page` | No free page for the recommended runes; … | |
| `rune_page_set` | Rune page selected | |
| `rune_page_failed` | Couldn't select the rune page ({status}) | `status` |
| `error` | Error: … | `error` |

`champion` is the name in the client's language; when translating, take the name from your own champion list using `championId`.


## Local network discovery and approved pairing

The server announces itself via Bonjour/mDNS as `_kumanda._tcp.local.` (TXT: `v=1`, `name`, `ver`; the access key is not announced).
The endpoints below **don't require a key**:

- `GET /api/hello` → `{"app": "kumanda", "name", "version", "pairRequest": true, "minAppVersion", "summoner": {"name", "tag", "icon"} | null}`:
  tells whether the address is League Remote and who is signed in to the client (to show before pairing); `summoner: null` if the client is closed.
- `GET /api/hello/icon` → the signed-in player's profile icon (JPEG); 404 if none. No other images are accessible without a key.
- `POST /api/pair-request` `{"device": "Duhan's iPhone"}` → `201 {"id", "code": "", "name", "ttl", "approved"?}`. There is no comparison code
  (`code` stays as an empty string for older apps). If no other phone is connected, the request is approved at once (`"approved": true`) and the
  first poll returns the key. If another phone is connected, the computer window shows the device name and asks "Allow / Deny"; allowing
  disconnects the old phone. At most 4 pending requests at a time (`429 PAIR_BUSY`); an older request from the same IP is dropped.
- `GET /api/pair-request?id=…` → `{"status": "pending" | "approved" | "denied" | "expired"}`; when `approved`, `"key"` is returned once
  (only to the IP that made the request). Requests expire after 120 s.
- Desktop (this computer only): `/api/desktop/info` → `pairRequests: [{id, device, code: "", ip, takeover, replaces}]`; `POST /api/desktop/pair-decide {id, allow}`.

## One phone

Only one phone can be connected at a time. A remote device that sent a keyed `/api/*` request (GET endpoints and `POST /api/action`) in the last 10 s is the "connected phone"; during that time requests from any other IP get `409 {code: "PHONE_BUSY", params: {device}}` (`device`: the connected phone's name). If the connected phone sends no request for 10 s, the slot frees up. A browser on this computer (127.0.0.1) doesn't count; images (`/icon`, `/asset`) and notification presence and unregistration (`/api/push/presence`, `/api/push/unregister`) are exempt from this rule. A device disconnected on the computer gets `409 PHONE_KICKED` on all of them, images and push included. A QR-less pairing approved on the computer (`GET /api/pair-request` → `approved`) replaces the old phone.

Device name: the app sends the `X-Kumanda-Device: iPhone 11` header with every request (ASCII, at most 40 characters). Without the header, the name is guessed from the User-Agent (`iPhone`, `Android`…) and `web: true` is set.

Disconnecting and takeover:
- `POST /api/desktop/phone-disconnect` (this computer only): the connected phone drops; that IP gets `409 {code: "PHONE_KICKED"}` until it is allowed on the computer or Kumanda is restarted (or a new code is generated).
- The phone sends `POST /api/pair-request {device}`. If it comes with the correct `X-Key`, it is marked `takeover: true`. Either way there is no code: with no other phone connected it is approved at once, otherwise the computer asks. A device that was disconnected on the computer (`PHONE_KICKED`) is never approved at once: the computer always asks, even when no other phone is connected. In `/api/desktop/info` → `pairRequests[]`, each request carries `takeover` and `replaces` (the name of the phone that will be disconnected if allowed, or `null`).
- Once allowed (`GET /api/pair-request` → `approved`), the requester becomes the connected phone and the old phone gets `PHONE_KICKED`.

## Telemetry (error reports and performance summaries)

Both apps can send reports to the League Remote report server (`telemetry/`, a Cloudflare Worker at
`https://reports.leagueremote.com`). The phone never sends them to the desktop app or vice versa. Defaults:
**error reports on, performance summaries on**; both have a switch (phone: Diagnostics, collapsed at the bottom of
the settings page; desktop: the gear icon next to the language picker opens Settings → Diagnostics). Only packaged desktop builds use the built-in URL; a copy run from source sends nothing unless
`KUMANDA_TELEMETRY` is set. `KUMANDA_TELEMETRY=off` disables it, any other value is the server URL.

Every body is JSON, ≤ 96 KB, with this envelope (unknown fields are rejected):

| Field | |
|---|---|
| `v` | schema version, `1` |
| `install` | random id `[A-Za-z0-9_-]{16,64}`, made by the app, deleted when both switches are off. Phone and desktop use separate ids. |
| `app` | `mobile` \| `desktop` |
| `version`, `build?` | app version `1.7.0`, build number `"10"` |
| `platform`, `os`, `device` | `ios`/`android`/`macos`/`windows`/`linux`, OS version `18.2`, model `iPhone14,6` / `MacBookPro18,3` / `AMD64` |
| `runtime?` | desktop: `python 3.12.4` |
| `system?` | the device's setup, every key optional (see below) |

`system` holds hardware and software that tells setups apart, never anything that names a person or a device (no
device or computer name, serial number, vendor id or user name; language without region):

| Key | | Who sends it |
|---|---|---|
| `os_build`, `edition` | `19045.5247`, `Professional 22H2` (Windows); `25B78` (macOS build) | desktop, Android |
| `arch` | `amd64`, `arm64` | both |
| `cpu`, `cores`, `ram_gb` | `AMD Ryzen 7 5800X 8-Core Processor`, `16`, `32` (total RAM, whole GB) | desktop (cpu), both |
| `gpu`, `gpu_driver` | `NVIDIA GeForce RTX 3070`, `32.0.15.6094` | Windows |
| `board` | motherboard maker + model (Windows), model id `Mac16,10` (macOS) | desktop |
| `webview` | `WebView2 131.0.2903.112` | Windows |
| `league` | connected League client version `15.24.6987501` | desktop |
| `locale` | language only, `tr` | both |
| `refresh_hz`, `text_scale`, `low_power`, `screen` | `120`, `1.15`, `false`, `402x874` (logical size) | phone |

### `POST /v1/errors`

`{...envelope, reports: [1..10]}`, each report:

| Field | |
|---|---|
| `kind` | `dart`, `flutter`, `native_crash`, `native_hang`, `connection`, `python`, `handler`, `crash_log`, `lcu`, `updater`, `relay`, `webview`, `action` (something the user tried did not work: a command failed, a screen's data failed to load; not a crash) |
| `fatal` | the app died (crash, uncaught main-thread exception, `crash.log`) |
| `at` | unix seconds (≤ 30 days old) |
| `type` | exception type / signal / code, ≤ 120 chars |
| `message`, `stack` | ≤ 2,000 / 16,000 chars, scrubbed |
| `context` | ≤ 16 keys `[a-z][a-z0-9_]*` → string ≤ 200 / number / bool (`screen`, `phase`, `route`, `step`, …) |
| `log` | ≤ 40 recent diagnostic log lines, ≤ 300 chars each, scrubbed |
| `count` | same error N times since the last send (client-side dedup), 1..10,000 |
| `trail?` | ≤ 40 steps right before the report, oldest first: `{t: seconds before, c: screen\|tap\|action\|phase\|conn\|result\|app, m}`, `m` matches `[A-Za-z0-9 _./:#=<>{}()+-]{1,80}`: names and codes only (`champ_select`, `lobby.invite`, `ChampSelect`, `pick_champion 409 NOT_YOUR_TURN 120ms`), never player names, chat or free text |

`action` reports carry `context.action`, `status`, `code`, `ms`, plus `screen` (phone) and `phase` (both). Desktop
action reports add `lcu_message` (the client's own error text, scrubbed) when the League client refused the command.
When the client answered a command with success but the result does not show up (checked about 2.5 s and again 3 s
later; only while error reports are on), the desktop sends an `action` report with `code: UNEXPECTED_RESULT`,
`context.expected` and `context.observed` (short state codes such as `locked` / `not_completed`, `searching` /
`Invalid/QUEUE_DODGER`; never ids or names) and `after_ms`. Checked commands: `create_lobby`, `leave_lobby`,
`positions`, `search_start`, `search_cancel`, `accept`, `decline`, `hover`, `lock`, `spells`, `skin`, `bench_swap`,
`reroll`, `rune_page`, `invite`, `invite_answer` (accept), `custom_switch_team`, `member_kick`, `member_promote`,
`member_invite`. Nothing is reported when the phase moved on (ready check over, champion select ended).

### `POST /v1/perf`

`{...envelope, period: {start, end}, sessions: {count, seconds, start_ms?: {n, sum, max}}, screens: [≤40],
requests: [≤80], process?, counters?}`. Sent every hour of use, and at the next start for what was left when the app
or computer was closed (the partial summary is kept on disk every minute; errors as soon as they happen):

- `screens[]` (phone): `{name, seconds, frames, jank, worst_ms, build: [11], raster: [11], thermal: {fair, serious,
  critical} (seconds), battery: {seconds (on battery), drop (permille)}, requests}`. `build`/`raster` count frames per
  bucket with upper bounds 4, 8, 12, 16.7, 20, 25, 33.4, 50, 100, 250, ∞ ms.
- `requests[]`: `{kind: phone|api|lcu|remote, name: "GET /api/state", count, errors, max_ms, lat: [11]}`; latency
  bucket bounds 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, ∞ ms. Names have ids and query strings removed.
- `process` (desktop): `{samples, cpu_avg, cpu_max (% of one core), rss_avg_mb, rss_max_mb}`.
- `counters[]` (≤ 60, unique names `[a-z][a-z0-9_.]{0,47}`): `{name, n, sum?, max?}`: how often a quality event
  happened in the period, and for timings the total and longest ms. Desktop: `lcu.found`, `lcu.lost`,
  `client.launch.<status>` (ms), `client.launch_fail`, `cmd.ok`/`cmd.fail` (ms), `cmd.unexpected`, `phone.kicked_refused`, `lcu.stream_up`/`lcu.stream_down` (event stream), `state.held` (a held state request waited). Phone:
  `conn.lost`, `conn.restored` (ms down), `conn.pc_switch`, `pair.ok`, `pair.fail`, `cmd.fail`, `poll.slow` (ms).

Responses: `202 {ok: true}`. `400 SCHEMA/BAD_JSON`, `413 TOO_LARGE`, `415 JSON_ONLY` are permanent (drop the batch);
`429 RATE_LIMIT/DAILY_QUOTA` and `503 PAUSED` carry `Retry-After`; clients keep the batch and retry later.
