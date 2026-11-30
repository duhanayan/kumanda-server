"""Kumanda — dosya yolları ve erişim kodu.

Yazılabilir veriler (.kumanda_key, autopilot.json, debug/):
  - Kaynaktan çalışırken (python3 server.py) eskisi gibi depo klasöründe durur.
  - Paketlenmiş uygulamada (PyInstaller) kullanıcıya özel veri klasöründe durur:
      macOS   ~/Library/Application Support/Kumanda
      Windows %APPDATA%\\Kumanda
      Linux   ~/.local/share/kumanda  ($XDG_DATA_HOME varsa onun altında)
  - KUMANDA_DATA_DIR ortam değişkeni ikisini de geçersiz kılar.

Telefonun eşleşmesi bozulmasın diye kod, iki klasör arasında (yoksa) kopyalanır.
Sadece Python'un yerleşik kütüphanelerini kullanır.
"""

import ntpath
import os
import posixpath
import secrets
import shutil
import sys

KEY_NAME = ".kumanda_key"
AUTO_NAME = "autopilot.json"
# Eşleşmeyi/ayarları korumak için taşınan dosyalar
MIGRATED = (KEY_NAME, AUTO_NAME)


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def resource_dir(here):
    """Salt okunur dosyaların (web/) kökü: paketlenmişse PyInstaller'ın açtığı klasör."""
    return getattr(sys, "_MEIPASS", None) or here


def user_data_dir(platform=None, env=None, home=None):
    """İşletim sistemine göre kullanıcıya özel veri klasörü (oluşturmaz).

    Yol, hedef platformun kurallarıyla birleştirilir (testlerde başka platform sorulabilir).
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
    """src'de olup dst'de olmayan dosyaları kopyalar (üzerine yazmaz). Kopyalananları döndürür."""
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
    """Yazılabilir veri klasörünü seçer, gerekirse oluşturur ve eski kodu taşır.

    - Kaynaktan: depo klasörü (geriye uyumlu). Depoda kod olup kullanıcı klasöründe
      yoksa oraya da kopyalanır; böylece sonradan kurulan uygulama aynı kodla açılır.
    - Paketlenmiş: kullanıcı klasörü. Orada kod yoksa KUMANDA_LEGACY_DIR'den
      (verilmişse) kopyalanır.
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
# Erişim kodu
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
    """Yeni kod üretip yazar; eskisiyle aynı çıkmasını engeller."""
    key = new_key()
    while key == old:
        key = new_key()
    return write_key(path, key)
