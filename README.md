# Kumanda Server

League of Legends istemcisini telefondan yönetmek için bilgisayarda çalışan köprü sunucu.
Bilgisayardaki League istemcisinin yerel API'sine (LCU) bağlanır ve telefona sade bir
JSON API sunar. Mobil uygulama: [`kumanda-app`](https://github.com/duhanayan/kumanda-app).

```
📱 kumanda-app  ── Wi-Fi ──▶  💻 kumanda-server  ──▶  🎮 League istemcisi (LCU)
```

## İndir ve kur

1. **[Son sürümü indir](https://github.com/duhanayan/kumanda-server/releases/latest)**:
   Windows için `Kumanda-windows.zip`, Mac için `Kumanda-macos.zip`.
2. **Windows:** zip'i bir klasöre çıkar, içindeki `Kumanda.exe`'yi çalıştır.
   - "Windows bilgisayarınızı korudu" uyarısı çıkarsa: **Ek bilgi → Yine de çalıştır** (uygulama imzasız).
   - Güvenlik duvarı sorarsa **Özel ağlar** için **Erişime izin ver** (telefonun bağlanabilmesi için gerekli).
   - Pencere yerine tarayıcı açılırsa bilgisayarda Microsoft Edge WebView2 eksiktir; Kumanda yine çalışır.
     Pencereli kullanmak için [WebView2'yi kur](https://developer.microsoft.com/microsoft-edge/webview2/).
   - Kumanda açılmazsa `%APPDATA%\Kumanda\crash.log` dosyasını gönder.
   **Mac:** zip'i aç, `Kumanda.app`'i Uygulamalar'a taşı; ilk açılışta sağ tık → **Aç**.
3. League of Legends istemcisini aç ve giriş yap. Telefon ile bilgisayar **aynı Wi-Fi**'da olmalı.
4. Telefondan bağlan:
   - **Uygulama kurmadan (iPhone ve Android):** Kumanda penceresinde **Tarayıcıdan bağlan** bölümünü aç,
     QR'ı telefonun kamerasıyla okut; Kumanda tarayıcıda açılır. iPhone'da Paylaş → **Ana Ekrana Ekle** ile
     uygulama gibi kullanabilirsin.
   - **Kumanda uygulamasıyla:** uygulamada **QR kodu tara** ile penceredeki büyük QR'ı okut.

## Masaüstü uygulaması

**Kumanda.app** (macOS) / **Kumanda.exe** (Windows) açılınca bir pencerede eşleştirme
QR kodunu, bilgisayarın adını, League istemcisinin ve bağlı telefonların durumunu gösterir.
Hazır derlemeler: GitHub Releases (sürüm etiketlerinde
[`desktop.yml`](.github/workflows/desktop.yml) üretir).

### Tepsi ve açılışta başlatma

- Pencereyi kapatmak (Windows'ta küçültmek de) Kumanda'yı kapatmaz: sunucu çalışmaya devam eder,
  simgesi Windows'ta tepside, macOS'te menü çubuğunda durur (ilk seferinde bir bildirim bunu söyler).
  Simgeye tıklamak pencereyi geri getirir; macOS'te Dock simgesine tıklamak da.
- Simgenin menüsü (Windows'ta sağ tık, macOS'te sağ / ⌃ tık): **Kumanda'yı aç**,
  **Bilgisayar açılınca başlat**, **Çıkış**. Tamamen kapatmak için **Çıkış** (macOS'te ⌘Q da olur).
- Kumanda ikinci kez açılmaz; açmaya çalışınca çalışan pencere öne gelir.
- **Bilgisayar açılınca başlat** ilk açılıştan itibaren açıktır; Kumanda oturum açılınca penceresiz
  (`--background`) başlar. Windows'ta `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` altında
  "Kumanda" değeri, macOS'te `~/Library/LaunchAgents/com.kumanda.server.plist` kullanılır. Seçim veri
  klasöründe `desktop.json`'da saklanır. Kaynaktan çalışırken bu seçenek devre dışıdır.

### Telefonla eşleştirme

1. Bilgisayarda Kumanda'yı açın (telefon ve bilgisayar aynı Wi-Fi'da olmalı).
2. Telefondaki Kumanda uygulamasında QR kodu tarayın (veya telefonun kamerasıyla:
   `kumanda://pair?...` bağlantısı uygulamayı açar).
3. Bitti. Adres değişirse (Wi-Fi ↔ kablo) uygulama QR'daki diğer adresleri kendisi dener.

**Yeni kod oluştur** eski kodu hemen geçersiz kılar; telefonların QR'ı yeniden taraması gerekir.
QR okunamıyorsa pencerenin altındaki "Elle bağlanma"da adres ve kod yazar.
Sözleşme: [`docs/API.md` → QR ile eşleştirme](docs/API.md#qr-ile-eşleştirme).

### iPhone bildirimleri

Maç bulununca, yasaklama ve seçim sırası gelince telefon kilitliyken de bildirim için sunucu Apple Push
(APNs) kullanır; ücretli Apple Developer hesabında bir **APNs anahtarı** gerekir (App Store Connect →
Users and Access → Integrations → Keys → "+" → Apple Push Notifications service; `AuthKey_<KEYID>.p8`
dosyası bir kez indirilebilir). Bu bölüm geliştiriciler içindir ve pencerede varsayılan olarak gizlidir:
uygulamayı `KUMANDA_DEV=1` ortam değişkeniyle açın (anahtar kaydedildikten sonra kendiliğinden görünür).
Pencerede **Bildirimler** bölümünü açıp .p8 dosyasını seçin, Key ID ve
Team ID'yi yazıp **Kaydet**'e basın; iPhone'da uygulama bildirim izni alınca kendini kaydeder, sonra
**Test bildirimi gönder** ile deneyin. Penceresiz sunucuda:

```bash
python3 server.py --apns-key ~/Downloads/AuthKey_ABC123DEFG.p8 --apns-key-id ABC123DEFG --apns-team-id DEF123GHIJ
```

Anahtar veri klasörüne (0600) kopyalanır; içeriği loglanmaz, pencerede gösterilmez. Android'de anahtar
gerekmez (uygulama kendisi izler). Ayrıntılar: [`docs/API.md` → Bildirimler](docs/API.md#bildirimler-iphone-apns).

## Kaynaktan çalıştırma

Penceresiz sunucu için gereken tek şey Python 3.10+:

```bash
python3 server.py            # veya: python3 server.py --port 8799
```

Açılışta terminalde telefondan açılacak adres, **erişim kodu**
(`http://<bilgisayar-ip>:8765/?k=<kod>`) ve `requirements.txt` kuruluysa eşleştirme QR'ı yazar.
Port `--port` veya `PORT` ortam değişkeniyle değişir.

Masaüstü penceresi ve iPhone bildirimleri için bağımlılıklar (`pywebview`, `segno`, `httpx[http2]`,
`cryptography`; bunlar olmadan penceresiz sunucu yine açılır, bildirimler kapalı kalır):

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python kumanda_desktop.py    # veya: python kumanda_desktop.py --port 8799
```

### Veriler nerede?

`.kumanda_key` (erişim kodu), `autopilot.json`, bildirim dosyaları (`apns.json`, `apns_key.p8`,
`push_devices.json`) ve `debug/`:

- Kaynaktan çalışırken eskisi gibi depo klasöründe. Depoda kod varsa kullanıcı klasörüne de
  (yoksa) kopyalanır; böylece sonradan kurulan uygulama aynı kodla açılır, telefon eşli kalır.
- Paketlenmiş uygulamada kullanıcı klasöründe: macOS `~/Library/Application Support/Kumanda`,
  Windows `%APPDATA%\Kumanda`, Linux `~/.local/share/kumanda`.
- `KUMANDA_DATA_DIR` ortam değişkeni ikisini de geçersiz kılar (testler için).

## Derleme (PyInstaller)

```bash
pip install -r requirements-dev.txt
pyinstaller --noconfirm kumanda.spec
```

- macOS → `dist/Kumanda.app` (pencereli, simgeli, `com.duhanayan.kumanda.desktop`, macOS 11+).
  İmzasız olduğu için ilk açılışta Finder'da sağ tık → **Aç** gerekir.
- Windows → `dist/Kumanda/Kumanda.exe` (tek klasör; klasörü olduğu gibi dağıtın). Pencere
  WebView2 kullanır (Windows 10/11'de hazır gelir).

Simgeler `assets/icon/` altında hazır; mobil uygulamanın simgesi değişirse
`python scripts/make_icons.py <1024px.png>` ile yeniden üretin (macOS'te `.icns` de üretilir).

Testler: `python3 -m unittest discover -s tests`.

## Özellikler

- Lobi kurma, mod değiştirme, rol seçimi, sıraya girme, maçı kabul etme
- Şampiyon seçimi: gösterme, yasaklama, kilitleme, rol/sıra/şampiyon değişimi
- Sihirdar büyüleri, rün sayfaları, önerilen rünler, rün düzenleyici, kostümler
- Maç öncesi analiz (lig, form, şampiyon performansı, ustalık)
- Arkadaşlar, sohbet, lobi sohbeti, davetler
- Özel oyun botları
- **Otomatik mod**: kabul / yasakla / seç / rün-büyü uygula (sunucuda çalışır,
  telefon kilitliyken de)
- `web/` altında tarayıcıdan açılan yedek arayüz

API ayrıntıları: [`docs/API.md`](docs/API.md). Katkı ve dal yapısı:
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## Notlar

- LCU, Riot'un resmi olarak desteklemediği bir yerel API'dir; istemci güncellemeleri
  bazı uçları bozabilir.
- Oyuncunun normalde göremeyeceği bilgiyi veren özellikler (ör. rakip bekleme süresi
  takibi) Riot kurallarına aykırıdır ve eklenmez.
- `debug/champselect.jsonl` şampiyon seçimi ham verisini yerel olarak kaydeder
  (oyuncu adları içerir, paylaşmayın; depoya girmez).

## Kumanda ne yapar, ne yapmaz

**Yapar:** kendi bilgisayarındaki League istemcisini telefondan yönetir — lobi ve sıra, maç kabul/ret,
şampiyon seçimi (seçim, yasak, rün, büyü, ARAM bankı), arkadaşlar ve sohbet, davetler; maç öncesi
analizde yalnız kendi maçındaki oyuncuların istemcinin zaten gösterdiği verilerini (lig, son maçlar,
ustalık) gösterir; oyun durumunu Riot'un resmi Live Client Data API'sinden yalnız kendi takımının
gördüğü kadarıyla alır. İsteğe bağlı otomatik mod yalnız **istemci menülerinde** (kabul, hazır
seçim/yasak/rün) çalışır.

**Yapmaz:** gizli bilgi göstermez (gizli adlar gizli kalır), dodge yapmaz, oyunun içinde hiçbir şeyi
otomatikleştirmez, rakip büyü/orman zamanlayıcısı sunmaz. Hiçbir veriyi toplamaz veya ağın dışına
göndermez: hesap, analiz, reklam, bulut yok; her şey telefonla bilgisayar arasında yerel ağda kalır
(iPhone bildirimleri yalnız kendi APNs anahtarınla Apple üzerinden gider). Ücretsizdir, reklamsızdır.

Gizlilik politikası: [`docs/PRIVACY.md`](docs/PRIVACY.md).

## Yasal

Kumanda isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone
officially involved in producing or managing Riot Games properties. Riot Games, and all associated
properties are trademarks or registered trademarks of Riot Games, Inc.

Kumanda, Riot Games tarafından onaylanmamıştır ve Riot Games'in ya da Riot Games mülklerinin üretimi
veya yönetiminde resmî olarak yer alan herhangi birinin görüşlerini yansıtmaz. Riot Games ve ilişkili
tüm mülkler, Riot Games, Inc.'in ticari markaları veya tescilli ticari markalarıdır.
