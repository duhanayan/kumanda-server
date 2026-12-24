# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe: dist/League Remote.app on macOS, dist/League Remote/League Remote.exe on Windows (one folder).
#
#     pip install -r requirements-dev.txt
#     pyinstaller --noconfirm league-remote.spec
#
# The same run builds the old-name copies for the Kumanda-*.zip release files, which desktops before 1.7.3 update from
# (they look for those names and check this layout; see kumanda_update / kumanda_rename):
#   macOS    dist/Kumanda.app (executable Contents/MacOS/Kumanda, otherwise the same bundle and bundle id)
#   Windows  dist/Kumanda with Kumanda.exe AND League Remote.exe (the old updater starts Kumanda.exe, which then moves
#            the install to League Remote.exe)
#
# One folder (onedir) on purpose: as a single file, pywebview/pythonnet (WebView2) unpack to a temp
# folder on every launch; slower and more prone to antivirus false positives.
import os
import re
import sys

APP = "League Remote"
LEGACY = "Kumanda"

ROOT = os.path.abspath(SPECPATH)
ICON_DIR = os.path.join(ROOT, "assets", "icon")
with open(os.path.join(ROOT, "kumanda_desktop.py"), encoding="utf-8") as f:
    VERSION = re.search(r'__version__ = "([^"]+)"', f.read()).group(1)

a = Analysis(
    [os.path.join(ROOT, "kumanda_desktop.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "web"), "web"),
           # tray / menu bar icon
           (os.path.join(ICON_DIR, "kumanda.png"), os.path.join("assets", "icon")),
           (os.path.join(ICON_DIR, "menu-bar-template.png"), os.path.join("assets", "icon")),
           (os.path.join(ICON_DIR, "menu-bar-template@2x.png"), os.path.join("assets", "icon")),
           (os.path.join(ICON_DIR, "notification-mark.png"), os.path.join("assets", "icon")),
           (os.path.join(ICON_DIR, "kumanda.ico"), os.path.join("assets", "icon"))],
    # server imports are not dynamic, but kumanda_desktop imports server inside a function.
    # httpx/h2/cryptography: notifications (kumanda_apns imports them on the first send).
    hiddenimports=["server", "kumanda_update", "kumanda_paths", "kumanda_pairing", "kumanda_push", "kumanda_push_events",
                   "kumanda_apns", "kumanda_discovery", "kumanda_winproc",
                   "segno", "zeroconf", "httpx", "h2", "hpack", "hyperframe", "certifi",
                   "cryptography.hazmat.primitives.asymmetric.ec", "kumanda_tray", "kumanda_rename", "kumanda_winid",
                   "kumanda_hang"]
                  # Tray: pystray on Windows (backend chosen at runtime), PyObjC on macOS.
                  + (["kumanda_tray_win", "pystray._win32", "PIL.Image"] if sys.platform == "win32" else [])
                  + (["kumanda_tray_mac", "PyObjCTools.AppHelper"] if sys.platform == "darwin" else []),
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

def version_info():
    """Windows version resource: Explorer, Task Manager and notifications show "League Remote" from FileDescription
    instead of the exe file name."""
    from PyInstaller.utils.win32 import versioninfo as vi
    nums = tuple(int(x) for x in (VERSION.split(".") + ["0", "0", "0"])[:4])
    strings = [vi.StringStruct(k, v) for k, v in (
        ("CompanyName", "League Remote"), ("FileDescription", "League Remote"), ("FileVersion", VERSION),
        ("InternalName", "League Remote"), ("OriginalFilename", "League Remote.exe"), ("ProductName", "League Remote"),
        ("ProductVersion", VERSION), ("LegalCopyright", "League Remote"))]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1,
                             subtype=0x0, date=(0, 0)),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", strings)]),
              vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])])])


def make_exe(name):
    return EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=name,
        console=False,  # windowed app: no console window on Windows
        icon=os.path.join(ICON_DIR, "kumanda.icns" if sys.platform == "darwin" else "kumanda.ico"),
        upx=False,
        target_arch=None,
        version=version_info() if sys.platform == "win32" else None,
    )


exe = make_exe(APP)
coll = COLLECT(exe, a.binaries, a.datas, name=APP, upx=False)
legacy_exe = make_exe(LEGACY)
if sys.platform == "win32":
    # One folder with both exes: the old updater copies it over the install and starts Kumanda.exe.
    legacy_coll = COLLECT(legacy_exe, exe, a.binaries, a.datas, name=LEGACY, upx=False)
else:
    legacy_coll = COLLECT(legacy_exe, a.binaries, a.datas, name=LEGACY, upx=False)

# Explorer marks every file it extracts from a downloaded zip as "from the internet" (Zone.Identifier), and
# .NET Framework then refuses to load pythonnet's Python.Runtime.dll and the WebView2 assemblies: the window
# cannot open. The app removes the marks at start, but under Program Files a normal user may not change the files.
# This config, read by .NET for the exe of the same name, lets it load marked assemblies, so no admin rights are needed.
EXE_CONFIG = ('<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n  <runtime>\n'
              '    <loadFromRemoteSources enabled="true"/>\n  </runtime>\n</configuration>\n')
if sys.platform == "win32":
    for folder, names in ((APP, (APP,)), (LEGACY, (LEGACY, APP))):
        for name in names:
            with open(os.path.join(DISTPATH, folder, name + ".exe.config"), "w", encoding="utf-8") as f:
                f.write(EXE_CONFIG)


def make_bundle(collection, name):
    return BUNDLE(
        collection,
        name=name + ".app",
        icon=os.path.join(ICON_DIR, "kumanda.icns"),
        bundle_identifier="com.duhanayan.kumanda.desktop",
        version=VERSION,
        info_plist={
            "CFBundleName": "League Remote",
            "CFBundleDisplayName": "League Remote",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.utilities",
            # Server runs from the menu bar with a hidden window: if App Nap suspends it, the phone cannot connect
            # (kumanda_awake.prevent_app_nap also declares this at runtime).
            "LSAppNapIsDisabled": True,
            # The server only opens the page on 127.0.0.1 (http): ATS allows it via the local networking exception
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )


if sys.platform == "darwin":
    app = make_bundle(coll, APP)
    legacy_app = make_bundle(legacy_coll, LEGACY)
