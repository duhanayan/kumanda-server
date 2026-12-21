# League Remote (desktop app)

A bridge server that runs on your computer so you can control the League of Legends client from your phone.
It connects to the local API of the League client on the computer (LCU) and offers the phone a simple
JSON API. Mobile app: [`league-remote-app`](https://github.com/duhanayan/league-remote-app).
Website: **[leagueremote.com](https://leagueremote.com)**.

```
📱 League Remote app  ── Wi-Fi ──▶  💻 League Remote on your computer  ──▶  🎮 League client (LCU)
```

## Download and install

1. **[Download the latest release](https://github.com/duhanayan/league-remote-desktop/releases/latest)**:
   `LeagueRemote-windows-setup.exe` for Windows, `LeagueRemote-macos.zip` for Mac.
2. **Windows:** run `LeagueRemote-windows-setup.exe`. It installs League Remote for your user (no administrator rights),
   adds it to the Start menu (no desktop icon) and opens it. Uninstall from **Settings → Apps**; your pairing stays for a reinstall.
   - If you see "Windows protected your PC": **More info → Run anyway** (the app is unsigned).
   - `LeagueRemote-windows.zip` is the same app without an installer (the updater uses it). If you use it, extract it into a
     folder of your own, not `Program Files`: there League Remote cannot update itself.
   - Setup asks once for administrator rights to allow League Remote through Windows Firewall (needed so the phone can connect). If you skip it, the League Remote window shows an **Allow** button that opens the same Windows prompt.
   - If a browser opens instead of a window, Microsoft Edge WebView2 is missing on the computer; League Remote still works.
     To use the windowed app, [install WebView2](https://developer.microsoft.com/microsoft-edge/webview2/).
   - If League Remote doesn't open, send the `%APPDATA%\League Remote\crash.log` file.
   **Mac:** unzip, move `League Remote.app` to Applications; on first launch right-click → **Open**.
3. Open the League of Legends client and sign in. The phone and the computer must be on the **same Wi-Fi**.
4. Connect from your phone: tap **Scan QR code** in the League Remote app and scan the QR code in the window, or
   pick your computer under **Found on this network** and choose **Allow** on the computer.

## Desktop app

When opened, **League Remote.app** (macOS) / **League Remote.exe** (Windows) shows a window with the pairing
QR code, the computer's name, and the status of the League client and connected phones.
Prebuilt binaries: GitHub Releases (built by
[`desktop.yml`](.github/workflows/desktop.yml) on version tags).

### Tray and launch at startup

- Closing the window (and minimizing it on Windows) doesn't quit League Remote: the server keeps running and
  its icon stays in the tray on Windows and in the menu bar on macOS (a notification says so the first time).
  Clicking the icon brings the window back; on macOS, clicking the Dock icon does too.
- The icon's menu (right-click on Windows, right-click / ⌃-click on macOS): **Open League Remote** and
  **Quit**. To close it completely, use **Quit** (⌘Q also works on macOS).
- League Remote doesn't open twice; trying to open it again brings the running window to the front.
- Automatic startup is enabled by default. League Remote starts without a window
  (`--background`) when you log in. On Windows it uses a "League Remote" value under
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, on macOS
  `~/Library/LaunchAgents/com.leagueremote.desktop.plist`.
  The choice is saved in `desktop.json` in the data folder. This option is disabled when running from source.

### Moving from Kumanda

Before 1.7.3 the desktop app was called Kumanda (`Kumanda.exe`, `Kumanda.app`, data in a `Kumanda` folder). Older
installs move to the new name on their own through the normal automatic update, and keep their pairing:

- Every release also carries `Kumanda-windows.zip` / `Kumanda-macos.zip` in the old layout, with the new app inside:
  desktops before 1.7.3 look only for those files. The GitHub repository was renamed from `kumanda-server`; GitHub
  redirects the old address, so older desktops still find the releases.
- At its first start the new app moves the data folder (`Kumanda` → `League Remote`), then itself:
  macOS renames `Kumanda.app` to `League Remote.app`; Windows restarts as `League Remote.exe`, deletes `Kumanda.exe`,
  renames a zip install folder called `Kumanda`, and points Start menu, desktop and taskbar shortcuts at the new exe.
  The start-at-login entry moves to the new name (the user's choice carries over).
- Windows Firewall rules name the program, so if `Kumanda.exe` was allowed, the move waits until the user clicks
  **Allow** in the window's banner (one Windows prompt); until then the app keeps working, and updating, as
  `Kumanda.exe`. Setup (`LeagueRemote-windows-setup.exe`) over an old install does all of this at once.
- Code: [`kumanda_rename.py`](kumanda_rename.py), [`kumanda_paths.py`](kumanda_paths.py) (data folder),
  [`kumanda_update.py`](kumanda_update.py) (which zip). Internal names stay (`kumanda_*.py`, `KUMANDA_*` variables,
  the `.kumanda_key` file, Bonjour `_kumanda._tcp`, `X-Kumanda-*` headers, bundle id `com.duhanayan.kumanda.desktop`):
  phones and older desktops depend on them, and users don't see them.

### Automatic updates

- The packaged app checks the latest [GitHub release](https://github.com/duhanayan/league-remote-desktop/releases)
  30 seconds after it starts and then every 2 hours. A newer version is downloaded in the background and
  verified against the SHA-256 digest GitHub publishes for the release asset; anything without a digest
  or with a mismatch is discarded.
- It installs on its own and League Remote restarts (same flags; hidden again if it was in the tray), **except**
  while a phone is connected and the League client is in the lobby, queue, ready check or champ select -
  then it waits. In game, at the end screen or with the client closed is fine.
- The version is shown at the bottom of the window, with a short note when an update is downloaded or installing.
- If the install folder isn't writable (e.g. `Program Files`), League Remote only shows that a new version exists.
- Trust model: HTTPS from GitHub plus the asset digest from the GitHub API. There is no separate signature,
  so a compromised release on GitHub would still be trusted.
- Not when running from source. `KUMANDA_NO_UPDATE=1` turns it off.

### Pairing with a phone

1. Open League Remote on the computer (the phone and computer must be on the same Wi-Fi).
2. Scan the QR code with the League Remote app on the phone (or with the phone's camera:
   the `https://leagueremote.com/pair#...` link opens the app, or the App Store if the app isn't installed on an iPhone).
3. Done. If the address changes (Wi-Fi ↔ cable), the app tries the other addresses from the QR code on its own.

**Generate new code** invalidates the old code immediately; phones need to scan the QR code again.
If the QR code can't be scanned, the phone app also finds the computer on the local network on its own: tap
"Pair" next to it and click "Allow" on the computer.
Contract: [`docs/API.md` → Pairing via QR code](docs/API.md#pairing-via-qr-code).

### Phone notifications

League Remote tells the phone when a match is found and when it's your turn to ban or pick, even while
the phone is locked. Nothing needs to be set up: the desktop app hands each notification to a small
relay (`push.leagueremote.com`) that passes it on to Apple and stores nothing. `KUMANDA_PUSH_RELAY=off`
turns the relay off.

Developers building their own copy of the phone app need their own **APNs key** from a paid Apple
Developer account, because Apple ties the key to the app. Launch the desktop app with `KUMANDA_DEV=1`,
open **Notifications** in the window, choose the `.p8` file, enter the Key ID and Team ID and press
**Save**; notifications then go straight from the computer to Apple. On the windowless server:

```bash
python3 server.py --apns-key ~/Downloads/AuthKey_ABC123DEFG.p8 --apns-key-id ABC123DEFG --apns-team-id DEF123GHIJ
```

The key is copied to the data folder (0600); its contents are never logged or shown in the window.
Details: [`docs/API.md` → Notifications](docs/API.md#notifications-iphone-apns).

## Running from source

All the windowless server needs is Python 3.10+:

```bash
python3 server.py            # or: python3 server.py --port 8799
```

On startup it prints the computer's address, the pairing link and, if `requirements.txt` is installed,
the pairing QR code.
Change the port with `--port` or the `PORT` environment variable.

Dependencies for the desktop window and iPhone notifications (`pywebview`, `segno`, `httpx[http2]`,
`cryptography`; without them the windowless server still starts, with notifications disabled):

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python kumanda_desktop.py    # or: python kumanda_desktop.py --port 8799
```

### Where is the data stored?

`.kumanda_key` (access key), `autopilot.json`, `desktop.json`, notification files (`apns.json`, `apns_key.p8`,
`push_devices.json`) and `debug/`:

- When running from source, in the repository folder as before. If the repository has a key, it is also
  copied to the user folder (if none is there yet), so an app installed later opens with the same key and the
  phone stays paired.
- In the packaged app, in the user folder: macOS `~/Library/Application Support/League Remote`,
  Windows `%APPDATA%\League Remote`, Linux `~/.local/share/league-remote`.
- The `KUMANDA_DATA_DIR` environment variable overrides both (for tests).

## Building (PyInstaller)

```bash
pip install -r requirements-dev.txt
pyinstaller --noconfirm league-remote.spec
```

- macOS → `dist/League Remote.app` (windowed, with icon, `com.duhanayan.kumanda.desktop`, macOS 11+).
  Because it is unsigned, the first launch needs right-click → **Open** in Finder.
- Windows → `dist/League Remote/League Remote.exe` (one folder; distribute the folder as is). The window
  uses WebView2 (built into Windows 10/11). The installer is built from that folder with Inno Setup 6:
  `iscc /DAppVersion=<version> packaging\windows\installer.iss` → `dist/LeagueRemote-windows-setup.exe`.
- The same run also builds the old-name copies (`dist/Kumanda.app`; `dist/Kumanda` with `Kumanda.exe` and
  `League Remote.exe`) for the `Kumanda-*.zip` release files; see [Moving from Kumanda](#moving-from-kumanda).

Icons are ready under `assets/icon/`; if the mobile app's icon changes, regenerate them with
`python scripts/make_icons.py <1024px.png>` (on macOS an `.icns` is generated too).

Tests: `python3 -m unittest discover -s tests`.

## Features

- Creating lobbies, changing modes, choosing roles, queueing, accepting matches
- Champion select: hover, ban, lock in, role/order/champion swaps
- Summoner spells, rune pages, recommended runes, rune editor, skins
- Pre-game analysis (rank, form, champion performance, mastery)
- Friends, chat, lobby chat, invitations
- Custom game bots
- **Autopilot**: accept / ban / pick / apply runes and spells (runs on the server,
  even while the phone is locked)
- Keeps the computer from sleeping while you're in queue, champion select or a game (the screen can still
  turn off), so picking from the phone without touching the PC doesn't drop the client

API details: [`docs/API.md`](docs/API.md). Contributing and branch structure:
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## Notes

- The LCU is a local API that Riot doesn't officially support; client updates may break
  some endpoints.
- Features that give information a player normally can't see (e.g. tracking enemy wait
  times) violate Riot's rules and won't be added.
- With `KUMANDA_DEV=1` only, `debug/champselect.jsonl` stores raw champion select data locally
  (it contains player names; don't share it; it isn't committed to the repository). Regular
  builds never write it.

## What League Remote does and doesn't do

**Does:** controls the League client on your own computer from your phone - lobby and queue, accepting/declining
matches, champion select (pick, ban, runes, spells, ARAM bench), friends and chat, invitations; in pre-game
analysis it shows only data the client already shows (rank, recent games, mastery) for the players in your own
match; it reads game status from Riot's official Live Client Data API, only as far as your own team can see.
The optional autopilot works only in **client menus** (accept, preset pick/ban/runes).

**Doesn't:** show hidden information (hidden names stay hidden), dodge, automate anything inside the game, or
offer enemy spell/jungle timers. There are no accounts and no ads, and your game stays on the local
network between your phone and computer. It's free.

Privacy policy: [leagueremote.com/privacy.html](https://leagueremote.com/privacy.html) (source: [`docs/PRIVACY.md`](docs/PRIVACY.md)).

## License

The source code in this repository is released under the [MIT License](LICENSE).
The license covers the code only: the League Remote name and logo aren't licensed for reuse, so forks
should use their own name and icon.

## Legal

League Remote isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone
officially involved in producing or managing Riot Games properties. Riot Games, and all associated
properties are trademarks or registered trademarks of Riot Games, Inc.
