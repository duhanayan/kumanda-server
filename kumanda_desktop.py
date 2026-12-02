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

def main(argv=None):
    args = parse_args(argv)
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
    sys.exit(main())
