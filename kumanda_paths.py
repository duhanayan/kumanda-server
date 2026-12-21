"""League Remote - file paths, app names and access key.

Writable data (.kumanda_key, autopilot.json, debug/):
  - Running from source (python3 server.py): in the repo folder, as before.
  - Packaged app (PyInstaller): in the per-user data folder:
      macOS   ~/Library/Application Support/League Remote
      Windows %APPDATA%\\League Remote
      Linux   ~/.local/share/league-remote  (under $XDG_DATA_HOME if set)
  - The KUMANDA_DATA_DIR environment variable overrides both.

The app was called Kumanda before 1.7.3 and kept its data in a "Kumanda" folder. The first packaged start of a newer
version moves that folder to the new name (one rename, so the pairing key, paired phones and settings come along).
If the rename fails (a file still in use), the old folder is used as it is and the move is tried again next start.

So the phone's pairing survives, the key is copied between the two folders (if missing).
Uses only the Python standard library.
"""

import ntpath
import os
import posixpath
import secrets
import shutil
import sys

# Names the user sees: app, executable, bundle, folders. LEGACY_* is the name before 1.7.3 (still recognised so older
# installs move over; see kumanda_rename). The key file name and the protocol names (Bonjour _kumanda._tcp, X-Kumanda-*
# headers, the kumanda:// link scheme) stay: phones and older desktops depend on them and users never see them.
APP_NAME = "League Remote"
LEGACY_APP_NAME = "Kumanda"
WIN_EXE = APP_NAME + ".exe"
LEGACY_WIN_EXE = LEGACY_APP_NAME + ".exe"
MAC_BUNDLE = APP_NAME + ".app"
LEGACY_MAC_BUNDLE = LEGACY_APP_NAME + ".app"
LINUX_DIR = "league-remote"
LEGACY_LINUX_DIR = "kumanda"

KEY_NAME = ".kumanda_key"
AUTO_NAME = "autopilot.json"
# Files migrated to keep pairing/settings
MIGRATED = (KEY_NAME, AUTO_NAME)
# Copied from the old data folder when both old and new exist: pairing, paired phones, settings.
LEGACY_KEEP = (KEY_NAME, AUTO_NAME, "push_devices.json", "desktop.json", "telemetry.json")


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def resource_dir(here):
    """Root of the read-only files (web/): the folder PyInstaller unpacks to, if packaged."""
    return getattr(sys, "_MEIPASS", None) or here


def user_data_dir(platform=None, env=None, home=None, legacy=False):
    """Per-user data folder for the OS (does not create it). [legacy]: the folder of versions before 1.7.3.

    The path is joined with the target platform's rules (tests may ask for another platform).
    """
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    if platform.startswith("win"):
        base = env.get("APPDATA") or ntpath.join(home, "AppData", "Roaming")
        return ntpath.join(base, LEGACY_APP_NAME if legacy else APP_NAME)
    if platform == "darwin":
        return posixpath.join(home, "Library", "Application Support", LEGACY_APP_NAME if legacy else APP_NAME)
    base = env.get("XDG_DATA_HOME") or posixpath.join(home, ".local", "share")
    return posixpath.join(base, LEGACY_LINUX_DIR if legacy else LINUX_DIR)


def instance_alive(data_dir, timeout=0.3):
    """True if a desktop app that uses [data_dir] is running right now (its single-instance socket answers).
    Only connects; sends nothing, so the running app does not react."""
    import json
    import socket
    try:
        with open(os.path.join(data_dir, "desktop-instance.json"), encoding="utf-8") as f:
            port = int(json.load(f)["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def move_legacy_dir(new_dir, old_dir, rename=os.rename, alive=instance_alive):
    """Moves the pre-1.7.3 data folder to the new name. Returns the folder to use.

    - Only the old folder exists: renamed in one step. If that fails (a file in use, no permission) the old folder is
      returned and used as it is; the next start tries again.
    - Both exist (the new one was made by a newer version that could not move the old one, or by hand): the new one
      wins, and the pairing files it lacks are copied over from the old one (never overwritten). The old folder is left.
    - Only the new one, or neither: the new one.
    - An older app still runs from the old folder ([alive]): the old folder, untouched. Moving it under a running app
      would leave that app writing to a folder that is gone (macOS allows the rename), and this start then hands over
      to the running app anyway (single instance).
    """
    if not os.path.isdir(old_dir) or os.path.abspath(old_dir) == os.path.abspath(new_dir):
        return new_dir
    if not os.path.exists(new_dir):
        if alive(old_dir):
            return old_dir
        try:
            os.makedirs(os.path.dirname(new_dir) or ".", exist_ok=True)
            rename(old_dir, new_dir)
            return new_dir
        except OSError:
            return old_dir
    if os.path.isdir(new_dir):
        migrate(old_dir, new_dir, LEGACY_KEEP)
        return new_dir
    return old_dir  # a file of that name is in the way

def migrate(src_dir, dst_dir, names=MIGRATED):
    """Copies files that are in src but not in dst (never overwrites). Returns the copied ones."""
    copied = []
    if not src_dir or not dst_dir or os.path.abspath(src_dir) == os.path.abspath(dst_dir):
        return copied
    for name in names:
        src, dst = os.path.join(src_dir, name), os.path.join(dst_dir, name)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                os.makedirs(dst_dir, exist_ok=True)
                shutil.copy2(src, dst)
                if name == KEY_NAME:
                    _private(dst)
                copied.append(name)
            except OSError:
                pass
    return copied


def resolve_data_dir(here, frozen=None, env=None, platform=None, home=None):
    """Picks the writable data folder, creates it if needed and migrates the old key.

    - From source: the repo folder (backward compatible). If the repo has a key and the user folder
      does not, it is copied there too, so a later installed app opens with the same key.
    - Packaged: the user folder. The pre-1.7.3 "Kumanda" folder is moved to the new name first (move_legacy_dir).
      If it has no key, it is copied from KUMANDA_LEGACY_DIR (if given).
    """
    env = os.environ if env is None else env
    frozen = is_frozen() if frozen is None else frozen
    override = env.get("KUMANDA_DATA_DIR")
    if override:
        os.makedirs(override, exist_ok=True)
        return override
    user_dir = user_data_dir(platform, env, home)
    if not frozen:
        # Not while a "Kumanda" folder (an installed app before 1.7.3) exists: a new folder with the repo's key would win
        # over that app's pairing when it moves (move_legacy_dir).
        legacy_dir = user_data_dir(platform, env, home, legacy=True)
        if os.path.isfile(os.path.join(here, KEY_NAME)) and not os.path.isdir(legacy_dir):
            migrate(here, user_dir)
        return here
    user_dir = move_legacy_dir(user_dir, user_data_dir(platform, env, home, legacy=True))
    os.makedirs(user_dir, exist_ok=True)
    legacy = env.get("KUMANDA_LEGACY_DIR")
    if legacy:
        migrate(legacy, user_dir)
    return user_dir


# ---------------------------------------------------------------------------
# Access key
# ---------------------------------------------------------------------------
def new_key():
    return secrets.token_urlsafe(6)


def _private(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_key(path, key):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(key)
    _private(tmp)
    os.replace(tmp, path)
    return key


def load_or_create_key(path):
    if os.path.exists(path):
        with open(path) as f:
            key = f.read().strip()
            if key:
                return key
    return write_key(path, new_key())


def rotate_key(path, old=None):
    """Generates and writes a new key; never the same as the old one."""
    key = new_key()
    while key == old:
        key = new_key()
    return write_key(path, key)
