"""League Remote - macOS menu bar icon (PyObjC, on the main thread).

pywebview and pystray both want the main thread on macOS, so NSStatusItem is used directly
instead of pystray and every AppKit call is sent to the main thread with AppHelper.callAfter.

- The window's red button hides the window (windowShouldClose: is added to pywebview's window
  delegate via a category); the app leaves the Dock and stays only in the menu bar
  (NSApplicationActivationPolicyAccessory). The yellow button minimizes to the Dock, as usual on macOS.
- Left click on the menu bar icon opens the window, right click (or ⌃ click) shows the menu.
- Clicking the Dock icon / the app in Finder again (applicationShouldHandleReopen) opens the window.
- ⌘Q and Quit in the menu really quit (applicationShouldTerminate: unchanged).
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


class LeagueRemoteStatusTarget(AppKit.NSObject):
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

    def quit_(self, sender):
        if _controller is not None:
            _controller.quit()


_tray = None


def icon_path():
    here = kumanda_paths.resource_dir(os.path.dirname(os.path.abspath(__file__)))
    # Black mark on a transparent canvas (scripts/make_icons.py); "@2x" next to it is the Retina version.
    return os.path.join(here, "assets", "icon", "menu-bar-template.png")


def menu_bar_image():
    """18 pt template image with a 1x and a 2x representation, or None when the files are missing."""
    size = Foundation.NSMakeSize(18, 18)
    image = AppKit.NSImage.alloc().initWithSize_(size)
    base, ext = os.path.splitext(icon_path())
    for path in (base + ext, base + "@2x" + ext):
        rep = AppKit.NSImageRep.imageRepWithContentsOfFile_(path)
        if rep is not None:
            rep.setSize_(size)
            image.addRepresentation_(rep)
    if not image.representations():
        return None
    # Template: macOS uses only the shape and paints it white or black like the other menu bar icons.
    image.setTemplate_(True)
    return image


def applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MacTray:
    def __init__(self, window):
        self.window = window
        self.controller = None
        self.item = None
        self.menu = None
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
            AppKit.NSApp.setActivationPolicy_(ACCESSORY)  # leave the Dock, stay in the menu bar
        AppHelper.callAfter(hide)

    def notify(self, title, text):
        # Simplest way that also works in an unsigned app; best effort (not shown without permission).
        try:
            subprocess.Popen(
                ["osascript", "-e", f"display notification {applescript_string(text)} "
                                    f"with title {applescript_string(title)}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def quit_app(self):
        AppHelper.callAfter(AppKit.NSApp.terminate_, None)

    # --- setup ---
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
        t = self.controller.text
        self.target = LeagueRemoteStatusTarget.alloc().init()
        menu = AppKit.NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def add(title, action):
            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
            mi.setTarget_(self.target)
            menu.addItem_(mi)
            return mi

        add(t["open"], "open:")
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        add(t["quit"], "quit:")
        self.menu = menu

        item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSSquareStatusItemLength)
        button = item.button()
        image = menu_bar_image()
        if image is not None:
            button.setImage_(image)
        else:
            button.setTitle_("K")
        button.setToolTip_("League Remote")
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
