"""Bilgisayarın boşta kalınca uykuya geçmesini maç sürecinde engeller.

Oyuncu şampiyonunu telefondan seçerken bilgisayara dokunmaz; bilgisayar hareketsizlikten uykuya geçerse istemci
kopar. İstemci sırada, maç kabulde, şampiyon seçiminde ya da oyundayken sistem uykusu engellenir, sonra bırakılır.
Ekranın kapanmasına dokunulmaz (yalnız sistem uykusu).

- macOS: `caffeinate -i -w <kumanda pid>` (Kumanda kapanırsa kendiliğinden biter).
- Windows: `SetThreadExecutionState(ES_SYSTEM_REQUIRED)` her denetimde boşta kalma sayacını sıfırlar.
"""

import os
import subprocess
import sys
import threading

# Uykunun engellendiği istemci aşamaları (`/lol-gameflow/v1/gameflow-phase`).
AWAKE_PHASES = frozenset({"Matchmaking", "ReadyCheck", "ChampSelect", "GameStart", "InProgress", "Reconnect"})
CHECK_EVERY = 20  # sn; Windows'ta boşta kalma süresi en az 1 dk olduğundan yeter

ES_SYSTEM_REQUIRED = 0x00000001


def should_stay_awake(phase):
    return phase in AWAKE_PHASES


class _MacBackend:
    def __init__(self, popen=subprocess.Popen, pid=None):
        self.popen = popen
        self.pid = pid or os.getpid()
        self.proc = None

    def hold(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = self.popen(["/usr/bin/caffeinate", "-i", "-w", str(self.pid)],  # noqa: S603 (sabit argümanlar)
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def release(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()


class _WindowsBackend:
    def __init__(self, set_state=None):
        if set_state is None:
            import ctypes  # noqa: PLC0415 (yalnız Windows)

            set_state = ctypes.windll.kernel32.SetThreadExecutionState
        self.set_state = set_state

    def hold(self):
        # ES_CONTINUOUS kullanılmaz: o bayrak çağıran iş parçacığına bağlı kalır. Her denetimde sayaç sıfırlanır.
        self.set_state(ES_SYSTEM_REQUIRED)

    def release(self):
        pass  # sayaç artık sıfırlanmaz; Windows kendi süresinde uyur


def default_backend(plat=None):
    plat = plat or sys.platform
    try:
        if plat == "darwin":
            return _MacBackend()
        if plat.startswith("win"):
            return _WindowsBackend()
    except (OSError, AttributeError):
        return None
    return None


class KeepAwake:
    """`phase()` istemcinin aşamasını verir (istemci kapalıysa None ya da istisna). `tick()` her denetimde çağrılır."""

    def __init__(self, phase, backend=None, log=print):
        self.phase = phase
        self.backend = backend
        self.log = log
        self.holding = False

    def tick(self):
        try:
            phase = self.phase()
        except Exception:  # noqa: BLE001 - istemci kapalı/ulaşılamıyor: uyku engellenmez
            phase = None
        if self.backend is None:
            return False
        if should_stay_awake(phase):
            self.backend.hold()
            if not self.holding:
                self.holding = True
                self.log(f"  uyku engelleniyor ({phase})")
        elif self.holding:
            self.backend.release()
            self.holding = False
            self.log("  uyku engeli kalktı")
        return self.holding

    def run(self, sleep, stop=None):
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - arka plan iş parçacığı sunucuyu düşürmesin
                self.log(f"uyku engeli: {e}")
            sleep(CHECK_EVERY)
        if self.holding and self.backend is not None:
            self.backend.release()


# --- macOS App Nap ---------------------------------------------------------------------------------------------
# Kumanda çoğunlukla menü çubuğunda, penceresi gizli çalışır. macOS böyle bir uygulamayı bir süre sonra App Nap'e
# alır: zamanlayıcılar ertelenir, ağ dinleyen iş parçacığı uyandırılmaz. Sonuç: telefonun istekleri kuyrukta
# bekler, bilgisayar ağda "yok" görünür, menü çubuğundan açılan pencere (127.0.0.1'den yüklenir) boş kalır.
# Bir "etkinlik" bildirmek bunu önler. Sistem uykusuna izin verilir (onu maç sürecinde caffeinate yönetir).

# NSActivityUserInitiated (0x00FFFFFF) eksi NSActivityIdleSystemSleepDisabled (1 << 20)
NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP = 0x00FFFFFF & ~(1 << 20)

_app_nap_activity = None  # bırakılırsa etkinlik biter: uygulama ömrü boyunca tutulur


def prevent_app_nap(process_info=None, platform=None):
    """macOS'ta App Nap'i kapatır (bir kez). Başarılıysa True. Diğer platformlarda ya da PyObjC yoksa False."""
    global _app_nap_activity
    if (platform or sys.platform) != "darwin":
        return False
    if _app_nap_activity is not None:
        return True
    try:
        if process_info is None:
            import Foundation
            process_info = Foundation.NSProcessInfo.processInfo()
            options = Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep
        else:
            options = NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP
        _app_nap_activity = process_info.beginActivityWithOptions_reason_(
            options, "Kumanda serves the phone app on the local network")
    except Exception:  # noqa: BLE001 - App Nap kapatılamazsa uygulama yine çalışır
        return False
    return _app_nap_activity is not None

