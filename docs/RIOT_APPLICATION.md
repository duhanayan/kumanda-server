# Riot Developer Portal — product application texts

This file contains ready-made texts for registering Kumanda as a product on the
[Riot Developer Portal](https://developer.riotgames.com/) (and for requesting a Production API key later).

**How to use:**

1. Sign in to the portal with your Riot account → **Register Product** → as the product type, start with a
   **Personal API Key** (enough for now, since the Riot Web API isn't used yet); once Riot Sign-On and the spectator
   features are ready, apply for a **Production API Key**.
2. Paste the box under each heading below (the text inside ```` ``` ````) as is into the form field with the same
   name. Fill in any bracketed placeholders (`[...]`) before submitting.
3. Prepare the images in the "Screenshots" list and attach them to the application.
4. Before applying: the legal notice in the README, the legal notice under Profile in the web interface, the
   website (https://kumanda.site) and its privacy policy and terms pages must be live.

---

## Product name

```
Kumanda
```

## Product URL

```
https://kumanda.site
```

Source code (if asked):

```
https://github.com/duhanayan/kumanda-server
```

Privacy policy URL (if asked):

```
https://kumanda.site/privacy.html
```

Terms of use URL (if asked):

```
https://kumanda.site/terms.html
```

## Product type / category

```
Companion app (desktop + mobile) — League of Legends client remote control
```

## Short description

```
Kumanda is a free, open-source phone remote for the League of Legends client. A small desktop app on the player's own PC talks to the local League client and lets the player manage lobby, queue, ready check, champion select, runes, friends and chat from their phone over the local network.
```

## Detailed description

```
Kumanda lets a player control their own League of Legends client from their phone, so they can step away from the desk while queueing or during champion select without missing a match.

It has three parts:
- Desktop app (Python + pywebview, macOS and Windows, downloaded from https://kumanda.site / GitHub Releases, updates itself). It runs on the player's own PC, connects to the League client's local API (LCU) on 127.0.0.1 using the per-session credentials the client itself provides, and serves a small web UI and JSON API on the local network (port 8765).
- Phone app (Flutter, iOS and Android; not yet in the stores) and a browser-based web UI. Both pair with the desktop app by scanning a QR code that contains a shared access key, then talk to it directly over Wi-Fi. The phone app also has a demo mode with sample data (no PC or League client needed), so store reviewers and curious players can try it.
- No backend: there are currently no Kumanda servers, accounts or analytics.

Features:
- Lobby and queue: create lobbies (League of Legends and Teamfight Tactics queues), change mode and role preferences, Swiftplay picks (two roles, a champion for each), custom games with pick type (blind, draft, all random, tournament draft), start/stop matchmaking, invite friends, custom-game bots.
- Ready check: accept or decline from the phone, or turn on auto-accept.
- Champion select: hover, pick, ban, trades/swaps, ARAM bench, summoner spells, rune pages and skins — the same actions the client menus offer.
- Friends and chat: friend list, direct messages, lobby chat, invitations.
- Pre-game player analysis: rank, recent games and champion mastery of the players in the user's own match, using only data the League client itself already shows to the player. Hidden names stay hidden.
- Live game status: from the official Live Client Data API (127.0.0.1:2999), showing only the user's own team view.
- End of game: play again in the same mode.
- Optional "auto mode": per role (top, jungle, mid, bot, support), the player's own preset picks, bans, runes and spells are applied in the client's champion select menus only. Auto-accept is a separate switch.
- Teamfight Tactics: only queue and lobby control; Kumanda shows no TFT in-game data or analysis.

What Kumanda does NOT do:
- It does not reveal any information the player could not normally see (no hidden names, no enemy data beyond what the client shows).
- It does not dodge or help dodge champion select.
- It does not automate, read memory of, inject into or interact with the game itself in any way. Auto mode only acts in pre-game client menus, exactly like the player clicking them.
- It does not provide enemy summoner spell timers, jungle timers or any other in-game timers or advantages.
- It does not collect or transmit any personal or game data off the user's own network.

Kumanda is free with no ads, no paid tiers and no in-app purchases. Website: https://kumanda.site — source code: https://github.com/duhanayan/kumanda-server
```

## How does your product use the League Client API (LCU)?

```
The desktop app finds the running League client on the same PC (from the LeagueClientUx process arguments, or the client's lockfile as a fallback) to get the local port and per-session token, then calls the LCU REST API on 127.0.0.1 only. It uses the same endpoints the client UI uses for: gameflow phase, lobby (create, queue selection, position preferences, Swiftplay player slots, invitations, bots), matchmaking search and ready-check accept/decline, champion select session (hover/pick/ban actions, trades, swaps, ARAM bench swap, reroll, summoner spells, skins), perks/rune pages, friends and chat, and the end-of-game screen. Champion/rune/spell assets come from the client's local game data.

During a game it reads only the official Live Client Data API (https://127.0.0.1:2999/liveclientdata) to show game status and the user's own team view.

The LCU credentials never leave the PC. Phone/web clients authenticate to the desktop app with a separate random access key exchanged by QR code; they never see or use the LCU token. Kumanda never exposes the LCU itself to the network: the desktop app only offers its own limited set of actions.
```

## Policy compliance

```
Kumanda is designed to comply with Riot's General Policies, the Game Integrity policy and the "Legal Jibber Jabber" requirements:

- No hidden information: Kumanda only shows data the League client or Live Client Data API already shows to the player. Names Riot hides in champion select (nameVisibilityType HIDDEN) stay hidden. No enemy tracking (e.g. enemy wait times, enemy spell or jungle timers).
- No dodging: Kumanda has no dodge feature and no feature that helps a player avoid a game. "Quit" is only offered in custom games, where the client itself offers it.
- No in-game automation: Kumanda never interacts with the game process — no input simulation, memory reading, injection or overlays. Optional auto mode only applies the player's own presets in pre-game client menus (accept, pick, ban, runes, spells), the same actions a player performs by clicking.
- No competitive advantage: no timers, no de-anonymization, no scouting beyond what the client displays. Pre-game analysis is limited to players in the user's own match and data the client already exposes.
- Free core features: everything is free, open source, no ads, no paywalls, no in-app purchases.
- Legal boilerplate: the required "isn't endorsed by Riot Games" notice is shown in the README, the privacy policy and in the app UI (Profile screen), in 22 languages.
- Branding: Kumanda uses its own name and icon and does not use Riot logos or imply official endorsement.
- Privacy: no accounts, no analytics; no personal or game data leaves the user's local network.
- Respect for players: no feature to harass, spam or mass-message; chat and invites are the same single actions the client provides.
```

## Data and privacy statement

```
Kumanda collects no personal data. There are no Kumanda accounts, analytics, ads or cloud servers. The desktop app runs on the user's own PC and communicates only with the local League client (127.0.0.1) and the user's paired phone or browser on the same local network. The only internet requests are the desktop app's update check and download from GitHub, and official game mode name translations from CommunityDragon (a public game data mirror); they carry no personal or game data. The pairing access key and settings are stored locally on the PC and phone. The phone camera is used only to scan the pairing QR code. Optional iPhone push notifications are sent from the user's own PC via Apple APNs, using an APNs key the user provides; the push token is stored only on the user's PC.

Planned: a small relay so push notifications work without the user's own APNs key, and opt-in crash reports. The relay would receive only the event type (for example "match found") and the phone's push token; crash reports would be sent only after the user agrees, with names, IP addresses and keys removed. This privacy statement and PRIVACY.md will be updated before either ships.

If Riot API features are added (see below), Riot Sign-On will be used only to identify the user's own account; the small backend will cache only public game data needed to render the user's own profile and match history, will not sell or share data, and will delete cached data on request or after inactivity.

Privacy policy: https://kumanda.site/privacy.html
```

## Planned Riot API usage

```
Today Kumanda does not use the Riot Web API and has no API key; all data comes from the local League client.

Planned (optional, opt-in) features that need the Riot API, served through a small Kumanda backend that holds the key server-side (the key is never shipped in the app):

1. Riot Sign-On (RSO): the user signs in with their Riot account so the phone app can show their own data when the PC is off.
2. Profile and match history when the PC is off: the user's own rank, recent matches and champion mastery.
3. Friend's live game: when a friend is in game, show that game's public spectator data (champions, teams, game mode, duration) — the same information the client's spectate feature exposes.
4. Server status: show League server status/incidents for the user's region.

Endpoints:
- account-v1: /riot/account/v1/accounts/me (RSO), /riot/account/v1/accounts/by-puuid/{puuid}, /riot/account/v1/accounts/by-riot-id/{gameName}/{tagLine}
- summoner-v4: /lol/summoner/v4/summoners/by-puuid/{puuid}
- league-v4: /lol/league/v4/entries/by-puuid/{puuid}
- match-v5: /lol/match/v5/matches/by-puuid/{puuid}/ids, /lol/match/v5/matches/{matchId}
- champion-mastery-v4: /lol/champion-mastery/v4/champion-masteries/by-puuid/{puuid}/top
- spectator-v5: /lol/spectator/v5/active-games/by-summoner/{encryptedPUUID}
- lol-status-v4: /lol/status/v4/platform-data

Expected rate needs:
- Requests are user-initiated (opening a profile, match history or a friend's live game); there is no crawling or bulk collection.
- Responses are cached server-side (e.g. match details indefinitely, rank/mastery for ~10 minutes, status for ~5 minutes, live game for ~30 seconds).
- Estimated per active user: ~20–40 requests when opening history (1 ids + up to 20 match details, mostly cache hits afterwards), a few requests per live-game check.
- Initial user base is small (hundreds of users); the default Production limits are expected to be sufficient. We will request increases only with usage data.
```

## Monetization

```
Free. No ads, no subscriptions, no in-app purchases, no paid features. Open source.
```

## Legal notice shown in the product

```
Kumanda isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
```

## Screenshots to attach (placeholders)

Images to prepare (phone screens + desktop window):

- [ ] `01-desktop-pairing.png` — desktop window: pairing QR code, client and connected phone status
- [ ] `02-phone-modes.png` — game mode selection on the phone
- [ ] `03-phone-lobby.png` — lobby: team, role preferences (or Swiftplay picks), lobby chat, "Find Match"
- [ ] `04-phone-ready-check.png` — "Match found" accept/decline screen
- [ ] `05-phone-champ-select.png` — champion select (with an example where hidden names stay hidden)
- [ ] `06-phone-runes.png` — rune page / spell selection
- [ ] `07-phone-analysis.png` — pre-game analysis (only players in the user's own match)
- [ ] `08-phone-friends-chat.png` — friends and chat
- [ ] `09-phone-autopilot.png` — auto mode settings per role and the auto-accept switch (client menus only)
- [ ] `10-phone-profile-legal.png` — Profile screen: legal notice visible
