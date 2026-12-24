# fakeclient: a fake League of Legends client

A program that behaves like the League client's local API ("LCU", the HTTPS server of `LeagueClientUx`) towards the
desktop app. The real client cannot run on a build machine or in a virtual machine (anti-cheat), so until now nothing
tested `server.py` end to end. With the fake the desktop's real code runs against something that answers, announces
events and moves through a game like the client does: on macOS, Linux and a plain GitHub Windows runner.

It is built from recordings of a real client (`data/recorded/`, made with `record.py` and `explore.py`, personal
data replaced by `sanitize.py`) and from the client's own API description (3601 types), and it is checked against
those recordings by `tests/test_fakeclient_conformance.py`.

No dependency besides the standard library and `cryptography` (already a dependency of the desktop app).

## The whole app against it

`scripts/e2e_fake_client.py` starts the desktop app as a program (`--app <executable>` for the packaged app,
`--source` for `kumanda_desktop.py`), a fake client beside it, and plays the phone over the app's own API: pairing,
a ranked lobby, roles, queue, ready check, a draft champion select with a ban and a pick, loading, the running game,
the end of game screen, play again, and the client closing and reopening. Nothing in the app is patched: it finds
the fake with its own discovery. The workflow `tests.yml` runs it against the packaged Windows app on every pull
request, on both Windows runner families. The fake's in-game data service uses port 2999 there, the fixed port the
app reads, so no real game may be running on the same computer.

## Stress run

`scripts/stress_fake_client.py [--seconds 120] [--seed 1] [--auto]` runs the desktop's real HTTP server and its background
loops in this process against a fake that misbehaves: several "phones" read every route and send commands (sensible
and nonsense) at once, while the fake is moved through its phases out of order, answers errors, stalls, and is
replaced by another client every few seconds. The rule it checks: the phone API never answers 500, no request
handler raises and the background loops catch no exception (`--auto` turns auto mode on so its loop acts too). It is not part of the unit tests (minutes, random); run it after changes to state building, caching,
locks or the request handler. It listens on a free port of its own (never the app's port) and leaves the computer's
sleep settings alone.

## Files

| File | What |
|---|---|
| `world.py` | `World`: the simulated client, put together from the areas below; settings, state dump, static answers |
| `core.py` | routing (`@route`), the client's error bodies, events, request log, unknown paths, injected faults |
| `lobby.py` | lobby, roles, quick play slots, custom games and bots, members, invitations, queue, ready check, penalties |
| `champselect.py` | champion select: blind, draft, tournament draft, ARAM; hover, lock, swaps, bench, reroll, skins, spells |
| `game.py` | game flow phase and session, the game (launch, loading, running, reconnect), end of game, in-game answers |
| `perks.py` | rune pages, the client's temporary pages, recommendations |
| `social.py` | the player, other summoners, friends, chat |
| `clock.py` | the world's clock: real time, faster, frozen, stepped |
| `schema.py` | empty resources from the client's API description |
| `seed.py` | starting data lifted from the recordings (catalogs, one example of each object) |
| `httpd.py` | `FakeClient`: HTTPS server, password, kept connections, the WebSocket event stream |
| `live.py` | the in-game data service (port 2999 on a real computer) |
| `control.py` | the control API `/__fake/...` |
| `process.py` | `FakeProcess`: the fake as a separate process that the desktop's discovery finds |
| `testing.py` | `Api` (a connection to a fake) and `Desktop` (points the desktop's `server` module at a fake) |
| `replay.py`, `compare.py` | replaying a recorded walk and comparing answers, for the conformance tests |
| `record.py`, `explore.py`, `sanitize.py`, `recorded.py` | the recording tools and the reader of the recordings |

## Running it

In a test, in the same process (fast, and the test can call the world directly):

```python
from fakeclient.httpd import FakeClient
from fakeclient.world import World
from fakeclient.testing import Desktop

fake = FakeClient(world=World(mode="real", rate=0)).start()   # rate 0: the clock only moves when the test steps it
with Desktop(server, fake):                                    # the desktop's own discovery code finds the fake
    server.do_action({"type": "create_lobby", "queueId": 420})
    server.do_action({"type": "search_start"})
    fake.world.match_found()                                   # what other players and time do is up to the test
    fake.world.advance(12)
    state = server.build_state()
fake.stop()
assert fake.world.unknown_paths() == []                        # the desktop asked nothing the fake does not know
```

As a program:

```
python -m fakeclient run [--app-port=N] [--remoting-auth-token=T] [--live-port=2999] [--mode=real|fixed]
                         [--rate=1.0] [--lockfile=FOLDER] [--ready-file=PATH] [--no-live]
python -m fakeclient routes      # prints the endpoint table below
```

`run` serves until Ctrl+C or `POST /__fake/shutdown`. The password is never printed; it is in the process arguments
(where the desktop reads it) or in the ready file.

As a separate process that the desktop's unpatched discovery finds (`fakeclient.process.FakeProcess`, used by
`tests/test_fakeclient_process.py`):

- macOS and Linux: the desktop reads `ps -A -o args=` and takes the line with `LeagueClientUx` and `--app-port=`.
  The fake is started as `python -m fakeclient run --ux-name=LeagueClientUx --app-port=N
  --remoting-auth-token=T`: its own arguments are that line.
- Windows: the desktop lists processes by image name and reads the `lockfile` next to `LeagueClientUx.exe`, whose
  pid must be a running League process (`windows_fast_find`). So the fake has to be a process with that image name.
  `process.windows_client_folder` copies the Python interpreter as `LeagueClientUx.exe` into a new temporary folder,
  with the interpreter's DLLs and a `pyvenv.cfg` that points at the real installation (what a virtual environment
  does), so the copy finds its standard library; installed packages come through `PYTHONPATH`. The fake writes the
  lockfile there itself (`--lockfile`) with its own pid and removes it when it stops. This was chosen over a
  PyInstaller build because it needs nothing installed on the runner and takes milliseconds instead of a build
  step. Not yet run on Windows: it was written on macOS, the first CI run on a Windows runner is its test.

While a fake process runs, a real desktop app on the same computer sees it as a League client too. The process
tests keep it in phase None and running for a few seconds only. Never use port 2999 or 8765 in tests.

## Modes

- `real` (default): the real client's behavior, quirks included (list below).
- `fixed`: `cancel-champ-select` works as the desktop expects (everyone is back in the lobby, the search is gone,
  nothing starts later). For testing a fix of the desktop both ways.

Set with `World(mode=...)`, `world.configure(mode=...)`, `--mode`, or `POST /__fake/configure`.

## The clock

Every timer runs on the world's clock (`clock.py`). `rate` is world seconds per real second: 1 is real time, 400
makes a 12 s ready check take 30 ms, 0 freezes it. `world.advance(seconds)` steps the clock and runs every timer
that became due before it returns, so a test can read the state right after. Durations are in `world.timings`
(seconds; change with `configure(timings={...})`): `aram_finalization` 45, `aram_pick` 15, `ban` 30, `blind` 90, `champ_select_after_ready` 1, `custom_finalization` 10, `finalization` 30, `game_launch` 3, `game_starting` 1, `loading` 15, `others_accept` 1, `others_act` 2, `pick` 30, `planning` 20, `pre_end_of_game` 2, `ready_check` 12, `reconnect_until_end` 240, `reveal` 3, `swap_answer` 1, `waiting_for_stats` 2. Only `blind`, `custom_finalization`,
`aram_pick` and `aram_finalization` come from real sessions (the recording and `tests/fixtures/champselect_*.json`),
and `reconnect_until_end` from the note about the real game; the others are plausible values.

Champion select timers are stamped with the real wall clock (`internalNowInEpochMs`), like the real client, because
the desktop subtracts its own clock from it.

## Endpoints

"recording": the answer is compared with the real client's by the conformance test (every step of the recorded
walk). "(from the API description)": never recorded; field names and types come from the client's type list, the
behavior from the desktop's notes and tests. "(unverified)": the status or error body is a guess.

| Method | Path | What it does | Checked against |
|---|---|---|---|
| GET | `/lol-champ-select/v1/all-grid-champions` | The champion grid (served as recorded; the selection marks in it are not kept up to date). | recording |
| GET | `/lol-champ-select/v1/bannable-champion-ids` | Champions that may be banned now. (The real client answered [] right after a blind pick started and the full list a few seconds later.) | recording |
| GET | `/lol-champ-select/v1/current-champion` | The locked champion's id, 0 before. | recording |
| GET | `/lol-champ-select/v1/disabled-champion-ids` | Champions switched off for this game (none). | recording |
| GET | `/lol-champ-select/v1/pickable-champion-ids` | Champions the player may pick now. | recording |
| GET | `/lol-champ-select/v1/session` | The champion select; 404 "No active delegate" outside one (and while a cancelled custom one runs on unseen). | recording |
| PATCH | `/lol-champ-select/v1/session/actions/{id}` | `{championId}` hovers (in the planning phase: shows the pick intent); with `completed: true` it locks the pick or ban. 204. | recording |
| POST | `/lol-champ-select/v1/session/actions/{id}/complete` | Answers 204 and does nothing (seen on the real client by the desktop's authors; locking needs PATCH with `completed: true`). | (unverified) |
| POST | `/lol-champ-select/v1/session/bench/swap/{championId}` | ARAM: takes a champion from the bench. 204; for a champion the player does not own also 204, and nothing happens. | (from the API description) |
| GET | `/lol-champ-select/v1/session/my-selection` | The player's own cell. | recording |
| PATCH | `/lol-champ-select/v1/session/my-selection` | Sets `spell1Id` and `spell2Id`, `selectedSkinId`, `wardSkinId`. 204. | recording |
| POST | `/lol-champ-select/v1/session/my-selection/reroll` | ARAM: trades the champion for a random one; the old one goes to the bench. 204. | (from the API description) |
| GET | `/lol-champ-select/v1/session/timer` | Timer of the running phase. | recording |
| GET | `/lol-champ-select/v1/session/trades` | Gone from the client: 404 "Invalid URI format" (the session still has a `trades` list; requests go to champion-swaps). | recording |
| POST | `/lol-champ-select/v1/session/trades/{id}/{op}` | Gone from the client: 404, like GET. | (unverified) |
| GET | `/lol-champ-select/v1/session/{kind}` | Swap offers by kind: champion-swaps, pick-order-swaps, position-swaps. | recording |
| POST | `/lol-champ-select/v1/session/{kind}/{id}/{op}` | Swap with a teammate: op is request (answers the swap), accept, decline or cancel (204). | (from the API description) |
| GET | `/lol-champ-select/v1/skin-carousel-skins` | Skins of the locked champion; [] before a champion is locked and outside champion select. | recording |
| GET | `/lol-champion-mastery/v1/{puuid}/champion-mastery` | Champion mastery (the recorded player's, for every puuid). | recording |
| GET | `/lol-champions/v1/owned-champions-minimal` | Every champion with the player's ownership. | recording |
| GET | `/lol-chat/v1/conversations` | Open conversations with their last message and unread count. | recording |
| DELETE | `/lol-chat/v1/conversations/active` | Closes the open conversation. 204. | (from the API description) |
| GET | `/lol-chat/v1/conversations/active` | The conversation open in the client; 404 when none is. | recording |
| PUT | `/lol-chat/v1/conversations/active` | Opens a conversation, which marks it read. 204. | (from the API description) |
| GET | `/lol-chat/v1/conversations/{id}/messages` | Messages of a conversation. | recording |
| POST | `/lol-chat/v1/conversations/{id}/messages` | Sends a chat message; answers the message. | (from the API description) |
| GET | `/lol-chat/v1/friend-groups` | Friend groups. | recording |
| GET | `/lol-chat/v1/friend-requests` | Not on this client version: 404 "Invalid URI format". | recording |
| GET | `/lol-chat/v1/friends` | The friend list. | recording |
| GET | `/lol-chat/v1/me` | The player's chat presence. The `lol` part follows the game flow (status, queue, mode). Its party fields (`pty`, `ptyType`) appear on the real client some time after a lobby was opened and are not simulated. | recording |
| GET | `/lol-end-of-game/v1/eog-stats-block` | Stats of the game just played; 404 when there are none. | recording |
| POST | `/lol-end-of-game/v1/state/dismiss-stats` | Closes the end of game screen: phase None. 204. | (from the API description) |
| GET | `/lol-game-data/assets/{path*}` | Game data. The six JSON files the desktop reads are served as recorded; every image path answers a tiny valid PNG, JPEG or SVG (by extension); anything else 404. | recording |
| GET | `/lol-game-queues/v1/queues` | Every queue with its availability. | recording |
| GET | `/lol-gameflow/v1/availability` | `Available` in phase None, else `InGameFlow`. | recording |
| POST | `/lol-gameflow/v1/early-exit` | Leaving a running game early. Refused in a custom game: 500 with REMOVAL_NOT_ALLOWED in the message (the exact text is unverified). | recording |
| GET | `/lol-gameflow/v1/gameflow-phase` | The phase, as a JSON string. | recording |
| POST | `/lol-gameflow/v1/reconnect` | Starts the game program again from phase Reconnect. 204. | (from the API description) |
| GET | `/lol-gameflow/v1/session` | Queue, map and game data of what the player is in; 404 in phase None. | recording |
| GET | `/lol-leaver-buster/v1/notifications` | Leaver buster notices waiting to be acknowledged. | recording |
| GET | `/lol-leaver-buster/v1/ranked-restriction` | Ranked restriction; 404 "Restrictions not enabled" without one. | recording |
| GET | `/lol-lobby-team-builder/champ-select/v1/session` | The same session under the team builder's path (the client announces both). | (from the API description) |
| GET | `/lol-lobby-team-builder/champ-select/v1/subset-champion-list` | ARAM: the champions offered to the player; [] in other modes; 404 outside champion select. | recording |
| GET | `/lol-lobby-team-builder/v1/matchmaking` | The team builder's view of the search. It keeps the last queue id and ready check state after the search is gone. | recording |
| POST | `/lol-lobby/v1/lobby/custom/bots` | Adds a bot. 204; 400 NO_BOTS_CONFIGURED_FOR_MAP on a map without bots. | recording |
| POST | `/lol-lobby/v1/lobby/custom/bots/{summonerInternalName?}/{botUuid}` | Changes a bot. 204; 400 BAD_REQUEST when the name part of the path is empty. | recording |
| DELETE | `/lol-lobby/v1/lobby/custom/bots/{summonerInternalName?}/{botUuid}/{teamId}` | Removes a bot. 204; 400 BAD_REQUEST when the name part is empty (as on the update path). | (unverified) |
| POST | `/lol-lobby/v1/lobby/custom/cancel-champ-select` | Leaves a custom game's champion select. 204. In real mode the phase goes to None but the search stays in state Found and the champion select runs on unseen; in fixed mode everyone is back in the lobby. | recording |
| POST | `/lol-lobby/v1/lobby/custom/start-champ-select` | Starts a custom game's champion select. Always 200 with `{success, failedPlayers}`; `success: false` while an earlier search still exists. | recording |
| GET | `/lol-lobby/v1/lobby/members/localMember/player-slots` | The two quick play slots; in other lobbies two empty slots that carry the role preferences; [] outside a lobby. | recording |
| PUT | `/lol-lobby/v1/lobby/members/localMember/player-slots` | Replaces the quick play slots. 204. | (from the API description) |
| POST | `/lol-lobby/v2/eligibility/party` | Queue eligibility of the party (not simulated: an empty list). Listed because GET on it answers 405 in the recordings. | recording |
| DELETE | `/lol-lobby/v2/lobby` | Leaves the lobby (and a running search). 204, also without a lobby (that case is unverified). | recording |
| GET | `/lol-lobby/v2/lobby` | The lobby; 404 LOBBY_NOT_FOUND outside one. | recording |
| POST | `/lol-lobby/v2/lobby` | Opens a lobby for a queue, or a custom game lobby (`customGameLobby`). 400 INVALID_REQUEST_FOR_PRODUCT for a queue this client cannot open. | recording |
| GET | `/lol-lobby/v2/lobby/custom/available-bots` | Bot champions of the custom lobby last opened: the list for Summoner's Rift, [] for a map without bots; not cleared when the lobby is left. | recording |
| GET | `/lol-lobby/v2/lobby/invitations` | Invitations sent from this lobby (the own entry included). | recording |
| POST | `/lol-lobby/v2/lobby/invitations` | Invites players: the list comes back with a state each (`Pending`, or `Error` for someone who cannot be invited). | (from the API description) |
| DELETE | `/lol-lobby/v2/lobby/matchmaking/search` | Cancels the queue. 204. It does NOT remove the search a cancelled custom champion select left behind. | recording |
| POST | `/lol-lobby/v2/lobby/matchmaking/search` | Starts the queue. 204. With a queue lockout: 400 and the error appears in search-state (status and body unverified). | (from the API description) |
| GET | `/lol-lobby/v2/lobby/matchmaking/search-state` | Search state with the errors of the last queue attempt (queue lockout) and low priority data. | recording |
| GET | `/lol-lobby/v2/lobby/members` | Human members of the lobby. | recording |
| PUT | `/lol-lobby/v2/lobby/members/localMember/position-preferences` | Sets the two role preferences. 201 without a body. (GET answers 405, recorded.) | recording |
| POST | `/lol-lobby/v2/lobby/members/{summonerId}/grant-invite` | Lets a member invite others. | (from the API description) |
| POST | `/lol-lobby/v2/lobby/members/{summonerId}/kick` | The leader removes a member. 200 with the id. | (from the API description) |
| POST | `/lol-lobby/v2/lobby/members/{summonerId}/promote` | The leader hands the lobby over. | (from the API description) |
| POST | `/lol-lobby/v2/lobby/members/{summonerId}/revoke-invite` | Takes that permission back. | (from the API description) |
| POST | `/lol-lobby/v2/lobby/team/{team}` | Moves the player to TEAM1 or TEAM2 of a custom lobby. 204. | (from the API description) |
| POST | `/lol-lobby/v2/play-again` | After a game: back to a lobby of the same queue. 204. | (from the API description) |
| GET | `/lol-lobby/v2/received-invitations` | Invitations from other players. | recording |
| POST | `/lol-lobby/v2/received-invitations/{invitationId}/accept` | Joins the inviter's lobby. 204. | (from the API description) |
| POST | `/lol-lobby/v2/received-invitations/{invitationId}/decline` | Declines an invitation. 204. | (from the API description) |
| GET | `/lol-match-history/v1/games/{gameId}` | One finished game in full (the recorded one, for every id). | recording |
| GET | `/lol-match-history/v1/products/lol/{puuid}/matches` | Match history (the recorded player's, for every puuid; `begIndex` and `endIndex` are not applied). | recording |
| GET | `/lol-match-history/v1/recently-played-summoners` | Players of the last games. | recording |
| GET | `/lol-matchmaking/v1/ready-check` | The ready check of the search; 404 without a search. | recording |
| POST | `/lol-matchmaking/v1/ready-check/accept` | Accepts the match. 204. | (from the API description) |
| POST | `/lol-matchmaking/v1/ready-check/decline` | Declines the match: out of the queue, back in the lobby. 204. | (from the API description) |
| DELETE | `/lol-matchmaking/v1/search` | Removes the search. 204, then GET answers 404. This is what removes the search left by a cancelled custom champion select. | recording |
| GET | `/lol-matchmaking/v1/search` | The queue search; 404 without one. A custom champion select also makes one, in state Found. | recording |
| GET | `/lol-perks/v1/currentpage` | The current page; 404 "Perk Page not found." when there is none (after champion select or a game removed the temporary page that was current). | recording |
| PUT | `/lol-perks/v1/currentpage` | Makes a page current; the body is the bare page id. 201 without a body. | recording |
| GET | `/lol-perks/v1/inventory` | How many pages the player owns and whether one can be added. | recording |
| GET | `/lol-perks/v1/pages` | Rune pages: the client's temporary pages first, then the player's. | recording |
| POST | `/lol-perks/v1/pages` | Makes a page and answers it. A page of the player's own needs a free slot (the error for none is unverified). | (from the API description) |
| DELETE | `/lol-perks/v1/pages/{id}` | Deletes a page. 204. | (unverified) |
| PUT | `/lol-perks/v1/pages/{id}` | Changes a page. 201 (status unverified). | (unverified) |
| GET | `/lol-perks/v1/perks` | Every rune. | recording |
| GET | `/lol-perks/v1/quick-play-selections/champion/{championId}/position/{position}` | Recommended runes for a quick play slot, as JSON text inside a JSON string. Side effect seen on the real client: a temporary page for the champion appears and becomes current. | recording |
| GET | `/lol-perks/v1/recommended-champion-positions` | Usual roles per champion. | recording |
| GET | `/lol-perks/v1/recommended-pages/champion/{championId}/position/{position}/map/{mapId}` | Recommended rune pages. The recorded pages (Annie's: map 11 with and without a role, map 12) are served for every champion with the champion id replaced. | recording |
| GET | `/lol-perks/v1/styles` | The rune trees. | recording |
| GET | `/lol-player-behavior/v1/ban` | Account ban; 404 "Not found" without one. | recording |
| GET | `/lol-pre-end-of-game/v1/currentSequenceEvent` | What the client shows before the end of game screen (empty name outside that phase). | recording |
| GET | `/lol-ranked/v1/current-ranked-stats` | The player's own ranked standing. | recording |
| GET | `/lol-ranked/v1/ranked-stats/{puuid}` | Ranked standing (the recorded player's, for every puuid). | recording |
| GET | `/lol-summoner/v1/current-summoner` | The signed-in player. | recording |
| GET | `/lol-summoner/v1/summoners/{summonerId}` | A summoner by id (the 404 for an unknown one is unverified). | recording |
| GET | `/lol-summoner/v2/summoners` | Summoners by id list (`?ids=[1,2]`); unknown ids are left out. | recording |
| GET | `/lol-summoner/v2/summoners/puuid/{puuid}` | A summoner by puuid. | recording |
| GET | `/riotclient/region-locale` | Region and language of the client. | recording |
| GET | `/system/v1/builds` | Client version. | recording |

74 routes are checked against recordings, 23 come from the API description,
5 are unverified. A path no route knows answers what the real client answers
(`404 {"errorCode": "RESOURCE_NOT_FOUND", "httpStatus": 404, "message": "Invalid URI format"}`) and is counted
in `world.unknown_paths()`; a known path with another method answers `405 WRONG_METHOD` (recorded for two paths).
A handler of the fake that raises answers 500 and is kept in `world.errors`.

Error bodies are the client's own: `{"errorCode": "RPC_ERROR", "httpStatus": N, "implementationDetails": {},
"message": "..."}`, and for argument and path errors `{"errorCode": "BAD_REQUEST" | "RESOURCE_NOT_FOUND" |
"WRONG_METHOD", "httpStatus": N, "message": "..."}` without `implementationDetails`. Inside the "recording" routes,
the cases the walk never reached (for example a write without a lobby) are marked `# unverified` in the code.

Password: Basic auth, user `riot`. A missing or wrong password answers 401 with an empty body (unverified: the
recordings hold no such request; 401 is what the desktop takes as "the client restarted, read the password again").

### The in-game data service

`live.py`, HTTPS without a password, GET only. It listens only while a game program runs (launching, loading,
running); before, after and in phase Reconnect the port is closed, like on a real computer. On the loading screen
it answers with `gameTime` 0 and no events; after `world.game_loaded()` the clock runs and `eventdata` has
`GameStart` (and `MinionsSpawning` after 30 s). Paths: `/liveclientdata/allgamedata`, `activeplayer`,
`activeplayername`, `activeplayerabilities`, `activeplayerrunes`, `playerlist`, `eventdata`, `gamestats`,
`playerscores`, `playersummonerspells`, `playermainrunes`, `playeritems` (the last four with `?riotId=`), and the
two recorded API descriptions `/swagger/v3/openapi.json` and `/swagger/v2/swagger.json`. The answers are the
recorded ones (a custom game, Annie against a bot) with players, champions, spells, mode and time of the simulated
game put in; items, scores, abilities and runes stay as recorded. `FakeClient(live_port=0)` picks a free port (tests:
set `server.LIVE_CLIENT.port`, `Desktop` does it); the command line defaults to 2999.

## Events

WebSocket on `/` (same password, subprotocol `wamp`). The client sends `[5, "OnJsonApiEvent"]`; the fake then
sends `[8, "OnJsonApiEvent", {"data": ..., "eventType": "Create" | "Update" | "Delete", "uri": "..."}]` for
every change, in order, to every listener. `[5, "OnJsonApiEvent_lol-gameflow_v1_gameflow-phase"]` subscribes to one
resource, `[6, topic]` unsubscribes. Ping is answered with pong; `fake.ping_listeners()` pings, `fake.drop_listeners()`
closes the streams like a client that restarts its services.

Rules taken from the recorded stream (run 2), checked per command by the conformance test for everything under
`/lol-lobby/`, `/lol-gameflow/` and `/lol-perks/`:

- Opening a lobby: `gameflow/v1/active-patcher-lock`, `gameflow/v1/availability`, `lobby/v1/parties/gamemode`,
  `lobby/v2/lobby/countdown`, an empty `gameflow/v1/session` in phase Lobby, `gameflow-phase`,
  `gameflow-metadata/player-status`, `lobby/v1/lobby/availability`, then `Create` of `lobby/v2/lobby` and
  `lobby/v2/lobby/members`, the full session, `lobby/v2/party-active`, and three more rounds of availability, lobby
  and session while the client loads the player's saved choices (the party shows `closed` and a restriction for a
  moment). `lobby/v2/lobby/members` is announced again only when it changed (never in ARAM).
- A Swiftplay lobby also announces `perks/v1/pages`, `inventory`, `currentpage` and `rune-recommender-auto-select`.
- Changing roles: availability, lobby, members (if changed), session, twice.
- Leaving: `lobby/v2/comms/members`, `lobby/v1/party-rewards`, countdown, the empty session in phase None,
  `gameflow-phase`, `active-patcher-lock`, `player-status`, `Delete` of `lobby/v2/lobby` (no event for the members),
  `party-active`, availability, `player-status`.
- A lobby request that is refused: `active-patcher-lock`, the empty session, `gameflow-phase` None, the lock again,
  availability twice.
- Making a page current: `perks/v1/currentpage` and `rune-recommender-auto-select` (and `pages` if it changed).

The real client spreads one such burst over up to half a second; the fake announces it at once, in the recorded
order. Events outside these three prefixes (matchmaking, champion select, chat, end of game) were not recorded:
the fake announces the resource that changed (search, ready check, search state, the champion select session under
both of its paths, conversations, messages, friends), which is all the desktop needs, because it only uses events
to know that something changed and then reads over HTTP.

## Control API

`/__fake/...` on the client's port, same password; not part of the request log.

| Request | Answer |
|---|---|
| `GET /__fake/state` | the whole world: mode, phase, clock, timings, settings, lobby, search, champion select (also while hidden), game, pages, penalties, counts |
| `GET /__fake/requests` | every request received: `[{method, path, status, known}]` |
| `GET /__fake/unknown` | requests no route knew |
| `GET /__fake/events?since=N` | events announced after sequence number N |
| `GET /__fake/routes` | the endpoint table as JSON |
| `POST /__fake/shutdown` | stops the fake |
| `POST /__fake/drop_listeners` | closes every event stream |
| `POST /__fake/<function>` | calls a function of the world, JSON body = its arguments; `{"ok": true, "result": ...}` or 400 `{"ok": false, "error"}` |

Functions (the same ones a test in the same process calls on `fake.world`):

| Function | Arguments and effect |
|---|---|
| `configure` | settings: mode (real or fixed), rate, timings, others_auto, others_ready, match_found_after, ... |
| `advance` | steps the clock: {seconds} |
| `force_phase` | sets the game flow phase with nothing else changed: {phase} |
| `match_found` | a match is found, now or in {delay} world seconds |
| `ready_check_others` | the other players answer the ready check: {answer: accept or decline} |
| `champ_select_act` | another player hovers or locks: {cell_id, champion_id, lock} |
| `champ_select_others_act` | every other player completes the action waiting for them |
| `champ_select_finish` | locks everyone and starts the game |
| `champ_select_someone_dodges` | another player leaves champion select |
| `champ_select_swap_incoming` | a teammate asks to swap: {kind: trade, order or position, cell_id} |
| `champ_select_swap_answer` | a teammate answers the player's swap request: {field, swap_id, accept} |
| `game_loaded` | the loading screen ends, the match clock starts |
| `game_process_gone` | the game program closed: phase Reconnect |
| `game_end` | the match ends: {win, stats} |
| `set_penalty` | {kind: queue_lockout, low_priority, ranked_restriction, warning, ban or none, seconds, games, ...} |
| `lobby_add_member` | another player joins the lobby: {summoner_id, team} |
| `lobby_remove_member` | {summoner_id} |
| `lobby_member_ready` | {summoner_id, ready} |
| `receive_invitation` | a friend invites the player: {from_summoner_id, queue_id} |
| `receive_message` | a friend writes: {body, from_summoner_id} |
| `set_friend` | a friend's presence: {summoner_id, availability, game_status} |
| `add_fault` | makes requests slow or fail: {pattern, method, delay, status, body, times} |
| `clear_faults` | removes every fault |
| `slow_start` | the next {requests} requests take {seconds} real seconds each |
| `clear_logs` | empties the request log and the unknown list |

`configure` settings: `mode`; `rate`; `timings`; `others_auto` (other players act by themselves 2 s into their
turn, default true); `others_ready` (`accept`, `decline` or `wait`: what the other nine do in a ready check);
`match_found_after` (seconds after a search starts, default none); `swap_answer` (`accept`, `decline` or none);
`owned_page_count`; `reject_temporary_pages`; `delete_search_stops_hidden_champ_select`; `cs_my_index`, `cs_my_team`
(the player's place and side in a matchmade game); `position_prefs`.

Scenarios in those words: "match found in 2 s" `match_found(delay=2)`; "the others accept"
`ready_check_others("accept")`; "the enemy bans X" `champ_select_act(cell_id, X)`; "lock everyone and start the
game" `champ_select_finish()`; "end the game with a win" `game_end(win=True)`; "the client is slow after its start"
`slow_start(seconds=5, requests=20)`.

## Quirks of the real client that the fake reproduces

| Quirk | Source |
|---|---|
| Errors are JSON bodies with `errorCode` and `message`; inactive resources answer 404 with their own message (`LOBBY_NOT_FOUND`, "No matchmaking search exists.", "No active delegate", "Not attached to a matchmaking queue.", "Perk Page not found.", ...) | recordings, every step |
| GET on `position-preferences` and `eligibility/party` answers 405 `WRONG_METHOD` | recordings |
| A lobby for a queue the client cannot open (Teamfight Tactics here): 400 `INVALID_REQUEST_FOR_PRODUCT` | trace, run 1 and 2 |
| Adding a bot on a map without bots: 400 `NO_BOTS_CONFIGURED_FOR_MAP` | trace, run 1 |
| Changing a bot with an empty name in the path (`.../bots//<uuid>`): 400 `BAD_REQUEST` "Expected value for argument 'summonerInternalName'."; with `bot` as the name it works | trace, run 1 |
| `PUT position-preferences` and `PUT currentpage` answer 201 without a body | trace |
| Role preferences are kept between lobbies; a custom lobby gives the player `TOP` / `UNSELECTED`, shown on the member only when the mode has the role selector but always in the team list | recordings |
| The answer to opening a Swiftplay lobby still has empty slots and a restriction; the saved slots arrive right after | trace against the next step |
| `available-bots` keeps the list of the last custom lobby after it is left | recordings |
| A custom champion select makes a matchmaking search in state `Found`; the team builder's matchmaking resource keeps the queue id and `EveryoneReady` for good | recordings from step 05 on |
| `cancel-champ-select` answers 204, the phase goes to None, the lobby is gone, but the search stays `Found` and the champion select runs on unseen (its resources answer 404). When its timer ends a hovered champion is locked and the game starts | the notes on the client's own behavior; recordings `07-after-champselect-sr-blind` to `17-after-custom`, `ingame-reconnect` |
| While that search exists `start-champ-select` answers 200 `{"success": false, "failedPlayers": []}` | trace, run 1 |
| `DELETE /lol-matchmaking/v1/search` removes that search; `DELETE /lol-lobby/v2/lobby/matchmaking/search` answers 204 and does not | the notes on the client's own behavior |
| `POST /lol-gameflow/v1/early-exit` in a custom game: 500 with `REMOVAL_NOT_ALLOWED` | the notes on the client's own behavior (the exact message text was not recorded) |
| A custom game whose program was closed shows Reconnect and ends by itself after about four minutes | the notes on the client's own behavior, recordings `ingame-reconnect`, `end-02-None` |
| `POST .../actions/{id}/complete` answers 204 and does nothing; locking is `PATCH` with `completed: true` | comment in `do_action` |
| A bench swap for a champion the player does not own answers 204 and does nothing | desktop notes 6.4 |
| The session lists trades under `trades`, requests go to `champion-swaps`; `.../session/trades` answers 404 "Invalid URI format" | recordings, `tests/test_swap_paths.py` |
| In a custom game every champion is pickable; the list is sorted as text (1, 10, 101, ...) | recording `05-champselect-sr-blind` (see "oddities") |
| An enemy bot in champion select is a hidden cell: no name, `isHumanoid` false, `nameVisibilityType` HIDDEN, champion 0 until the game | recording `05-champselect-sr-blind` |
| Temporary rune pages: made for the Swiftplay slots when such a lobby opens; made (and made current) for a champion when its quick play runes are read; all removed when champion select or a game starts, which can leave no current page (404) | recordings and the event stream of run 2, see `perks.py` |
| Looked up by id the player comes with `unnamed: true`, as current summoner with `false` | recordings |

## What is unverified

Besides the routes marked "(unverified)" in the table:

- 401 for a wrong password (above).
- Whether `DELETE /lol-matchmaking/v1/search` right after the cancel also stops the unseen champion select. The fake
  assumes it does; `configure(delete_search_stops_hidden_champ_select=False)` gives the other behavior, and
  `tests/test_fakeclient_desktop.py` has a test for each.
- What the unseen champion select does when its timer ends with nothing hovered. The fake ends it (and its search)
  without a game.
- Which read makes the temporary rune page. The recorder asked three rune endpoints for Annie at every step and a
  temporary page for Annie appeared during those reads when there was none. The fake ties it to
  `quick-play-selections`, whose answer is exactly that page's runes.
- Everything about matchmaking, ready check, draft, ARAM and end of game beyond field names and types: timings,
  the order of pick turns in a custom draft with fewer than ten players, what a dodge costs (the fake: a 6 minute
  queue lockout), the status of a queue attempt during a lockout (the fake: 400 with the reason, and the error in
  `search-state`), the `currentSequenceEvent` name before the end of game screen (`honor-vote`).
- Bots on the player's own team in champion select (`isHumanoid` true, visible, as the desktop's notes describe
  them).
- The chat presence (`/lol-chat/v1/me`) in a matchmade game; only a custom game was recorded.

## Not simulated

- More than one signed-in player: other people exist only as far as the player's client would show them.
- Lobby and champion select chat rooms, friend requests, friend groups changing, hovercards.
- Clash, tournaments, Teamfight Tactics lobbies and games (the queue is refused like on the recorded client),
  Arena teams (subteams), spectating, replays.
- Store, loot, missions, honor votes, notifications, settings, patching, the login queue.
- The selection marks in `all-grid-champions`, champion mastery and ranked changes after a game, a match history
  that grows.
- Per champion runes and skins: recommendations are Annie's for every champion; every champion has the same three
  made-up skins (base, one owned with two chromas, one not owned).
- The client's delays: answers and event bursts come at once unless a fault adds a delay.
- The leaver buster's own flow (acknowledging notices), low priority queue waiting (the data is there, the queue
  does not wait).
- The Riot Client (the launcher's side of `kumanda_launcher.py`).

## Oddities in the recordings

- `01-start` of run 1 exists once, although the walk was two runs of the tool (queues, then custom games): the
  second run's recording replaced the first one's. The replay sends the reads at the first one without comparing.
- The sanitized recordings disagree with each other in made-up values: `current-summoner` has profile icon 29 and
  level 100, the lobby and the chat presence icon 3501 and level 193; the recorded states have yet other names and
  tags. The fake keeps each value where it was recorded.
- `owned-champions-minimal` (sanitized) says the player owns 168 champions, while the recorded pick list of the
  custom game and the recorded Swiftplay state (`slotChampions`) hold every champion. Either a custom game offers
  every champion or the real account owns them all; the fake does the first for custom games and uses the owned
  list for matchmade ones.
- The practice tool lobby's chat presence still showed the queue id of the lobby before.
- `bannable-champion-ids` was `[]` at the first read of the blind pick and full a few seconds later, in an order
  that is not sorted.
