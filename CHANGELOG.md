# Değişiklik günlüğü

## Yayınlanmamış

- Web arayüzü: ayrı "Sırada" ekranı kaldırıldı; lobide "Sıraya gir" düğmesi arama durumuna dönüşüyor (geçen süre, tahmini süre, dokununca iptal)
- Yükleme ekranı artık "oyun başladı" sayılmıyor: oyunun başladığı, oyun içi `GameStart` olayıyla anlaşılıyor; yükleme ekranında geçen süre (`loadingSeconds`) gönderiliyor
- Masaüstü penceresi sabit boyutlu; yeniden boyutlandırma ve tam ekran kapalı (macOS'ta yeşil düğme pasif, Görünüm > Tam Ekran kaldırıldı)

## 1.1.1 — 2026-11-30

- Windows'ta kullanıcı veri klasörü yolu platformun kurallarıyla oluşturuluyor (Windows derlemesi testte düşüyordu)

## 1.1.0 — 2026-11-30

- Masaüstü uygulaması (`kumanda_desktop.py`, PyInstaller ile Kumanda.app / Kumanda.exe): eşleştirme QR'ı,
  bilgisayar adı, istemci / bağlı telefon / oyun durumu, "Yeni kod oluştur", "Web arayüzünü aç", 22 dil
- QR ile eşleştirme sözleşmesi v1 (`kumanda://pair?...`), `GET /api/pair-info`, `/api/state` → `serverName`
- Yerel ağ adresi seçimi: varsayılan rota önce, sanal bağdaştırıcılar atlanır
- `python3 server.py` terminale eşleştirme adresini ve QR'ı da yazar; `--port` seçeneği
- Paketlenmiş uygulamada veriler kullanıcı klasöründe; kaynaktan çalışırken depo klasöründe kalır, kod taşınır
- GitHub Actions: sürüm etiketlerinde macOS ve Windows derlemesi

## 1.0.0 — 2026-11-30

İlk sürüm.

- League istemcisinin yerel API'sine (LCU) köprü olan HTTP sunucusu; erişim kodu ile korunur
- Lobi, sıra, maç kabulü, şampiyon seçimi (göster/kilitle/yasakla, değişimler, büyüler, rünler, kostümler),
  sohbet ve davetler, özel oyun botları, maç öncesi analiz, sunucu tarafında çalışan otomatik mod
- Dil bağımsız kodlar (hatalar, modlar, etiketler, bildirimler, otomatik mod kayıtları) ve istemci dili
- Tarayıcıdan açılan yedek web arayüzü: 22 dil (Arapça sağdan sola), tek değişim düğmesi, sade önerilen rün kartları
