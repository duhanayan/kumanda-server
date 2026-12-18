# Changelog

## Unreleased

- **Event stream used everywhere it helps:** new chat messages and friend changes reach the phone at once through `GET /api/changes` (the app reloads only the list that changed and slows its own timers while it works); the desktop window shows pair requests and the client starting at once instead of up to 2 s later; the auto mode / notification loop and the analysis loop now run when the client reports a change instead of every 1 and 2 s, with a slower safety tick. Without the event stream everything runs on the old intervals.
- **Instant updates over the client's event stream:** the desktop listens to the League client's event stream (WebSocket, standard library only) and a newer phone app's state request waits there until something changes. A lobby, queue or champion select change reaches the phone in about 0.1 s instead of up to 1 to 3 s, and an unchanged screen costs one request per 6 s instead of one or two per second. Without the stream, and for older apps, everything works as before.
- **English throughout:** comments, docstrings, console and log lines, test names and the server's fallback error messages are now in English (the phone shows its own localized text by `code`; the message is only a fallback). Localized texts (tray menu, desktop window languages) are unchanged.
- **"It said OK but nothing happened" is reported:** after important commands from the phone (accept, lock, hover, spells, skin, runes, invite, find match, team change, lobby member actions and more) the desktop looks at the client again a few seconds later. If the client said OK but the result is not there (for example a lock that did not complete, or a queue that did not start because of a penalty), an anonymous `UNEXPECTED_RESULT` error report goes out with only short state codes. Only while error reports are on.
- **More useful diagnostics, still anonymous:** reports now carry the computer's setup (Windows build and edition, CPU, cores, RAM, GPU and driver, motherboard model, WebView2 version, League client version, language) and, with each error, the last 40 steps before it (game phase changes, commands from the phone with their result code and duration, client connection). A command that fails is reported even when nothing crashes (`action`), with the client's own error text. Performance summaries add quality counters (client connection lost, League launch time, failed commands) and are sent every hour instead of every 6 hours; the unfinished summary is kept on disk and sent at the next start if the computer was switched off. Names, IPs and the access key are still removed. The report server needs migration `0002_system_counters.sql` and a redeploy before this ships (older servers reject the new fields).
- **Settings page:** a gear icon next to the language picker opens Settings, where the Diagnostics switches now live (they were a collapsible section on the main page).
- **Custom game team change works:** "Move to the other team" sent a request the client does not know ("invalid uri format"). It now uses the same call as the client's own join button.
- **Invites without permission:** a lobby member who may not invite now gets `NO_INVITE_PERMISSION` instead of a false "invited", and an invitation the client marks as failed answers `INVITE_FAILED`.
- **Custom game that does not start:** when the client accepts "start game" but stays in the lobby (for example tournament draft with an empty enemy team), the phone now gets an error (`CUSTOM_START_FAILED`) instead of a silent OK.
- **Browser remote removed:** the web page that opened in the phone's browser is gone, and with it the "Connect from the browser" section (address and QR code) in the desktop window. Phones connect with the League Remote app. An old browser link now shows a short page that points to leagueremote.com. `/api/state` no longer carries `webVersion`; `/api/desktop/info` no longer carries `webUrl` and `webQrSvg`.
- **Faster and lighter talk to the League client:** read requests reuse their connections instead of opening a new one (with a new TLS handshake) each time; data that several loops ask for at the same moment is fetched once (0.3 s), and rarely changing data (your summoner, penalty and ban details) is kept for 10 to 30 s. Any command clears that memory, so the phone sees its own change at once. Measured on a Mac against the live client: `/api/state` went from about 33 ms to about 4 ms. Commands always use a fresh connection and are never sent twice.
- **Less background work:** while League is closed and nobody is looking (no phone asking, window hidden) the process scan runs every 10 s instead of every 3 s, and never twice at the same time; the desktop window polls every 15 s instead of every 2 s while it is hidden; during a game the growing event list is no longer fetched on every poll once the game has started; the image memory is capped at 48 MB and expired player data is dropped.
- **Fixes from a full code read:** two update checks can no longer run at once (the 2-hourly check and a phone request could both download to the same file); error reports no longer carry the computer's name or the phone's device name in their log lines; declining a match ends the iPhone Live Activity instead of leaving "Match found" on the Lock Screen; game phase changes reach `logs/kumanda.log` as soon as the phone sees them (they used to lag up to 20 s); custom games are created as "League Remote NNNN".
- **Diagnostics are live:** packaged builds send error reports and performance summaries to `https://reports.leagueremote.com`. Both are on by default (performance summaries used to be off) and each has its own switch in the Diagnostics section of the window. A copy run from source sends nothing unless `KUMANDA_TELEMETRY` is set. The report server must be deployed before this version is released.
- **Updates are visible in the window:** while an update is downloaded or installed the desktop window shows what is happening, with a percentage while downloading. When the phone asks the desktop to update, the window comes up by itself.
- **Version handshake with the phone app:** `/api/hello` and `/api/state` carry `minAppVersion` (oldest phone app this desktop works with, `MIN_APP_VERSION` in `server.py`, currently 1.6.0 so nobody is locked out); a newer app shows a blocking "Update required" screen below it. `/api/state` also reports `desktopUpdate` (self-update state). New `POST /api/update/check` lets the connected phone ask for the regular GitHub update check right away when its app needs a newer desktop (no URL or version accepted from the phone, at most once per 5 minutes); an update requested this way installs and restarts even while the phone is connected. See "Version handshake" in `docs/API.md`.
- **Diagnostic log:** everything the desktop prints (commands, push, Auto mode, errors, uncaught exceptions) also goes to `logs/kumanda.log` in the data folder with millisecond timestamps, plus a per-minute request summary (how often the phone polls, slowest request, which addresses) and game phase changes. Rotates at 2 MB (3 backups); the access key is never written
- **Push relay address:** the default is now `https://push.leagueremote.com`. The relay answers on both addresses, so `push.kumanda.site` keeps working for desktop 1.6.x.

- **Live Activity says "Game started":** when the game starts, the iPhone's Live Activity shows "Game started" with an alert (Dynamic Island opens, Lock Screen lights up, default sound) and goes away a minute later, instead of just disappearing. Older phone apps (1.6.0) still get the old ending. A phone without a Live Activity gets a "Game started" notification instead (new `game_start` event, off unless the app asks for it, so 1.6.0 never gets it; shown in the desktop's device list). The relay accepts the new `started` phase (needs a relay redeploy before this desktop ships).
- **macOS: the desktop app no longer goes unreachable after a while:** sitting in the menu bar with its window hidden, the app was put into App Nap by macOS. The HTTP server thread stopped being woken: phone requests waited in the queue, the computer looked offline on the network, and the window opened from the menu bar stayed empty. The app now tells macOS it is serving the phone (`NSProcessInfo.beginActivity`, system sleep still allowed) and the bundle sets `LSAppNapIsDisabled`. The self-test reports `appNap`.
- **Live Activity no longer stays on the iPhone forever:** after a restart the desktop didn't know about an activity it had started and never ended it. Now, whenever the client is in a phase that needs no activity (lobby, game, post-game, client closed) and a phone still has an activity token, the activity is ended and removed at once. Updates also carry a `stale-date` (30 s after a countdown ends, 1 min for accepted, 30 min otherwise), so if updates stop the Lock Screen says it isn't updating instead of counting on. The relay sets the same `stale-date` (needs a relay redeploy).
- **Recommended runes like the client:** applying a recommended rune page from the phone (or Auto mode) now writes it to the client's temporary recommended page and selects it, the same way picking a recommendation in the client does. Your own rune pages are no longer overwritten, no free page slot is needed, and no "Kumanda: <champion>" page is created. If the client refuses a temporary page, the old behaviour (Kumanda page, new page, or the page you pick) is the fallback
- **No sleep during a match:** while the League client is in queue, ready check, champion select or a game, the computer doesn't go to sleep from inactivity (macOS `caffeinate -i`, Windows `SetThreadExecutionState`). The screen can still turn off. Released when the match ends or the client closes.

- **Launch League on macOS, launch progress:** when the Riot Client is already open (it starts at login on macOS), League is started through the Riot Client's local API; before, only the Riot Client window came up. If the Riot Client needs to start or sign in first, League starts once it is signed in. While the client isn't connected, `/api/state` reports `launch.stage` (`riot_client` / `sign_in` / `league`) so the app can show progress.

- **Pairing without a code:** tapping a computer in the app pairs at once when no other phone is connected. If a phone is already connected, the computer asks "Allow / Deny" (allowing disconnects the old phone). The 4-digit comparison code is gone.
- **Switch team in custom games:** `custom_switch_team` moves you to the other team (`409 TEAM_FULL` when it is full, `409 NOT_CUSTOM_LOBBY` outside custom lobbies). `lobby.switchTeam` tells the app the server supports it.
- **Lobby member actions:** the lobby leader can kick a player (`member_kick`), make them the owner (`member_promote`) and allow or stop their invites (`member_invite`). Others get `403 NOT_LEADER`. `lobby.memberActions` tells the app the server supports them; members include `canInvite`.
- **Launch League from the phone:** `POST /api/client/launch` starts the League client through the Riot Client when it isn't running (`launching` / `already_running` / `not_found`). Windows finds `RiotClientServices.exe` via `RiotClientInstalls.json`, the registry or the default folders; macOS via `/Users/Shared/Riot Games`. Needs phone app support.
- **Push by app state:** `POST /api/push/presence`; nothing is pushed while the app is in the foreground, a backgrounded app gets only the Live Activity when it is on (otherwise only the alert), a closed app gets nothing. Phones that never report an app state (app 1.6.0) keep the old behavior.
- **Custom notification sounds (iPhone):** match found, ban turn and pick turn notifications name their own sound (`kumanda_match.caf`, `kumanda_ban.caf`, `kumanda_pick.caf`), bundled in the app. Older apps play the default sound.
- **Notification fallback for Live Activities:** if a match found / ban turn / pick turn Live Activity update can't be delivered (stale token, relay rejected it, network), the regular notification is sent instead, so the player still hears about it.
- **Longer push tokens:** device and Live Activity tokens up to 256 bytes are accepted by the desktop app and the relay (Apple doesn't fix the length; Simulator tokens are 128 bytes and were rejected).
- **Notifications go to the connected phone only:** registering for notifications keeps only that phone (older phones and leftover tokens from reinstalls are dropped), registration follows the single-phone rule (`409 PHONE_BUSY`), and disconnecting the phone, letting a new phone replace it or creating a new access code clears all registrations.

## 1.6.4 - 2026-12-11

- The Windows updater waits for Kumanda to exit without opening a command window.
- The desktop app first checks for updates 30 seconds after startup, then every two hours.
- Shorten the Windows tray and macOS menu bar notifications and remove the autostart toggle from both menus. Existing startup preferences still apply.

## 1.6.3 - 2026-12-11

- **Pairing QR as a link:** the QR code now holds `https://kumanda.site/pair#...`; phones with the app open it directly, phones without it land on the store. Needs phone app 1.6.0 or newer.
- **Push relay:** without a local APNs key, alerts and Live Activity updates can go through the stateless relay at `https://push.kumanda.site` (`relay/`), running on Cloudflare Workers. The relay has been live since 2026-12-09, so relayed push is active.
- Live Activity state from client snapshots (queue, match found, accepted, ban, pick, waiting, locked, finalizing)

## 1.6.1 - 2026-12-07

- **Privacy:** the web interface no longer loads its fonts from Google Fonts; Inter and Marcellus ship with the app (`web/fonts/`, Latin, Greek, Cyrillic and Vietnamese), so the phone's browser talks only to your computer
- Privacy policy: new "Internet connections made by the desktop app" section (update check and download from GitHub, game mode names from CommunityDragon, demo images in the phone app); also published at https://kumanda.site/privacy.html
- Website: https://kumanda.site (download, privacy policy, terms, support); README and `docs/RIOT_APPLICATION.md` point there

## 1.6.0 - 2026-12-06

- **Swiftplay runes and spells:** `set_slot` takes optional `runes` (`"recommended"`, a rune page id, or `{perkIds, primaryStyleId, subStyleId}`) and `spells` (`[spell1, spell2]`); changing only the spells keeps the slot's runes. `lobby.slots` gives each slot's `keystone`, `keystoneIcon` and `secondaryIcon` instead of the client's raw perk string. `/api/runes?champion=&position=` gives recommended runes for any champion and role, also outside champion select
- **Swiftplay priority roles:** `lobby.scarcePositions` lists the roles the client wants covered (for example Support and Jungle); one of your two picks must be one of them (`QPPlayerScarcePositionCoverageRestriction`)
- **Fix (desktop):** the status rows have a fixed height, so a long phone name and the "Disconnect" button no longer make the window grow; long names end with "…" and show in full on hover
- Web champion select: banned champions are black and white like the client, with the ban mark in the middle

## 1.5.0 - 2026-12-06

- **Swiftplay picks:** in a Swiftplay lobby the client asks for two picks, each a role and a champion for that role, instead of a role preference. `/api/state` → `lobby.quickPlay`, `lobby.slots` (2 × `{position, championId, skinId, spell1, spell2}`) and `lobby.slotChampions` (owned, free and rented champions); the new `set_slot` command sets a slot's role and/or champion. Picking the other slot's role swaps the two roles, the same champion can't be in both slots, and the changed slot gets the client's suggested runes for that champion and role plus spells for the role (Smite in the jungle). Web lobby: "Roles and champions" rows with a role picker and a champion picker that only lists your champions and starts filtered by the slot's role; Find Match waits until both picks are set. Swiftplay lobby restrictions (`QPInvalidNumberOfPlayerSlotsRestriction`, `QPNonUniquePrimarySlot*`) and the new error codes are translated
- **Auto-accept works on its own:** the "accept found matches" switch in the Auto tab now works even while Auto mode (auto pick/ban) is off. Settings are saved as version 3; older settings (on disk or from an older app, which sends no `version`) carry over as `enabled and autoAccept`, so nobody starts auto-accepting without having turned it on, and new installs start with it off. Phone notifications mark the ready check as handled whenever auto-accept is on
- **Fix:** custom games were always created as Blind Pick, whatever pick type was chosen. The League client now takes the pick type from the queue (Blind 3100, Draft 3110, All Random 3120, Tournament Draft 3130), so `create_custom` and `change_pick_type` open the matching queue with its game type id; the lobby's pick type is also read from the queue first (lobbies created in the client itself are recognized)
- **Teamfight Tactics:** TFT modes (Normal, Ranked, Hyper Roll, Double Up) are listed in their own "Teamfight Tactics" group after Arena (`/api/queues` → `groupCode: "tft"`) instead of being mixed into LoL ranked/normal; TFT tutorials are hidden. The lobby says `lobby.tft` (8 places, no role picker) and the game status says `game.tft`. Pre-game analysis is not run for TFT games (`/api/analysis` → `status: "unsupported"`); the web game screen shows a short note instead of the team tables. Web lobby: 8-player TFT lobbies show two rows of four
- **Fix:** server combination tests (every game phase, every command, lobby and champion select shapes, pairing) found and fixed several crashes. `/api/state` no longer fails with `500` when the client sends `null` for the lobby's `gameConfig`/`localMember`, a custom team, or champion select `timer`/`actions`/`myTeam`/`theirTeam` (or an action without an id), and keeps documented types (`summoner.tag`, lobby `pos1`/`pos2`/`isLeader`, `readyCheck.response`) when fields are `null`; the in-game status no longer fails on a cut-off response or odd event data. `POST /api/action` with an empty body, `{}`, a non-object body or a `null` type returns `BAD_REQUEST` / `UNKNOWN_COMMAND` instead of `500`; a non-text message body or bot role is a `400` instead of `500`; a missing or empty `conversationId`, `invitationId` or `botUuid` and an invalid bot team are rejected instead of being sent to the client as `"None"`. An access key with non-ASCII characters gets `401 BAD_KEY` instead of `500`, and an invalid `Content-Length` gets `400` instead of a dropped connection. docs/API.md: `serverVersion`, `game` in `Reconnect`, and the missing error codes (`INTERNAL`, `PHONE_BUSY`, `PHONE_KICKED`, `PAIR_BUSY`, `PAIR_EXPIRED`, `QUIT_NOT_ALLOWED`)
- **Fix (web):** combination checks of the web UI (every demo screen × 22 languages × 320/375/768 px, sheets and flows with mocked actions, long names, RTL) found and fixed layout and text issues. On 320 px phones the champion select ban row overflowed the screen (the last ban slot was cut off, also in Arabic); teammate role labels ran under the swap button; bot difficulty text in custom lobbies spilled onto neighbouring cards; long role-picker captions (e.g. Greek, Hungarian) overlapped the chevron; long mode names in the lobby title and mode tiles and long inviter names could push past the edge; the "In queue" label could overflow. The skin picker header now shows the champion name even when skins load before the champion list, choosing the spell that is already in the slot no longer sends a request, and the "too many pending connection requests" error (`PAIR_BUSY`) is translated instead of showing the server's Turkish text
- **Fix (Auto mode):** combination tests of champion select found and fixed several cases. A teammate's hover or pick is no longer picked or banned; your own hover is no longer banned or counted as taken (it used to lock your second choice instead); during planning your own hover is no longer replaced; spells and runes are applied only after the pick is locked (not to a hovered champion); a failed lock is retried up to 3 times; the state resets after a dodge even when the next champion select has the same or no game id
- Custom games: pick type (Blind Pick, Draft Mode, All Random, Tournament Draft) for Summoner's Rift custom games. Asked when creating the game (`create_custom` → `pickType`, `/api/queues` → `pickTypes`) and shown in the lobby (`lobby.pickType` / `pickTypes`). The leader can change it in the lobby (`change_pick_type`): the client can't change a created lobby, so it is reopened with the same mode and the bots are added back; other players leave (the picker warns first)
- **Fix:** the Auto mode spell picker showed the spells of whatever mode the client had selected (for example only Flee and Flash); it now always lists Summoner's Rift spells (`/api/spells?mode=CLASSIC`)
- Auto mode: jungle picks with spells must include Smite (`AUTOPILOT_JUNGLE_NEEDS_SMITE`); the web picker keeps Smite in one of the slots
- Auto mode: old settings are no longer copied into every role; roles start empty (only the on/off and auto-accept switches carry over)
- **Auto mode per role:** each role (Top, Jungle, Mid, Bot, Support) has its own list of up to 3 picks and 3 bans, and every pick has its own summoner spells and runes (leave alone / recommended / a saved page). In champion select the list of the assigned role is used; modes without assigned roles (ARAM, blind pick, Arena…) only auto-accept. Settings are saved as version 2 (`autopilot_save` → `settings.roles`); older settings are migrated by copying the old lists, spells and runes into every role. An old app that sends the single-list format gets `AUTOPILOT_OLD_APP`. `/api/state` → `autopilot.firstPicks` gives each role's first pick, and `/api/autopilot` rune pages include `keystone` and `secondary` icons
- Web Auto tab: one expandable row per role with pick rows (champion → rune strip like champion select → two spells; tap any part to change it) and ban squares. The lobby strip just says "Otomatik" plus the first pick of your two lobby roles; tapping it opens that role
- Web champion select: the rune page button also shows the secondary rune tree next to the keystone
- Web champion select header: "you start bottom left / top right" removed; the blue/red badge is enough
- Web champion select: rune page on the left, summoner spells on the right; the "X locked in" bar after locking was removed
- Desktop: automatic updates. Kumanda checks GitHub releases at start and every 2 hours, downloads a newer version in the background, verifies its SHA-256 digest and installs it, then restarts. It waits while a phone is connected and the client is in the lobby, queue, ready check or champ select. The window shows the version and a short update note (`/api/desktop/info` → `version`, `update`). Off when running from source or with `KUMANDA_NO_UPDATE=1`
- Game mode names follow the phone's language (official Riot translations from CommunityDragon, cached per language), so an English League client no longer gives English mode names on a Turkish phone. Phones send `X-Kumanda-Lang`; without it, or if the names can't be fetched, the client's own names are used
- Play page: game modes are shown as a two-column card grid with an icon per mode (same as the app); single "Play" title
- **Fix (Windows):** an action could succeed but the phone still showed "Couldn't reach the server". Request bodies are now always read before replying (Windows reset the connection when a reply was sent first), and an unexpected error in an endpoint returns `500 INTERNAL` instead of dropping the connection. Details go to `error.log` in the data folder (no access key in it)
- Web: when the computer disconnects this phone (for example another phone was approved), the page goes back to the start screen with a "Disconnected from the computer" notice instead of staying on the old screen
- Desktop: a new pairing request opens the window and brings it to the front, even when Kumanda is minimized to the tray / menu bar
- Web lobby: the member and invite boxes all have the same width again (a chat CSS class with the same name overrode the team row's grid)
- Web: no toast after adding, changing or removing a bot; the Auto mode "Recent" log was removed; the Auto mode champion picker uses the same role icons + search row as champion select
- Web profile: the Connection section (computer name, server address) and the "same Wi-Fi" note were removed

## 1.4.0 - 2026-12-05

- Web: the language picker matches the phone app - "Phone language", "Client language" (follows the League client's
  language, remembered while the client is closed) and the individual languages
- README, CHANGELOG and docs are now in English

- Desktop: "Disconnect" button on the "Kumanda connected" row. A disconnected phone can't reconnect on its own (`409 PHONE_KICKED`); it reconnects from the phone with "Ask the computer" (`POST /api/desktop/phone-disconnect`)
- "Ask the computer" while another phone is connected: a confirmation dialog appears on the computer ("the currently connected device will be disconnected: …"); once allowed, the old phone drops and the new one connects. No code comparison for a paired phone (it knows the access key); brand-new devices that were never paired still get the 4-digit code. A browser opened from the computer's own LAN address doesn't count as a phone
- One phone at a time: while a phone is connected, another phone can't connect (`409 PHONE_BUSY`, the phone shows "Another phone is connected: iPhone 11"). If the connected phone sends no request for 10 s, the slot frees up; a new pairing approved on the computer replaces the old one. The app sends the device name in the `X-Kumanda-Device` header; in the browser the name is guessed from the User-Agent
- Desktop window: "Connected to League client: Fosforlu Kilot #EUW" (the signed-in player), and "Kumanda connected: iPhone 11" instead of the number of connected phones. The "Game status" row and the "Manual connection" section were removed. The language picker shows the name of the system language instead of "Automatic (system language)": "Automatic (English)", "Otomatik (Türkçe)"…
- **Fix:** on Turkish Windows, Kumanda crashed on startup with "Kumanda couldn't start" (the startup info couldn't be written to the console in cp1254 encoding, `UnicodeEncodeError`). Output is now always switched to UTF-8; the app opens even if the startup info can't be written
- The desktop window sizes its height to its content: no empty space or clipping; it grows when "Connect from the browser" / "Manual connection" is expanded and shrinks when collapsed (the page scrolls if it doesn't fit on screen)
- The "Notifications" (APNs key) section in the desktop window is hidden from regular users: it only appears if a key is already set up or when launched with `KUMANDA_DEV=1` (`/api/desktop/info` → `pushUi`)
- Queue penalties: queue lockout (dodge/leaver; time remaining, whose penalty), low priority queue (wait before the search starts), ranked restriction (number of normal games to play first), penalty warning awaiting acknowledgement on the computer, and account suspension are shown in a copper-colored warning on the home screen and in the lobby; "Find Match" is disabled while a queue lockout is active. The server sends a `penalty` field (only when there is a penalty). Warnings can't be acknowledged from the phone. Web: `?demo=penalty`
- Automatic discovery on the local network: the server announces itself via Bonjour (`_kumanda._tcp`), so the phone app finds the computer without scanning a QR code. The name of the phone that wants to connect and a 4-digit code appear in the computer window; no access key is handed out until "Allow" is pressed (`/api/hello`, `/api/pair-request`, `/api/desktop/pair-decide`). New dependency: `zeroconf`. Before pairing, the phone shows the name and profile icon of the player signed in to the client next to the computer (`/api/hello` → `summoner`, `/api/hello/icon`)
- Riot legal notice (README, web interface under Profile → bottom, 22 languages), `docs/PRIVACY.md` privacy policy (English + Turkish) and Riot Developer Portal application texts (`docs/RIOT_APPLICATION.md`); a "What Kumanda does and doesn't do" section in the README
- Desktop: closing the window (and minimizing it on Windows) doesn't quit Kumanda; it keeps running in the tray (in the menu bar on macOS); the first time it's hidden in a session, a notification says so. Clicking the icon brings the window back; the menu has "Open Kumanda", "Start when the computer starts" and "Quit" (on macOS ⌘Q also quits completely, and clicking the Dock icon opens the window)
- Desktop: Kumanda starts in the background (without a window) when the computer starts; on by default from the first launch, can be turned off from the menu, and the choice is saved. `HKCU\…\Run` on Windows, `~/Library/LaunchAgents/com.kumanda.server.plist` on macOS; packaged app only. New `--background` flag
- Desktop: Kumanda can't be opened twice; trying to open it again brings the running window to the front (instead of the "Kumanda may already be running" dialog)

## 1.3.0 - 2026-12-05

- **Fix:** when a friend hadn't returned to the lobby yet after a match, "Find Match" looked enabled and pressing it gave an INVALID_PLAYER error. The server now reports these players as a `PlayersNotReady` restriction: the button is disabled, the waiting player is marked red, and "Some players haven't returned to the lobby yet." is shown below
- **Fix:** chats read on the phone stayed unread in the client (the badge didn't go away). When a chat is opened, it is briefly made active in the client and marked as read; if a chat was open on the PC, it switches back to it
- Pre-game analysis: the client sometimes left a player out of the team list (4 of 5 in the analysis); the missing player is filled in from the champion select list, and their team is determined from in-game data (or else from the team that is short a player)
- Pre-game analysis is faster: teammates are prefetched during champion select; analysis starts as soon as the game starts without waiting for the phone; player data is remembered for 10 min (you and your premade friend load instantly); the request timeout dropped from 25 s to 8 s, and players that timed out are retried once after everyone else is done; finished players are shown immediately (pending ones have `pending: true`). Background analysis only runs if Kumanda was used in the last 15 min or notifications are on
- Champion select: the header underline shrinks toward the center with the remaining time (red during bans). The server sends the phase's total time as `timeTotal`; with older servers the app estimates the total from jumps in the timer
- ARAM champion select: an "Available champions" strip at the top (bench; priority ones highlighted, empty slots dashed up to 10). After locking in a champion, tapping a champion on the bench swaps it. The server added the `bench` field and the `bench_swap` command (`POST /lol-champ-select/v1/session/bench/swap/{id}`); `BENCH_CHAMPION_UNAVAILABLE` for a champion not on the bench
- New ARAM: the 2–3 champions offered at the start of selection are shown as large cards instead of the champion grid; tapping a card picks it (as in the client). The server added the `subset` (`GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list`) and `rerollsRemaining` fields and the `reroll` command (`POST /lol-champ-select/v1/session/my-selection/reroll`); `REROLL_NOT_ALLOWED` when no rerolls are left
- Web interface: `?demo=aram` preview
- Champion select: a name line on enemy rows - the real name if the client shows it (hidden names stay hidden), "Bot" for bots, otherwise "Enemy 1", "Enemy 2"… in order; teammate bots show as "Bot". The server adds `name`/`bot` to `theirTeam` and `bot` to `myTeam`
- Champion select: the header shows the phase depending on the state ("Ban phase", "Pick phase", "Your turn to ban/pick"); the server sends `currentActionType`
- Champion select: when it's your turn to ban, the highlights turn from gold to red (header line, timer, selected champion, "Ban" button)
- "Quit" from champion select in custom games (with confirmation; everyone returns to the lobby): `canQuit` and the `quit_champselect` command, `QUIT_NOT_ALLOWED` if not permitted
- **Fix:** adding a bot in a custom game gave `BAD_JSON_FORMAT`: the client doesn't accept an empty role. If no role is chosen, the first free role on the team is used
- Champion select: `hasBans`, `hasRunes`, `hasSpells` - the ban row is hidden in modes without bans (blind pick, ARAM, custom game), and the runes button and spell boxes are hidden in modes without runes/spells (Arena, Swarm)
- **Fix:** in ranked champion select, the names of teammates with visible names (`nameVisibilityType: UNHIDDEN`) weren't shown; now they are. Names Riot hides (`HIDDEN`) aren't shown
- The web interface now matches the app's look and behavior (parity report): tabs only switch, panels have no "Close", the open chat is kept; buttons are locked while a request is in progress; invitations and the autopilot strip only in mode select and the lobby; in Autopilot, a 3-slot pick/ban list and a rune selection panel; Connection, Settings (language) and App (version, licenses) sections in Profile; teammates' spells, role icons and a new swap menu in champion select; loading/error states and "Try again"; "computer" instead of "Mac" in texts (22 languages)
- `/api/state` also sends the server version (`serverVersion`)
- Fix: the Arabic language file couldn't load because of a syntax error

- Web interface: removed the "X skins you don't own are hidden" note below the skin list
- Web interface: banned champions stay in the list but are shown with a red strike and a ban mark, and can't be selected

## 1.2.3 - 2026-12-02

- Desktop: if the window can't open (e.g. WebView2 / .NET missing on Windows), the app doesn't crash; the server keeps running and the screen opens in the default browser. Closing the message box is enough to quit
- Desktop: on an unexpected crash, a clear message is shown and the error is written to `crash.log` in the data folder
- CI: the packaged app is actually run with `--self-test` (Windows and macOS); if the check fails, the release isn't published

## 1.2.2 - 2026-12-02

- **Fix (broken in 1.2.0):** the server connected to the Riot Client instead of the League client; every request to the client got `404 Invalid URI format` (including creating custom games), and the desktop window always showed the game status as "Home". Now only the `LeagueClientUx` process is used
- Removed the "Open web interface" button from the desktop window (replaced by the "Connect from the browser" section)

## 1.2.1 - 2026-12-02

- Windows: the server crashed on output containing Turkish characters when run from a terminal (console encoding); output is now UTF-8

## 1.2.0 - 2026-12-02

- Profile icons: `/api/state` `summoner.icon`, `fromIcon` in invitations, `icon` in chats/messages/recent players/analysis; profile pictures everywhere in the web interface
- Desktop window: "Connect from the browser" section - the web interface's QR code; when scanned with the phone camera, Kumanda opens in the browser without installing an app, and the link can be copied (22 languages)
- Windows: the League client is found via PowerShell (`ps` wasn't available; if the game was installed outside the default folder, the client was never found), the lockfile is read from the client's own folder; no console window opens during the search; while the client is closed, the search runs every 3 s
- Web interface: in champion select, the spells and runes row only appears after the champion is locked in
- Web interface: removed the separate "In queue" screen; in the lobby, the "Find Match" button turns into the search status (elapsed time, estimated time, tap to cancel)
- The loading screen no longer counts as "game started": game start is detected from the in-game `GameStart` event; the time spent on the loading screen (`loadingSeconds`) is sent
- Desktop window has a fixed size; resizing and full screen are disabled (on macOS the green button is inactive and View > Enter Full Screen is removed)
- iPhone notifications (APNs, contract v1): match found, ban turn, pick turn; if autopilot will handle it,
  a `*_AUTO` body. Events are detected in the autopilot loop (no second LCU query), and the same event is never sent twice
- `POST /api/push/register`, `POST /api/push/unregister`, `GET /api/push/status`; registrations in `push_devices.json`,
  devices for which APNs returns `410` / `BadDeviceToken` are removed
- "Notifications" section in the desktop window: .p8 key, Key ID, Team ID, registered devices, test notification, error status (22 languages)
- Windowless server: `--apns-key`, `--apns-key-id`, `--apns-team-id`
- New dependencies: `httpx[http2]`, `cryptography` (without them the server still starts, with notifications disabled)

## 1.1.1 - 2026-11-30

- On Windows, the user data folder path is built following the platform's conventions (the Windows build was failing tests)

## 1.1.0 - 2026-11-30

- Desktop app (`kumanda_desktop.py`, Kumanda.app / Kumanda.exe via PyInstaller): pairing QR code,
  computer name, client / connected phone / game status, "Generate new code", "Open web interface", 22 languages
- QR pairing contract v1 (`kumanda://pair?...`), `GET /api/pair-info`, `/api/state` → `serverName`
- Local network address selection: default route first, virtual adapters skipped
- `python3 server.py` also prints the pairing address and QR code to the terminal; `--port` option
- In the packaged app, data lives in the user folder; when running from source it stays in the repository folder, and the key is carried over
- GitHub Actions: macOS and Windows builds on version tags

## 1.0.0 - 2026-11-30

First release.

- HTTP server bridging to the League client's local API (LCU); protected by an access key
- Lobby, queue, match accept, champion select (hover/lock in/ban, swaps, spells, runes, skins),
  chat and invitations, custom game bots, pre-game analysis, autopilot running on the server side
- Language-independent codes (errors, modes, labels, notices, autopilot logs) and the client's language
- Fallback web interface opened in the browser: 22 languages (Arabic right-to-left), a single swap button, simple recommended rune cards
