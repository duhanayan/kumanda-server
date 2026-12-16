# -*- mode: python ; coding: utf-8 -*-
# PyInstaller tarifi: macOS'te dist/Kumanda.app, Windows'ta dist/Kumanda/Kumanda.exe (tek klasör).
#
#     pip install -r requirements-dev.txt
#     pyinstaller --noconfirm kumanda.spec
#
# Tek klasör (onedir) seçildi: pywebview/pythonnet (WebView2) tek dosyada her açılışta geçici
# klasöre açılıyor; hem yavaş hem de antivirüslerin yanlış alarm vermesine daha yatkın.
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
           # tepsi / menü çubuğu simgesi
           (os.path.join(ICON_DIR, "kumanda.png"), os.path.join("assets", "icon")),
           (os.path.join(ICON_DIR, "kumanda.ico"), os.path.join("assets", "icon"))],
    # server içe aktarmaları dinamik değil ama kumanda_desktop server'ı fonksiyon içinde aktarıyor.
    # httpx/h2/cryptography: bildirimler (kumanda_apns bunları ilk gönderimde içe aktarır).
    hiddenimports=["server", "kumanda_update", "kumanda_paths", "kumanda_pairing", "kumanda_push", "kumanda_push_events",
                   "kumanda_apns", "kumanda_discovery", "segno", "zeroconf", "httpx", "h2", "hpack", "hyperframe", "certifi",
                   "cryptography.hazmat.primitives.asymmetric.ec", "kumanda_tray"]
                  # Tepsi: Windows'ta pystray (arka ucu çalışma anında seçiliyor), macOS'te PyObjC.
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
    console=False,  # pencereli uygulama: Windows'ta konsol penceresi açılmaz
    icon=os.path.join(ICON_DIR, "kumanda.icns" if sys.platform == "darwin" else "kumanda.ico"),
    upx=False,
    target_arch=None,
)

coll = COLLECT(exe, a.binaries, a.datas, name="Kumanda", upx=False)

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
            # Menü çubuğunda gizli pencereyle çalışan sunucu: App Nap onu uyutursa telefon bağlanamaz
            # (kumanda_awake.prevent_app_nap çalışırken de bildirir).
            "LSAppNapIsDisabled": True,
            # Sunucu sadece 127.0.0.1'deki sayfayı açıyor (http): ATS bunu yerel ağ istisnasıyla geçirir
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
