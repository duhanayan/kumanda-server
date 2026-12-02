#!/usr/bin/env python3
"""
LoL Kumanda — masaüstü uygulaması.

HTTP sunucusunu (server.py) arka planda başlatır ve yerel bir pencerede eşleştirme
QR kodunu, bağlantı durumunu ve "Yeni kod oluştur" düğmesini gösterir. Pencere
kapanınca sunucu da kapanır.

    pip install -r requirements.txt
    python3 kumanda_desktop.py [--port 8765]

Pencere: pywebview (macOS'te WKWebView, Windows'ta WebView2).
"""

import argparse
import os
import sys
import threading

__version__ = "1.2.2"
APP_NAME = "Kumanda"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="LoL Kumanda masaüstü uygulaması")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")),
                    help="dinlenecek port (varsayılan: PORT ortam değişkeni veya 8765)")
    ap.add_argument("--debug", action="store_true", help="pencerede geliştirici araçlarını aç")
    ap.add_argument("--self-test", metavar="RAPOR", help="pencere açmadan paketi denetle, sonucu JSON dosyasına yaz")
    # macOS bazen uygulamaya -psn_… gibi argümanlar verir; bilinmeyenleri yok say
    args, _ = ap.parse_known_args(argv)
    return args


def port_in_use_html(port):
    return f"""<!doctype html><meta charset="utf-8">
<body style="margin:0;background:#0B1220;color:#EDE3CC;font:15px/1.5 -apple-system,'Segoe UI',sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;text-align:center;padding:24px;box-sizing:border-box">
<div><h2 style="font-weight:400;color:#F2D98C;font-family:Georgia,serif">Kumanda</h2>
<p>Port {port} kullanımda: Kumanda zaten çalışıyor olabilir.<br>
Port {port} is already in use: Kumanda may already be running.</p></div></body>"""



WINDOW_SIZE = (900, 660)
SELF_TEST_PORT = 8796  # öz denetim kullanıcının 8765 portuna dokunmaz


def lock_window(window):
    """Pencereyi tam ekrana alınamaz hale getirir.

    Windows'ta `resizable=False` büyütme düğmesini zaten kapatır. macOS'ta yeşil düğme ve
    Görünüm > Tam Ekran (⌃⌘F) hâlâ çalışır; pencerenin tam ekran davranışını kapatıp menü
    öğesini kaldırıyoruz.
    """
    if sys.platform != "darwin":
        return
    try:
        import AppKit
        from PyObjCTools import AppHelper
    except ImportError:
        return

    def apply():
        ns = window.native
        if ns is None:
            return
        # NSWindowCollectionBehaviorFullScreenNone: tam ekran alanına hiç girmesin.
        ns.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorFullScreenNone)
        zoom = ns.standardWindowButton_(AppKit.NSWindowZoomButton)
        if zoom is not None:
            zoom.setEnabled_(False)
        menu = AppKit.NSApp.mainMenu()
        for top in list(menu.itemArray()) if menu else []:
            sub = top.submenu()
            if sub is None:
                continue
            for item in list(sub.itemArray()):
                if item.action() == "toggleFullScreen:":
                    sub.removeItem_(item)
            if sub.numberOfItems() == 0:
                menu.removeItem_(top)

    AppHelper.callAfter(apply)


def self_test(report_path, port):
    """Paketlenmiş uygulamayı pencere açmadan denetler (CI'da Windows/macOS derlemesi için).

    Tüm modülleri ve pencere altyapısını içe aktarır, sunucuyu başlatıp birkaç istek atar.
    Sonuç JSON olarak yazılır; başarısızsa çıkış kodu 1."""
    import json
    import traceback
    import urllib.request

    report = {"version": __version__, "platform": sys.platform, "steps": {}}

    def step(name, fn):
        try:
            report["steps"][name] = {"ok": True, "info": fn()}
        except Exception:  # noqa: BLE001 - rapora tam hata yazılır
            report["steps"][name] = {"ok": False, "error": traceback.format_exc()}

    def import_webview():
        import webview
        if sys.platform.startswith("win"):
            import clr  # noqa: F401  pythonnet (WebView2 köprüsü)
            from webview.platforms import edgechromium  # noqa: F401
        elif sys.platform == "darwin":
            from webview.platforms import cocoa  # noqa: F401
        return getattr(webview, "__version__", "?")

    step("webview", import_webview)
    step("server", lambda: __import__("server").__name__)
    step("push", lambda: __import__("kumanda_apns").deps_missing())
    step("qr", lambda: bool(__import__("kumanda_pairing").qr_svg("kumanda://pair?v=1")))

    def http():
        import server
        httpd = server.make_server(port)
        real = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{real}"
            req = urllib.request.Request(f"{base}/api/state", headers={"X-Key": server.ACCESS_KEY})
            with urllib.request.urlopen(req, timeout=15) as r:
                state = json.load(r)
            req = urllib.request.Request(f"{base}/desktop.html")
            with urllib.request.urlopen(req, timeout=5) as r:
                page = r.status
            return {"connected": state.get("connected"), "desktopPage": page, "hosts": server.lan_hosts()}
        finally:
            httpd.shutdown()
            httpd.server_close()

    step("http", http)
    report["ok"] = all(v["ok"] for v in report["steps"].values())
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return 0 if report["ok"] else 1


def write_crash_log():
    """Beklenmeyen çökmede hatayı veri klasörüne yazar (Windows'ta pencereli uygulamanın konsolu yok)."""
    import traceback
    try:
        import kumanda_paths
        folder = kumanda_paths.user_data_dir()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "crash.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"--- Kumanda {__version__} ({sys.platform})\n{traceback.format_exc()}\n")
        return path
    except Exception:  # noqa: BLE001
        return None

def main(argv=None):
    args = parse_args(argv)
    if args.self_test:
        return self_test(args.self_test, SELF_TEST_PORT)
    os.environ["PORT"] = str(args.port)  # server.py içe aktarılırken okunur

    import webview  # pywebview

    import server

    try:
        httpd = server.make_server(args.port)
    except OSError:
        webview.create_window(APP_NAME, html=port_in_use_html(args.port), width=520, height=260)
        webview.start()
        return 1

    threading.Thread(target=httpd.serve_forever, name="kumanda-http", daemon=True).start()
    if sys.stdout:  # pencereli pakette stdout yok
        server.print_banner(qr=False)

    window = webview.create_window(
        APP_NAME,
        f"http://127.0.0.1:{args.port}/desktop.html",
        width=WINDOW_SIZE[0], height=WINDOW_SIZE[1],
        # Sabit boyutlu pencere: yeniden boyutlandırma ve tam ekran yok.
        resizable=False,
        fullscreen=False,
        background_color="#0B1220",
        text_select=True,
    )
    window.events.shown += lambda: lock_window(window)
    # private_mode=False: dil seçimi (localStorage) yeniden açılışta korunsun
    webview.start(private_mode=False, storage_path=os.path.join(server.DATA_DIR, "webview"), debug=args.debug)

    # Pencere kapandı: sunucuyu durdur ve çık
    httpd.shutdown()
    httpd.server_close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        write_crash_log()
        raise
