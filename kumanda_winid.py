"""League Remote - Windows app identity for notifications.

Windows names the sender of a notification (the tray's "League Remote is in the system tray" toast) after the
process's AppUserModelID. Without one it falls back to the exe file name ("Kumanda.exe") and a generic, blurry icon.
At start the packaged app:
  - registers its ID under HKCU\\Software\\Classes\\AppUserModelId\\<ID> with DisplayName "League Remote" and the app
    icon (IconUri), the documented way for unpackaged apps (no shortcut needed, so zip installs get it too), and
  - sets that ID on its own process (SetCurrentProcessExplicitAppUserModelID), before the tray icon is created.
The installer also sets the ID on its Start menu shortcut and removes the registry key on uninstall.
"""

import os
import sys

APP_ID = "LeagueRemote.App"
KEYS = r"Software\Classes\AppUserModelId"
KEY = KEYS + "\\" + APP_ID
# Earlier test builds registered this ID with an icon without alpha, and Windows keeps the icon it first read for an
# ID (shown with inverted colors). A new ID makes it read the icon again; the old entry is removed.
OLD_APP_IDS = ("LeagueRemote.Desktop",)
DISPLAY_NAME = "League Remote"
ICON_BACKGROUND = "FF0B1220"  # the app's dark navy, ARGB
# 256 px PNG with an alpha channel. Windows draws an image without one (like the 1024 px RGB kumanda.png) with
# inverted colors in the notification header. A new file name also makes Windows read the icon again instead of a
# cached copy for the ID.
NOTIFICATION_ICON = "notification-256.png"


def values(icon_path):
    """Registry values for the ID (name -> text)."""
    return {"DisplayName": DISPLAY_NAME, "IconUri": icon_path, "IconBackgroundColor": ICON_BACKGROUND}


def register(icon_path, winreg=None, shell32=None):
    """Writes the registry entry and sets the process ID. Returns True if both worked. Windows only."""
    if winreg is None:
        import winreg  # noqa: PLC0415
    if shell32 is None:
        import ctypes
        shell32 = ctypes.windll.shell32
    ok = True
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            for name, value in values(icon_path).items():
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    except OSError:
        ok = False
    for old in OLD_APP_IDS:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEYS + "\\" + old)
        except OSError:
            pass
    try:
        ok = shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID) == 0 and ok  # S_OK
    except Exception:  # noqa: BLE001
        ok = False
    return ok


def setup():
    """At start of the packaged Windows app; never raises."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        import kumanda_paths
        here = kumanda_paths.resource_dir(os.path.dirname(os.path.abspath(__file__)))
        return register(os.path.join(here, "assets", "icon", NOTIFICATION_ICON))
    except Exception:  # noqa: BLE001
        return False
