"""League Remote - automatic updates for the packaged desktop app.

Checks the latest GitHub release, downloads this platform's zip in the background, verifies it
against the SHA-256 digest GitHub publishes for the asset, unpacks it next to the data folder and,
when it is safe (see `can_install`), swaps the installed app and starts it again.

Trust model: the zip comes over HTTPS from GitHub and must match the asset's `digest` from the
GitHub API. There is no separate signature, so a compromised GitHub release would still be trusted.

Only packaged (frozen) builds update; `KUMANDA_NO_UPDATE=1` turns it off.

Names: from 1.7.3 the app is "League Remote" (League Remote.exe, League Remote.app) and releases carry
LeagueRemote-*.zip. Every release also carries the old Kumanda-*.zip in the old layout (a "Kumanda" folder with
Kumanda.exe, a Kumanda.app bundle), because desktops before 1.7.3 look only for those names and check that layout.
Such an update starts the new code under the old name, and kumanda_rename moves the install to the new name. A Windows
install that still runs as Kumanda.exe (waiting for the user's firewall approval, see kumanda_rename) keeps updating
from the old-layout zip, so its Kumanda.exe stays current. The GitHub repo was renamed too; GitHub redirects the old
API address, so older desktops still find the releases.
"""

import hashlib
import json
import ntpath
import os
import posixpath
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

import kumanda_paths as names

REPO = "duhanayan/league-remote-desktop"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
USER_AGENT = "LeagueRemote-Updater"  # generic; never personal data

FIRST_CHECK_DELAY = 30          # s after start
CHECK_INTERVAL = 2 * 3600       # s between checks
GATE_INTERVAL = 30              # s between "can we install now?" checks once ready
REQUEST_COOLDOWN = 5 * 60       # s: a phone may ask for an immediate check at most this often
MAX_DOWNLOAD = 300 * 1024 * 1024
# s: still "installing" this long after the swap script started means the app did not quit (or the script could
# not run): report an error instead of showing "installing" forever.
INSTALL_TIMEOUT = 3 * 60

# Phases where the phone is actively used: no restart while a phone is connected.
# "Unknown": the phase couldn't be read (client busy/unreachable) - wait rather than guess.
BLOCKING_PHASES = frozenset({"Lobby", "Matchmaking", "ReadyCheck", "ChampSelect", "Unknown"})

ASSETS = {"darwin": "LeagueRemote-macos.zip", "win32": "LeagueRemote-windows.zip"}
# Old names and layout, for desktops before 1.7.3 and for a Windows install still running as Kumanda.exe.
LEGACY_ASSETS = {"darwin": "Kumanda-macos.zip", "win32": "Kumanda-windows.zip"}


# ---------------------------------------------------------------------------
# Pure helpers (tested on every platform)
# ---------------------------------------------------------------------------
def parse_version(text):
    """'v1.4.1' / '1.4.1' -> (1, 4, 1); anything else -> None."""
    text = str(text or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    parts = text.split(".")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    return tuple(nums + [0] * (3 - len(nums)))


def asset_name(platform=None, legacy=False):
    platform = platform or sys.platform
    table = LEGACY_ASSETS if legacy else ASSETS
    if platform.startswith("win"):
        return table["win32"]
    return table.get(platform)


def is_legacy_exe(executable):
    """Windows: is this the pre-1.7.3 Kumanda.exe (an install that has not moved to League Remote.exe yet)?"""
    return ntpath.basename(str(executable or "")).lower() == names.LEGACY_WIN_EXE.lower()


def layout(platform, legacy=False):
    """(folder or bundle at the top of the zip, file inside it that must exist, Windows exe to start)."""
    if platform == "darwin":
        if legacy:
            return names.LEGACY_MAC_BUNDLE, posixpath.join("Contents", "MacOS", names.LEGACY_APP_NAME), None
        return names.MAC_BUNDLE, posixpath.join("Contents", "MacOS", names.APP_NAME), None
    if legacy:
        return names.LEGACY_APP_NAME, names.LEGACY_WIN_EXE, names.LEGACY_WIN_EXE
    return names.APP_NAME, names.WIN_EXE, names.WIN_EXE


def pick_update(release, current, platform=None, legacy=False):
    """The update to install from a GitHub `release` JSON, or None.

    Returns {"version", "url", "sha256", "size"}. Skips drafts, prereleases, versions that are not
    newer than [current], and assets without a SHA-256 digest (we refuse to install unverified files).
    """
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    new, cur = parse_version(release.get("tag_name")), parse_version(current)
    if new is None or cur is None or new <= cur:
        return None
    want = asset_name(platform, legacy)
    asset = next((a for a in release.get("assets") or [] if isinstance(a, dict) and a.get("name") == want), None)
    if asset is None:
        return None
    digest = str(asset.get("digest") or "")
    if not digest.startswith("sha256:") or len(digest) != len("sha256:") + 64:
        return None
    url = asset.get("browser_download_url") or ""
    if not url.startswith("https://"):
        return None
    return {"version": ".".join(map(str, new)), "url": url, "sha256": digest.split(":", 1)[1].lower(),
            "size": int(asset.get("size") or 0)}


def can_install(phase, phone_connected):
    """Install now? Not while a phone is connected and the client is in lobby/queue/champ select.
    In game, at the end screen or with the client closed it's fine (the game doesn't depend on League Remote)."""
    return not (phone_connected and phase in BLOCKING_PHASES)


def mac_bundle_path(executable):
    """…/League Remote.app/Contents/MacOS/League Remote -> real path of …/League Remote.app (symlinks resolved), or
    None. Any bundle name: an install from before 1.7.3 is still called Kumanda.app until kumanda_rename moves it."""
    # realpath only where paths are POSIX (macOS); elsewhere (tests on Windows) keep the text as is
    path = os.path.realpath(executable) if os.sep == "/" else posixpath.normpath(executable)
    while path and path != posixpath.dirname(path):
        if path.endswith(".app"):
            return path
        path = posixpath.dirname(path)
    return None


def windows_install_dir(executable):
    """Folder of the running exe (League Remote.exe, or Kumanda.exe before the move); see Updater.target."""
    folder = ntpath.dirname(executable)
    return folder or None


def sh_quote(text):
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def relaunch_args(argv, background):
    """Arguments for the restarted app: the same as now, with --background only if the window was hidden."""
    # -psn_…: process serial number macOS adds when started from Finder; not ours to pass on
    args = [a for a in argv if a != "--background" and not a.startswith("-psn_")]
    return args + (["--background"] if background else [])


# Kept for the restarted app (macOS `open` doesn't pass the environment on by itself).
RELAUNCH_ENV = ("KUMANDA_DATA_DIR", "PORT", "KUMANDA_DEV", "KUMANDA_NO_AUTOSTART", "KUMANDA_TELEMETRY")


def mac_script(pid, target, staged, args=(), env=None):
    """Shell script: wait for the app to quit, swap the bundle, start it again."""
    tmp = target + ".new-update"
    old = target + ".old-update"
    env_part = "".join(f" --env {sh_quote(f'{k}={v}')}" for k, v in sorted((env or {}).items()))
    args_part = (" --args " + " ".join(sh_quote(a) for a in args)) if args else ""
    return "\n".join([
        "#!/bin/sh",
        f"while kill -0 {int(pid)} 2>/dev/null; do sleep 0.5; done",
        f"rm -rf {sh_quote(tmp)} {sh_quote(old)}",
        # Copy next to the target first (same volume), so the swap itself is two quick renames.
        f"if ditto {sh_quote(staged)} {sh_quote(tmp)} && mv {sh_quote(target)} {sh_quote(old)}; then",
        f"  if mv {sh_quote(tmp)} {sh_quote(target)}; then rm -rf {sh_quote(old)};"
        f" else mv {sh_quote(old)} {sh_quote(target)}; fi",
        "fi",
        f"rm -rf {sh_quote(tmp)}",
        f"xattr -dr com.apple.quarantine {sh_quote(target)} 2>/dev/null",
        # -n: always this bundle, never activate another running copy with the same bundle id
        f"open -n {sh_quote(target)}{env_part}{args_part}",
        'rm -f "$0"',
        "",
    ])


_WIN_SPECIAL = ' \t"&|<>^()%!'


def win_quote(arg):
    """One argument for a cmd.exe command line; quoted when it has a space or a character cmd treats specially."""
    text = str(arg)
    return '"' + text.replace('"', '') + '"' if any(c in text for c in _WIN_SPECIAL) else text


# Paths and arguments reach the update script through these environment variables. cmd.exe reads a .cmd file in the
# console's OEM code page, so a non-ASCII path written into the file (a Turkish user name in %APPDATA%: ş, ç, ğ...)
# would come out garbled; environment variables are passed as Unicode by Windows and expand correctly.
WIN_ENV_STAGED = "KUMANDA_UPDATE_STAGED"
WIN_ENV_TARGET = "KUMANDA_UPDATE_TARGET"
WIN_ENV_ARGS = "KUMANDA_UPDATE_ARGS"
WIN_ENV_EXE = "KUMANDA_UPDATE_EXE"


def win_env(target, staged, args=(), exe=names.WIN_EXE):
    """Environment variables the update script reads (see win_script). [exe]: the file to start in [target]."""
    return {WIN_ENV_STAGED: str(staged), WIN_ENV_TARGET: str(target),
            WIN_ENV_ARGS: " ".join(win_quote(a) for a in args), WIN_ENV_EXE: str(exe)}


def win_script(pid, target=None, staged=None, args=()):
    """Batch script: wait for the app to quit, copy the new files over, start it again.

    The script holds only ASCII text: the install folder, the unpacked update, the exe name and the arguments come
    from the environment (win_env). Any failure (the app did not quit in time, robocopy failed) still starts the exe
    in the install folder, so the app never stays closed after an update attempt. The other environment (e.g.
    KUMANDA_DATA_DIR) is inherited from the app. [target], [staged] and [args] are accepted for backward
    compatibility and not written into the script."""
    # A missing PID means the app exited before the helper could open it.
    wait = (
        f"try {{ $process = [System.Diagnostics.Process]::GetProcessById({int(pid)}) }} "
        "catch [System.ArgumentException] { exit 0 } catch { exit 1 }; "
        "try { if ($process.WaitForExit(60000)) { exit 0 }; exit 1 } catch { exit 1 }"
    )
    return "\r\n".join([
        "@echo off",
        f'"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -NonInteractive -Command "{wait}"',
        "if errorlevel 1 goto restart",
        f'robocopy "%{WIN_ENV_STAGED}%" "%{WIN_ENV_TARGET}%" /E /R:10 /W:1 /NFL /NDL /NJH /NJS /NP >NUL',
        ":restart",
        # Updated or not: start the app in the install folder again (the old one if the copy failed).
        f'start "" "%{WIN_ENV_TARGET}%\\%{WIN_ENV_EXE}%" %{WIN_ENV_ARGS}%',
        'del "%~f0"',
        "",
    ])


# ---------------------------------------------------------------------------
# Updater
# ---------------------------------------------------------------------------
def _ssl_context():
    """Packaged builds may not see the system CA store; use certifi's bundle when it's there."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def _content_length(response):
    """Size the server announced for a download, or None (unknown, chunked, or a test double without headers)."""
    try:
        value = int(response.headers.get("Content-Length") or 0)
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def _http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())  # noqa: S310 - https only


class Updater:
    """State machine: idle -> checking -> downloading -> ready -> installing (or error).

    [phase_and_phone]() -> (phase, phone_connected); [quit_app](): closes the app so the script can
    swap the files; [window_hidden]() -> True to restart in the background (tray) like before.
    """

    def __init__(self, current, data_dir, *, platform=None, executable=None, phase_and_phone=None,
                 quit_app=None, window_hidden=None, argv=None, opener=_http_get, log=print, on_requested=None):
        self.current = current
        self.dir = os.path.join(data_dir, "update")
        self.platform = platform or sys.platform
        self.executable = executable or sys.executable
        self.phase_and_phone = phase_and_phone or (lambda: (None, False))
        self.quit_app = quit_app
        self.window_hidden = window_hidden or (lambda: False)
        self.argv = list(sys.argv[1:] if argv is None else argv)
        self.opener = opener
        self.log = log
        self.state = "idle"
        self.version = None    # version being downloaded / ready / installing
        self.error = None
        self.staged = None     # unpacked app (League Remote.app or the League Remote folder)
        # Windows install still running as Kumanda.exe: update from the old-layout zip, which carries both exes, and
        # start Kumanda.exe again (kumanda_rename moves it to League Remote.exe once the user approves the firewall).
        self.legacy = self.platform.startswith("win") and is_legacy_exe(self.executable)
        # The phone asked for this update (its app needs a newer desktop): install even while it is
        # connected, since the phone can't be used with this desktop until the update is in.
        self.requested = False
        self.progress = None   # download progress 0..100, None if unknown / not downloading
        self.on_requested = on_requested  # called once when a phone-requested update starts (show the window)
        self._last_request = None  # monotonic time of the last phone request (rate limit)
        self._installing_at = None  # monotonic time the swap script was started
        self._lock = threading.Lock()
        self._checking = threading.Lock()  # one check (and download) at a time
        self._stop = threading.Event()

    def status(self):
        """For the desktop window and the phone. `progress` (0..100) only while downloading and only if the
        server told the size; `requested`: the connected phone asked for this update."""
        self._expire_install()
        return {"state": self.state, "version": self.version,
                "progress": self.progress if self.state == "downloading" else None,
                "requested": bool(self.requested)}

    # --- where we install ---
    def target(self):
        """Installed app to replace, or None if it can't be updated in place (from source, read-only…)."""
        if self.platform == "darwin":
            bundle = mac_bundle_path(self.executable)
            if bundle and os.access(os.path.dirname(bundle), os.W_OK) and os.access(bundle, os.W_OK):
                return bundle
            return None
        if self.platform.startswith("win"):
            folder = windows_install_dir(self.executable)
            exe = layout("win32", self.legacy)[2]
            # Only our own exe name: a renamed copy ("League Remote (1).exe") would restart a different file.
            if (folder and ntpath.basename(self.executable).lower() == exe.lower()
                    and os.path.isfile(os.path.join(folder, exe))
                    and os.path.isdir(os.path.join(folder, "_internal")) and _writable(folder)):
                return folder
        return None

    # --- check + download ---
    def check(self):
        """One check; downloads and unpacks a newer release. Returns the state.

        Only one check runs at a time: the 2-hourly loop and a phone request can both get here, and two
        downloads would write the same `.part` file. The second caller returns the current state at once."""
        if not self._checking.acquire(blocking=False):
            return self.state
        try:
            return self._check()
        finally:
            self._checking.release()

    def _check(self):
        with self._lock:
            if self.state in ("downloading", "ready", "installing"):
                return self.state
            self.state, self.error = "checking", None
        try:
            with self.opener(LATEST_URL) as r:
                release = json.loads(r.read(2 * 1024 * 1024))
            info = pick_update(release, self.current, self.platform, self.legacy)
            if info is None:
                self.state = "idle"
                return self.state
            if self.target() is None:
                # Newer version exists but this copy can't replace itself: just report it.
                self.state, self.version = "available", info["version"]
                return self.state
            self.state, self.version = "downloading", info["version"]
            self.staged = self._download_and_unpack(info)
            self.state = "ready"
            self.log(f"  update: {info['version']} downloaded, will install when possible")
        except Exception as e:  # noqa: BLE001 - network, disk, bad zip: try again next time
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
            self.log(f"  update check failed: {self.error}")
            _report(e, "check")
        if self.state != "ready":
            self.requested = False  # nothing to install: later regular updates wait for the gate again
        return self.state

    def _download_and_unpack(self, info):
        os.makedirs(self.dir, exist_ok=True)
        zpath = os.path.join(self.dir, f"LeagueRemote-{info['version']}.zip")
        part = zpath + ".part"
        digest = hashlib.sha256()
        total = 0
        self.progress = None
        with self.opener(info["url"]) as r, open(part, "wb") as f:
            size = _content_length(r)
            if size:
                self.progress = 0
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD:
                    raise ValueError("download too large")
                digest.update(chunk)
                f.write(chunk)
                if size:
                    self.progress = min(100, total * 100 // size)
        if digest.hexdigest() != info["sha256"]:
            os.remove(part)
            raise ValueError("SHA-256 mismatch")
        os.replace(part, zpath)

        out = os.path.join(self.dir, info["version"])
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        if self.platform == "darwin":
            # ditto keeps the bundle's symlinks and permissions (zipfile doesn't)
            subprocess.run(["ditto", "-x", "-k", zpath, out], check=True, timeout=300,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            top, inner, _ = layout("darwin")
            staged = os.path.join(out, top)
            if not os.path.isfile(os.path.join(staged, inner)):
                raise ValueError("unexpected archive layout")
        else:
            with zipfile.ZipFile(zpath) as z:
                for name in z.namelist():
                    if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                        raise ValueError("unsafe path in archive")
                z.extractall(out)
            top, inner, _ = layout("win32", self.legacy)
            staged = os.path.join(out, top)
            if not os.path.isfile(os.path.join(staged, inner)):
                raise ValueError("unexpected archive layout")
        os.remove(zpath)
        self._cleanup(keep=info["version"])
        return staged

    def _cleanup(self, keep):
        for name in os.listdir(self.dir):
            if name != keep and not name.startswith(f"LeagueRemote-{keep}"):
                path = os.path.join(self.dir, name)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else _remove(path)

    # --- phone request ---
    def request_check(self, now=None):
        """The connected phone needs a newer desktop: check (and install) right away instead of waiting for
        the next 2-hourly check. Takes nothing from the phone (no URL, no version): it only moves the
        regular GitHub check forward. Rate-limited to one GitHub check per REQUEST_COOLDOWN.

        Returns True if a check / install was started, False if one is already running or it was too soon.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.state in ("checking", "downloading", "installing"):
                self.requested = True
                return False
            if self.state != "ready":
                if self._last_request is not None and now - self._last_request < REQUEST_COOLDOWN:
                    return False
                self._last_request = now
                self.state, self.error = "checking", None  # the phone sees "checking" from its next poll on
            self.requested = True
        if self.on_requested is not None:
            try:
                self.on_requested()
            except Exception:  # noqa: BLE001 - showing the window is a courtesy, never blocks the update
                pass
        threading.Thread(target=self._requested_run, name="kumanda-update-now", daemon=True).start()
        return True

    def _requested_run(self):
        if self.state != "ready":
            self.check()
        if self.state == "ready":
            try:
                self.try_install()
            except Exception as e:  # noqa: BLE001
                self.state, self.error = "error", f"{type(e).__name__}: {e}"

    # --- install ---
    def _expire_install(self, now=None):
        """"installing" for longer than INSTALL_TIMEOUT: the app did not quit, so the swap never ran."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if (self.state == "installing" and self._installing_at is not None
                    and now - self._installing_at > INSTALL_TIMEOUT):
                self.state, self.error = "error", "install did not finish"
                self._installing_at = None
                self.requested = False
                self.log("  update: install did not finish, giving up for now")

    def try_install(self):
        """Ready and allowed now -> start the swap script and quit the app. Returns True if started."""
        if self.state != "ready" or self.staged is None:
            return False
        phase, phone = self.phase_and_phone()
        # Requested by the phone: its being connected doesn't hold the install back.
        if not can_install(phase, phone and not self.requested):
            return False
        target = self.target()
        if target is None:
            return False
        with self._lock:  # the background loop and a phone request may both get here
            if self.state != "ready":
                return False
            self.state = "installing"
            self._installing_at = time.monotonic()
        try:
            self._start_script(target)
        except Exception:
            with self._lock:
                self.state, self._installing_at = "error", None  # the script did not start: not "installing"
            raise
        self.log(f"  update: installing {self.version}, the app will restart")
        if self.quit_app is not None:
            self.quit_app()
        return True

    def _start_script(self, target):
        args = relaunch_args(self.argv, bool(self.window_hidden()))
        os.makedirs(self.dir, exist_ok=True)
        if self.platform == "darwin":
            script = os.path.join(self.dir, "apply.sh")
            with open(script, "w", encoding="utf-8") as f:
                env = {k: os.environ[k] for k in RELAUNCH_ENV if os.environ.get(k)}
                f.write(mac_script(os.getpid(), target, self.staged, args, env))
            subprocess.Popen(["/bin/sh", script], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        else:
            script = os.path.join(self.dir, "apply.cmd")
            with open(script, "w", encoding="ascii", newline="") as f:
                f.write(win_script(os.getpid()))
            # DETACHED_PROCESS overrides CREATE_NO_WINDOW when both are set.
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            subprocess.Popen(["cmd.exe", "/d", "/c", script], creationflags=flags, close_fds=True,
                             env={**os.environ, **win_env(target, self.staged, args, layout("win32", self.legacy)[2])},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # --- background loop ---
    def start(self, first_delay=FIRST_CHECK_DELAY):
        # Leftovers of an earlier update (the unpacked app that is now installed, a half download)
        shutil.rmtree(self.dir, ignore_errors=True)
        threading.Thread(target=self._run, args=(first_delay,), name="kumanda-update", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self, first_delay):
        if self._stop.wait(first_delay):
            return
        next_check = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            self._expire_install(now)
            if now >= next_check and self.state not in ("ready", "installing"):
                self.check()
                next_check = now + CHECK_INTERVAL
            if self.state == "ready":
                try:
                    self.try_install()  # on success the app quits; if it does not, _expire_install reports it
                except Exception as e:  # noqa: BLE001
                    self.state, self.error = "error", f"{type(e).__name__}: {e}"
                    _report(e, "install")
            self._stop.wait(GATE_INTERVAL)


def _report(exc, step):
    """Telemetry: updater failures become error reports (no-op when telemetry is off)."""
    try:
        import kumanda_telemetry
        kumanda_telemetry.exception("updater", exc, context={"step": step})
    except Exception:  # noqa: BLE001
        pass


def enabled(frozen, env=None):
    env = os.environ if env is None else env
    return bool(frozen) and env.get("KUMANDA_NO_UPDATE") != "1"


def _writable(folder):
    probe = os.path.join(folder, ".league-remote-write-test")
    try:
        with open(probe, "w") as f:
            f.write("")
        os.remove(probe)
        return True
    except OSError:
        return False


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
