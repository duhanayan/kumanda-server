# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe: dist/Kumanda.app on macOS, dist/Kumanda/Kumanda.exe on Windows (one folder).
#
#     pip install -r requirements-dev.txt
#     pyinstaller --noconfirm kumanda.spec
#
# One folder (onedir) on purpose: as a single file, pywebview/pythonnet (WebView2) unpack to a temp
# folder on every launch; slower and more prone to antivirus false positives.
import os
import re
import sys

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
           (os.path.join(ICON_DIR, "kumanda.ico"), os.path.join("assets", "icon"))],
    # server imports are not dynamic, but kumanda_desktop imports server inside a function.
    # httpx/h2/cryptography: notifications (kumanda_apns imports them on the first send).
    hiddenimports=["server", "kumanda_update", "kumanda_paths", "kumanda_pairing", "kumanda_push", "kumanda_push_events",
                   "kumanda_apns", "kumanda_discovery", "kumanda_winproc", "kumanda_hang",
                   "segno", "zeroconf", "httpx", "h2", "hpack", "hyperframe", "certifi",
                   "cryptography.hazmat.primitives.asymmetric.ec", "kumanda_tray"]
                  # Tray: pystray on Windows (backend chosen at runtime), PyObjC on macOS.
                  + (["kumanda_tray_win", "pystray._win32", "PIL.Image"] if sys.platform == "win32" else [])
                  + (["kumanda_tray_mac", "PyObjCTools.AppHelper"] if sys.platform == "darwin" else []),
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Kumanda",
    console=False,  # windowed app: no console window on Windows
    icon=os.path.join(ICON_DIR, "kumanda.icns" if sys.platform == "darwin" else "kumanda.ico"),
    upx=False,
    target_arch=None,
)

coll = COLLECT(exe, a.binaries, a.datas, name="Kumanda", upx=False)

if sys.platform == "win32":
    # Explorer marks every file it extracts from a downloaded zip as "from the internet" (Zone.Identifier), and
    # .NET Framework then refuses to load pythonnet's Python.Runtime.dll and the WebView2 assemblies: the window
    # cannot open. Kumanda removes the marks at start, but under Program Files a normal user may not change the files.
    # This config, read by .NET for Kumanda.exe, lets it load marked assemblies, so no admin rights are needed.
    with open(os.path.join(DISTPATH, "Kumanda", "Kumanda.exe.config"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n  <runtime>\n'
                '    <loadFromRemoteSources enabled="true"/>\n  </runtime>\n</configuration>\n')

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Kumanda.app",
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
