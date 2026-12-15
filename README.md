# Kumanda Server

A bridge server that runs on your computer so you can control the League of Legends client from your phone.
It connects to the local API of the League client on the computer (LCU) and offers the phone a simple
JSON API. Mobile app: [`kumanda-app`](https://github.com/duhanayan/kumanda-app).
Website: **[leagueremote.com](https://leagueremote.com)**.

```
📱 kumanda-app  ── Wi-Fi ──▶  💻 kumanda-server  ──▶  🎮 League client (LCU)
```

## Download and install

1. **[Download the latest release](https://github.com/duhanayan/kumanda-server/releases/latest)**:
   `Kumanda-windows.zip` for Windows, `Kumanda-macos.zip` for Mac.
2. **Windows:** extract the zip to a folder and run `Kumanda.exe` inside it.
   - If you see "Windows protected your PC": **More info → Run anyway** (the app is unsigned).
   - If the firewall asks, choose **Allow access** for **Private networks** (needed so the phone can connect).
   - If a browser opens instead of a window, Microsoft Edge WebView2 is missing on the computer; Kumanda still works.
     To use the windowed app, [install WebView2](https://developer.microsoft.com/microsoft-edge/webview2/).
   - If Kumanda doesn't open, send the `%APPDATA%\Kumanda\crash.log` file.
   **Mac:** unzip, move `Kumanda.app` to Applications; on first launch right-click → **Open**.
3. Open the League of Legends client and sign in. The phone and the computer must be on the **same Wi-Fi**.
4. Connect from your phone:
   - **Without installing an app (iPhone and Android):** in the Kumanda window, open the **Connect from the browser**
     section and scan the QR code with your phone's camera; Kumanda opens in the browser. On iPhone you can use
     Share → **Add to Home Screen** to use it like an app.
   - **With the Kumanda app:** tap **Scan QR code** in the app and scan the large QR code in the window.

## Desktop app

When opened, **Kumanda.app** (macOS) / **Kumanda.exe** (Windows) shows a window with the pairing
QR code, the computer's name, and the status of the League client and connected phones.
Prebuilt binaries: GitHub Releases (built by
[`desktop.yml`](.github/workflows/desktop.yml) on version tags).

### Tray and launch at startup

- Closing the window (and minimizing it on Windows) doesn't quit Kumanda: the server keeps running and
  its icon stays in the tray on Windows and in the menu bar on macOS (a notification says so the first time).
  Clicking the icon brings the window back; on macOS, clicking the Dock icon does too.
- The icon's menu (right-click on Windows, right-click / ⌃-click on macOS): **Open Kumanda** and
  **Quit**. To close it completely, use **Quit** (⌘Q also works on macOS).
- Kumanda doesn't open twice; trying to open it again brings the running window to the front.
- Automatic startup is enabled by default. Kumanda starts without a window
  (`--background`) when you log in. On Windows it uses a "Kumanda" value under
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, on macOS `~/Library/LaunchAgents/com.kumanda.server.plist`.
  The choice is saved in `desktop.json` in the data folder. This option is disabled when running from source.

### Automatic updates

- The packaged app checks the latest [GitHub release](https://github.com/duhanayan/kumanda-server/releases)
  30 seconds after it starts and then every 2 hours. A newer version is downloaded in the background and
  verified against the SHA-256 digest GitHub publishes for the release asset; anything without a digest
  or with a mismatch is discarded.
- It installs on its own and Kumanda restarts (same flags; hidden again if it was in the tray), **except**
  while a phone is connected and the League client is in the lobby, queue, ready check or champ select —
  then it waits. In game, at the end screen or with the client closed is fine.
- The version is shown at the bottom of the window, with a short note when an update is downloaded or installing.
- If the install folder isn't writable (e.g. `Program Files`), Kumanda only shows that a new version exists.
- Trust model: HTTPS from GitHub plus the asset digest from the GitHub API. There is no separate signature,
  so a compromised release on GitHub would still be trusted.
- Not when running from source. `KUMANDA_NO_UPDATE=1` turns it off.

### Pairing with a phone

1. Open Kumanda on the computer (the phone and computer must be on the same Wi-Fi).
2. Scan the QR code with the Kumanda app on the phone (or with the phone's camera:
   the `https://kumanda.site/pair#...` link opens the app, or the store page if the app isn't installed).
3. Done. If the address changes (Wi-Fi ↔ cable), the app tries the other addresses from the QR code on its own.

**Generate new code** invalidates the old code immediately; phones need to scan the QR code again.
If the QR code can't be scanned, the phone app also finds the computer on the local network on its own: tap
"Pair" next to it and click "Allow" on the computer.
Contract: [`docs/API.md` → Pairing via QR code](docs/API.md#pairing-via-qr-code).

### iPhone notifications

To notify you when a match is found and when it's your turn to ban or pick, even while the phone is locked,
the server uses Apple Push (APNs); this requires an **APNs key** from a paid Apple Developer account
(App Store Connect → Users and Access → Integrations → Keys → "+" → Apple Push Notifications service; the
`AuthKey_<KEYID>.p8` file can be downloaded only once). This section is for developers and is hidden in the
window by default: launch the app with the `KUMANDA_DEV=1` environment variable (it shows up on its own once a
key is saved). Open the **Notifications** section in the window, choose the .p8 file, enter the Key ID and
Team ID and press **Save**; on iPhone the app registers itself once it gets notification permission, then
try it with **Send test notification**. On the windowless server:

```bash
python3 server.py --apns-key ~/Downloads/AuthKey_ABC123DEFG.p8 --apns-key-id ABC123DEFG --apns-team-id DEF123GHIJ
```

The key is copied to the data folder (0600); its contents are never logged or shown in the window. Android
doesn't need a key (the app watches on its own). Details: [`docs/API.md` → Notifications](docs/API.md#notifications-iphone-apns).

## Running from source

All the windowless server needs is Python 3.10+:

```bash
python3 server.py            # or: python3 server.py --port 8799
```

On startup it prints the address to open on the phone, the **access key**
(`http://<computer-ip>:8765/?k=<key>`) and, if `requirements.txt` is installed, the pairing QR code.
Change the port with `--port` or the `PORT` environment variable.

Dependencies for the desktop window and iPhone notifications (`pywebview`, `segno`, `httpx[http2]`,
`cryptography`; without them the windowless server still starts, with notifications disabled):

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python kumanda_desktop.py    # or: python kumanda_desktop.py --port 8799
```

### Where is the data stored?

`.kumanda_key` (access key), `autopilot.json`, notification files (`apns.json`, `apns_key.p8`,
`push_devices.json`) and `debug/`:

- When running from source, in the repository folder as before. If the repository has a key, it is also
  copied to the user folder (if none is there yet), so an app installed later opens with the same key and the
  phone stays paired.
- In the packaged app, in the user folder: macOS `~/Library/Application Support/Kumanda`,
  Windows `%APPDATA%\Kumanda`, Linux `~/.local/share/kumanda`.
- The `KUMANDA_DATA_DIR` environment variable overrides both (for tests).

## Building (PyInstaller)

```bash
pip install -r requirements-dev.txt
pyinstaller --noconfirm kumanda.spec
```

- macOS → `dist/Kumanda.app` (windowed, with icon, `com.duhanayan.kumanda.desktop`, macOS 11+).
  Because it is unsigned, the first launch needs right-click → **Open** in Finder.
- Windows → `dist/Kumanda/Kumanda.exe` (one folder; distribute the folder as is). The window
  uses WebView2 (built into Windows 10/11).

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
- A fallback web interface under `web/` that opens in the browser

API details: [`docs/API.md`](docs/API.md). Contributing and branch structure:
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## Notes

- The LCU is a local API that Riot doesn't officially support; client updates may break
  some endpoints.
- Features that give information a player normally can't see (e.g. tracking enemy wait
  times) violate Riot's rules and won't be added.
- `debug/champselect.jsonl` stores raw champion select data locally
  (it contains player names; don't share it; it isn't committed to the repository).

## What Kumanda does and doesn't do

**Does:** controls the League client on your own computer from your phone — lobby and queue, accepting/declining
matches, champion select (pick, ban, runes, spells, ARAM bench), friends and chat, invitations; in pre-game
analysis it shows only data the client already shows (rank, recent games, mastery) for the players in your own
match; it reads game status from Riot's official Live Client Data API, only as far as your own team can see.
The optional autopilot works only in **client menus** (accept, preset pick/ban/runes).

**Doesn't:** show hidden information (hidden names stay hidden), dodge, automate anything inside the game, or
offer enemy spell/jungle timers. It doesn't collect any data or send it outside your network: no accounts,
analytics, ads or cloud; everything stays on the local network between your phone and computer
(iPhone notifications go through Apple only, with your own APNs key). It's free and ad-free.

Privacy policy: [leagueremote.com/privacy.html](https://leagueremote.com/privacy.html) (source: [`docs/PRIVACY.md`](docs/PRIVACY.md)).

## License

The source code in this repository is released under the [MIT License](LICENSE).
The license covers the code only: the Kumanda name and logo aren't licensed for reuse, so forks
should use their own name and icon.

## Legal

Kumanda isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone
officially involved in producing or managing Riot Games properties. Riot Games, and all associated
properties are trademarks or registered trademarks of Riot Games, Inc.
