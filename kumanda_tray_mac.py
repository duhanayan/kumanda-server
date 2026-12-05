"""Kumanda — macOS menü çubuğu simgesi (PyObjC, ana iş parçacığında).

pywebview ve pystray ikisi de macOS'te ana iş parçacığını ister; bu yüzden pystray yerine
NSStatusItem doğrudan kullanılır ve her AppKit çağrısı AppHelper.callAfter ile ana iş
parçacığına gönderilir.

- Pencerenin kırmızı düğmesi pencereyi gizler (pywebview'in pencere temsilcisine kategoriyle
  windowShouldClose: eklenir); uygulama Dock'tan çekilip yalnız menü çubuğunda kalır
  (NSApplicationActivationPolicyAccessory). Sarı düğme macOS alışkanlığı gereği Dock'a küçültür.
- Menü çubuğu simgesine sol tık pencereyi açar, sağ tık (veya ⌃ tık) menüyü gösterir.
- Dock simgesine / Finder'da uygulamaya tekrar tıklamak (applicationShouldHandleReopen) pencereyi açar.
- ⌘Q ve menüdeki Çıkış gerçekten kapatır (applicationShouldTerminate: değişmedi).
"""

import os
import subprocess

import AppKit
import Foundation
import objc
from PyObjCTools import AppHelper
from webview.platforms import cocoa

import kumanda_paths

_controller = None  # main() kurunca TrayController

REGULAR = AppKit.NSApplicationActivationPolicyRegular
ACCESSORY = AppKit.NSApplicationActivationPolicyAccessory


class WindowDelegate(objc.Category(cocoa.BrowserView.WindowDelegate)):
    @objc.typedSelector(b"Z@:@")
    def windowShouldClose_(self, window):
        c = _controller
        if c is not None and not c.quitting:
            c.hide()
            return False
        i = cocoa.BrowserView.get_instance("window", window)
        return bool(cocoa.BrowserView.should_close(i.pywebview_window)) if i else True


class AppDelegate(objc.Category(cocoa.BrowserView.AppDelegate)):
    @objc.typedSelector(b"Z@:@Z")
    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
        if _controller is not None:
            _controller.show()
        return True


class KumandaStatusTarget(AppKit.NSObject):
    def clicked_(self, sender):
        ev = AppKit.NSApp.currentEvent()
        right = ev is not None and (
            ev.type() == AppKit.NSEventTypeRightMouseUp
            or ev.modifierFlags() & AppKit.NSEventModifierFlagControl)
        if right and _tray is not None:
            _tray.pop_menu()
        elif _controller is not None:
            _controller.show()

    def open_(self, sender):
        if _controller is not None:
            _controller.show()

    def toggleAutostart_(self, sender):
        if _controller is not None:
            _controller.toggle_autostart()

    def quit_(self, sender):
        if _controller is not None:
            _controller.quit()


_tray = None


def icon_path():
    here = kumanda_paths.resource_dir(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "assets", "icon", "kumanda.png")


def applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MacTray:
    def __init__(self, window):
        self.window = window
        self.controller = None
        self.item = None
        self.menu = None
        self.auto_item = None
        self.target = None

    # --- TrayController arka ucu ---
    def show_window(self):
        def show():
            app = AppKit.NSApp
            app.setActivationPolicy_(REGULAR)
            ns = self.window.native
            if ns is not None:
                if ns.isMiniaturized():
                    ns.deminiaturize_(None)
                ns.makeKeyAndOrderFront_(None)
            app.activateIgnoringOtherApps_(True)
        AppHelper.callAfter(show)

    def hide_window(self):
        def hide():
            ns = self.window.native
            if ns is not None:
                ns.orderOut_(None)
            AppKit.NSApp.setActivationPolicy_(ACCESSORY)  # Dock'tan çekil, menü çubuğunda kal
        AppHelper.callAfter(hide)

    def notify(self, title, text):
        # İmzasız uygulamada da çalışan en basit yol; en iyi çaba (izin yoksa görünmez).
        try:
            subprocess.Popen(
                ["osascript", "-e", f"display notification {applescript_string(text)} "
                                    f"with title {applescript_string(title)}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def refresh_menu(self):
        def refresh():
            if self.auto_item is not None and self.controller is not None:
                self.auto_item.setState_(1 if self.controller.autostart_enabled() else 0)
        AppHelper.callAfter(refresh)

    def quit_app(self):
        AppHelper.callAfter(AppKit.NSApp.terminate_, None)

    # --- kurulum ---
    def pop_menu(self):
        self.item.setMenu_(self.menu)
        self.item.button().performClick_(None)
        self.item.setMenu_(None)

    def install(self, controller, hidden=False):
        global _controller, _tray
        _controller, _tray = controller, self
        self.controller = controller
        AppHelper.callAfter(self._build, hidden)

    def _build(self, hidden):
        c, t = self.controller, self.controller.text
        self.target = KumandaStatusTarget.alloc().init()
        menu = AppKit.NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def add(title, action):
            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
            mi.setTarget_(self.target)
            menu.addItem_(mi)
            return mi

        add(t["open"], "open:")
        self.auto_item = add(t["autostart"], "toggleAutostart:")
        self.auto_item.setEnabled_(c.autostart_available())
        self.auto_item.setState_(1 if c.autostart_enabled() else 0)
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        add(t["quit"], "quit:")
        self.menu = menu

        item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSSquareStatusItemLength)
        button = item.button()
        image = AppKit.NSImage.alloc().initWithContentsOfFile_(icon_path())
        if image is not None:
            image.setSize_(Foundation.NSMakeSize(18, 18))
            button.setImage_(image)
        else:
            button.setTitle_("K")
        button.setToolTip_("Kumanda")
        button.setTarget_(self.target)
        button.setAction_("clicked:")
        button.sendActionOn_(AppKit.NSEventMaskLeftMouseUp | AppKit.NSEventMaskRightMouseUp)
        self.item = item
        if hidden:
            AppKit.NSApp.setActivationPolicy_(ACCESSORY)


def self_test_info():
    d = cocoa.BrowserView.WindowDelegate.alloc().init()
    a = cocoa.BrowserView.AppDelegate.alloc().init()
    return {"backend": "pyobjc",
            "windowShouldClose": bool(d.respondsToSelector_("windowShouldClose:")),
            "reopen": bool(a.respondsToSelector_("applicationShouldHandleReopen:hasVisibleWindows:")),
            "icon": os.path.exists(icon_path())}
