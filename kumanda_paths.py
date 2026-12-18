"""Kumanda - file paths and access key.

Writable data (.kumanda_key, autopilot.json, debug/):
  - Running from source (python3 server.py): in the repo folder, as before.
  - Packaged app (PyInstaller): in the per-user data folder:
      macOS   ~/Library/Application Support/Kumanda
      Windows %APPDATA%\\Kumanda
      Linux   ~/.local/share/kumanda  (under $XDG_DATA_HOME if set)
  - The KUMANDA_DATA_DIR environment variable overrides both.

So the phone's pairing survives, the key is copied between the two folders (if missing).
Uses only the Python standard library.
"""

import ntpath
import os
import posixpath
import secrets
import shutil
import sys

KEY_NAME = ".kumanda_key"
AUTO_NAME = "autopilot.json"
# Files migrated to keep pairing/settings
MIGRATED = (KEY_NAME, AUTO_NAME)


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def resource_dir(here):
    """Root of the read-only files (web/): the folder PyInstaller unpacks to, if packaged."""
    return getattr(sys, "_MEIPASS", None) or here


def user_data_dir(platform=None, env=None, home=None):
    """Per-user data folder for the OS (does not create it).

    The path is joined with the target platform's rules (tests may ask for another platform).
    """
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    if platform.startswith("win"):
        base = env.get("APPDATA") or ntpath.join(home, "AppData", "Roaming")
        return ntpath.join(base, "Kumanda")
    if platform == "darwin":
        return posixpath.join(home, "Library", "Application Support", "Kumanda")
    base = env.get("XDG_DATA_HOME") or posixpath.join(home, ".local", "share")
    return posixpath.join(base, "kumanda")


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
    - Packaged: the user folder. If it has no key, it is copied from KUMANDA_LEGACY_DIR
      (if given).
    """
    env = os.environ if env is None else env
    frozen = is_frozen() if frozen is None else frozen
    override = env.get("KUMANDA_DATA_DIR")
    if override:
        os.makedirs(override, exist_ok=True)
        return override
    user_dir = user_data_dir(platform, env, home)
    if not frozen:
        if os.path.isfile(os.path.join(here, KEY_NAME)):
            migrate(here, user_dir)
        return here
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
