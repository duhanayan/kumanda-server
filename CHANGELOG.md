# Değişiklik günlüğü

## Yayınlanmamış

- Masaüstü: "Kumanda bağlı" satırında "Bağlantıyı kes" düğmesi. Bağlantısı kesilen telefon kendiliğinden geri bağlanamaz (`409 PHONE_KICKED`); telefonda "Bilgisayardan izin iste" ile yeniden bağlanır (`POST /api/desktop/phone-disconnect`)
- Başka telefon bağlıyken "Bilgisayardan izin iste": bilgisayarda onay penceresi çıkar ("şu an bağlı olan cihazın bağlantısı kesilir: …"); izin verilince eski telefon düşer, yenisi bağlanır. Eşleşmiş telefon (erişim kodunu biliyor) için kod karşılaştırması yok; hiç eşleşmemiş yeni cihazlarda 4 haneli kod sürüyor. Bilgisayarın kendi LAN adresinden açılan tarayıcı telefon sayılmıyor
- Aynı anda tek telefon: bir telefon bağlıyken başka bir telefon bağlanamaz (`409 PHONE_BUSY`, telefonda "Başka bir telefon bağlı: iPhone 11"). Bağlı telefon 10 sn istek göndermezse yer boşalır; bilgisayarda onaylanan yeni eşleşme eskisinin yerini alır. Uygulama cihaz adını `X-Kumanda-Device` başlığıyla gönderir, tarayıcıda ad User-Agent'tan tahmin edilir
- Masaüstü penceresi: "League istemcisine bağlı: Fosforlu Kilot #EUW" (oturumdaki oyuncu), bağlı telefon sayısı yerine "Kumanda bağlı: iPhone 11". "Oyun durumu" satırı ve "Elle bağlanma" bölümü kaldırıldı. Dil seçicide "Otomatik (sistem dili)" yerine sistem dilinin adı yazıyor: "Otomatik (Türkçe)", "Automatic (English)"…
- **Düzeltme:** Türkçe Windows'ta Kumanda açılırken "Kumanda başlatılamadı" diye çöküyordu (konsol cp1254 kodlamasında açılış bilgisi yazılamıyordu, `UnicodeEncodeError`). Çıktı her durumda UTF-8'e çevriliyor; açılış bilgisi yazılamasa bile uygulama açılıyor
- Masaüstü penceresi yüksekliğini içeriğe göre ayarlıyor: boşluk ya da kesik kalmıyor, "Tarayıcıdan bağlan" / "Elle bağlanma" açılınca büyüyor, kapanınca küçülüyor (ekrana sığmazsa sayfa kayar)
- Masaüstü penceresindeki "Bildirimler" (APNs anahtarı) bölümü normal kullanıcıdan gizlendi: yalnız anahtar zaten kuruluysa ya da `KUMANDA_DEV=1` ile açılınca görünür (`/api/desktop/info` → `pushUi`)
- Sıra cezaları: sıra yasağı (dodge/leaver; kalan süre, kimin cezası), düşük öncelikli sıra (arama başlamadan bekleme), dereceli kısıtlaması (önce oynanacak normal oyun sayısı), bilgisayarda onay bekleyen ceza uyarısı ve hesap askıya alma, ana sayfada ve lobide bakır renkli bir uyarıda gösterilir; sıra yasağı sürerken "Sıraya gir" kapalı. Sunucu `penalty` alanını gönderir (yalnız ceza varken). Uyarılar telefondan onaylanmaz. Web: `?demo=penalty`
- Yerel ağda kendiliğinden bulunma: sunucu kendini Bonjour ile (`_kumanda._tcp`) duyurur, telefon uygulaması bilgisayarı QR okutmadan bulur. Bağlanmak isteyen telefonun adı ve 4 haneli kod bilgisayar penceresinde çıkar; "İzin ver" denmeden erişim kodu verilmez (`/api/hello`, `/api/pair-request`, `/api/desktop/pair-decide`). Yeni bağımlılık: `zeroconf`. Eşleşmeden önce telefonda bilgisayarın yanında istemcide oturum açmış oyuncunun adı ve profil simgesi görünür (`/api/hello` → `summoner`, `/api/hello/icon`)
- Riot yasal notu (README, web arayüzünde Profil → altta, 22 dil), `docs/PRIVACY.md` gizlilik politikası (İngilizce + Türkçe) ve Riot Developer Portal başvuru metinleri (`docs/RIOT_APPLICATION.md`); README'ye "Kumanda ne yapar, ne yapmaz" bölümü
- Masaüstü: pencere kapatılınca (Windows'ta küçültülünce de) Kumanda kapanmıyor, tepside (macOS'te menü çubuğunda) çalışmaya devam ediyor; oturumdaki ilk gizlemede bunu söyleyen bir bildirim çıkıyor. Simgeye tıklamak pencereyi geri getirir; menüde "Kumanda'yı aç", "Bilgisayar açılınca başlat" ve "Çıkış" var (macOS'te ⌘Q da tamamen kapatır, Dock simgesine tıklamak pencereyi açar)
- Masaüstü: Kumanda bilgisayar açılınca arka planda (penceresiz) başlıyor; ilk açılışta açık, menüden kapatılabilir ve seçim saklanır. Windows'ta `HKCU\…\Run`, macOS'te `~/Library/LaunchAgents/com.kumanda.server.plist`; yalnız paketlenmiş uygulamada. Yeni `--background` bayrağı
- Masaüstü: Kumanda ikinci kez açılamıyor; açılmaya çalışılınca çalışan pencere öne geliyor ("Kumanda zaten çalışıyor olabilir" penceresi yerine)

## 1.3.0 — 2026-12-05

- **Düzeltme:** maç sonrası lobiye henüz dönmemiş bir arkadaş varken "Sıraya gir" etkin görünüyor, basınca INVALID_PLAYER hatası veriyordu. Sunucu bu oyuncuları `PlayersNotReady` kısıtlaması olarak bildiriyor: düğme kapanır, bekleyen oyuncu kırmızı işaretlenir, altta "Bazı oyuncular henüz lobiye dönmedi." yazar
- **Düzeltme:** telefonda okunan sohbetler istemcide okunmamış kalıyordu (rozet kaybolmuyordu). Sohbet açılınca istemcide kısa süre etkin yapılıp okundu işaretleniyor; PC'de açık bir sohbet varsa ona geri dönülüyor
- Maç öncesi analiz: istemci bazen bir oyuncuyu takım listesinden atlıyordu (analizde 5'e 4); eksik oyuncu şampiyon seçimleri listesinden tamamlanıyor, takımı oyun içi veriden (yoksa eksik kalan takımdan) bulunuyor
- Maç öncesi analiz hızlandı: takım arkadaşları şampiyon seçimi sırasında önceden çekiliyor; oyun başlar başlamaz analiz telefonu beklemeden başlıyor; oyuncu verisi 10 dk hatırlanıyor (kendin ve premade arkadaşın anında gelir); istek zaman aşımı 25 sn'den 8 sn'ye indi, zaman aşımına uğrayan oyuncular herkes bittikten sonra bir kez daha deneniyor; biten oyuncular hemen gösteriliyor (bekleyenler `pending: true`). Arka plan analizi yalnız Kumanda son 15 dk içinde kullanıldıysa veya bildirim açıksa çalışır
- Şampiyon seçimi: başlığın alt çizgisi kalan süreyle ortaya doğru kısalır (yasak sırasında kırmızı). Sunucu aşamanın toplam süresini `timeTotal` olarak gönderiyor; eski sunucularda uygulama toplamı süre sıçramalarından tahmin ediyor
- ARAM şampiyon seçimi: üstte "Kullanılabilir şampiyonlar" şeridi (bank; öncelikli olanlar vurgulu, boş yuvalar 10'a kadar kesikli). Şampiyonu kilitledikten sonra banktaki bir şampiyona dokununca takas edilir. Sunucu `bench` alanını ve `bench_swap` komutunu (`POST /lol-champ-select/v1/session/bench/swap/{id}`) ekledi; bankta olmayan şampiyon için `BENCH_CHAMPION_UNAVAILABLE`
- Yeni ARAM: seçim başında sunulan 2–3 şampiyon, şampiyon ızgarası yerine büyük kartlar olarak gösterilir; karta dokunmak seçer (istemcideki gibi). Sunucu `subset` (`GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list`) ve `rerollsRemaining` alanlarını, `reroll` komutunu (`POST /lol-champ-select/v1/session/my-selection/reroll`) ekledi; hak yoksa `REROLL_NOT_ALLOWED`
- Web arayüzü: `?demo=aram` önizlemesi
- Şampiyon seçimi: rakip satırlarında ad satırı — istemci gösteriyorsa gerçek ad (gizli adlar gizli kalır), botlarda "Bot", diğerlerinde sırasıyla "Rakip 1", "Rakip 2"…; takım arkadaşı botlar "Bot" olarak görünür. Sunucu `theirTeam`'e `name`/`bot`, `myTeam`'e `bot` ekliyor
- Şampiyon seçimi: başlıkta duruma göre aşama ("Yasaklama aşaması", "Seçim aşaması", "Yasaklama/Seçim sırası sende"); sunucu `currentActionType` gönderiyor
- Şampiyon seçimi: yasak sırası sende iken vurgular altından kırmızıya döner (başlık çizgisi, süre, seçili şampiyon, "Yasakla" düğmesi)
- Özel oyunlarda şampiyon seçiminden "Çık" (onaylı; herkes lobiye döner): `canQuit` ve `quit_champselect` komutu, izin yoksa `QUIT_NOT_ALLOWED`
- **Düzeltme:** özel oyunda bot eklemek `BAD_JSON_FORMAT` veriyordu: istemci boş rolü kabul etmiyor. Rol seçilmemişse takımdaki ilk boş rol veriliyor
- Şampiyon seçimi: `hasBans`, `hasRunes`, `hasSpells` — yasak olmayan modlarda (kör seçim, ARAM, özel oyun) yasak satırı, rün/büyü olmayan modlarda (Arena, Swarm) rün düğmesi ve büyü kutuları gösterilmez
- **Düzeltme:** dereceli şampiyon seçiminde adı açık takım arkadaşlarının (`nameVisibilityType: UNHIDDEN`) adları görünmüyordu; artık görünüyor. Riot'un gizlediği adlar (`HIDDEN`) gösterilmez
- Web arayüzü uygulamayla aynı görünüm ve davranışa getirildi (eşlik raporu): sekmeler yalnız geçiş yapar, panellerde "Kapat" yok, açık sohbet korunur; istek sürerken düğmeler kilitli; davetler ve otomatik mod şeridi yalnız mod seçimi ve lobide; Otomatik'te 3 yuvalı seçim/yasak listesi ve rün seçimi paneli; Profil'de Bağlantı, Ayarlar (dil) ve Uygulama (sürüm, lisanslar) bölümleri; şampiyon seçiminde takım arkadaşlarının büyüleri, rol simgeleri, yeni değişim menüsü; yükleme/hata durumları ve "Tekrar dene"; metinlerde "Mac" yerine "bilgisayar" (22 dil)
- `/api/state` sunucu sürümünü (`serverVersion`) da gönderiyor
- Düzeltme: Arapça dil dosyası sözdizimi hatası yüzünden yüklenemiyordu

- Web arayüzü: kostüm listesinin altındaki "Sahip olmadığın X kostüm gizlendi" notu kaldırıldı
- Web arayüzü: yasaklanan şampiyonlar listede kalır ama kırmızı çizgi ve yasak işaretiyle gösterilir, seçilemez

## 1.2.3 — 2026-12-02

- Masaüstü: pencere açılamazsa (ör. Windows'ta WebView2 / .NET eksik) uygulama çökmüyor; sunucu çalışmaya devam ediyor ve ekran varsayılan tarayıcıda açılıyor. Kapatmak için ileti kutusunu kapatmak yeterli
- Masaüstü: beklenmeyen çökmede anlaşılır bir ileti gösteriliyor ve hata veri klasörüne `crash.log` olarak yazılıyor
- CI: paketlenmiş uygulama `--self-test` ile gerçekten çalıştırılıyor (Windows ve macOS); denetim geçmezse sürüm yayınlanmaz

## 1.2.2 — 2026-12-02

- **Düzeltme (1.2.0'da bozulmuştu):** sunucu League istemcisi yerine Riot Client'a bağlanıyordu; istemciye giden her istek `404 Invalid URI format` alıyordu (özel oyun kurma dahil) ve masaüstü penceresi oyun durumunu hep "Ana menü" gösteriyordu. Artık yalnızca `LeagueClientUx` süreci kullanılıyor
- Masaüstü penceresinden "Web arayüzünü aç" düğmesi kaldırıldı ("Tarayıcıdan bağlan" bölümü yerini aldı)

## 1.2.1 — 2026-12-02

- Windows: sunucu terminalden çalıştırılınca Türkçe karakterli çıktıda çöküyordu (konsol kodlaması); çıktı artık UTF-8

## 1.2.0 — 2026-12-02

- Profil simgeleri: `/api/state` `summoner.icon`, davetlerde `fromIcon`, sohbetlerde/mesajlarda/son oynananlarda/analizde `icon`; web arayüzünde her yerde profil resmi
- Masaüstü penceresi: "Tarayıcıdan bağlan" bölümü — web arayüzünün QR'ı; telefon kamerasıyla okutulunca Kumanda uygulama kurmadan tarayıcıda açılır, bağlantı kopyalanabilir (22 dil)
- Windows: League istemcisi PowerShell ile bulunuyor (`ps` yoktu; oyun varsayılan klasör dışında kuruluysa istemci hiç bulunamıyordu), lockfile istemcinin kendi klasöründen okunuyor; arama sırasında konsol penceresi açılmıyor; istemci kapalıyken arama 3 sn'de bir yapılıyor
- Web arayüzü: şampiyon seçiminde büyü ve rün satırı yalnızca şampiyon kilitlendikten sonra görünür
- Web arayüzü: ayrı "Sırada" ekranı kaldırıldı; lobide "Sıraya gir" düğmesi arama durumuna dönüşüyor (geçen süre, tahmini süre, dokununca iptal)
- Yükleme ekranı artık "oyun başladı" sayılmıyor: oyunun başladığı, oyun içi `GameStart` olayıyla anlaşılıyor; yükleme ekranında geçen süre (`loadingSeconds`) gönderiliyor
- Masaüstü penceresi sabit boyutlu; yeniden boyutlandırma ve tam ekran kapalı (macOS'ta yeşil düğme pasif, Görünüm > Tam Ekran kaldırıldı)
- iPhone bildirimleri (APNs, sözleşme v1): maç bulundu, yasaklama sırası, seçim sırası; otomatik mod halledecekse
  `*_AUTO` gövdesi. Olaylar otomatik mod döngüsünde tespit edilir (ikinci LCU sorgusu yok), aynı olay iki kez gitmez
- `POST /api/push/register`, `POST /api/push/unregister`, `GET /api/push/status`; kayıtlar `push_devices.json`'da,
  APNs `410` / `BadDeviceToken` dönen cihaz silinir
- Masaüstü penceresinde "Bildirimler" bölümü: .p8 anahtarı, Key ID, Team ID, kayıtlı cihazlar, test bildirimi, hata durumu (22 dil)
- Penceresiz sunucu: `--apns-key`, `--apns-key-id`, `--apns-team-id`
- Yeni bağımlılıklar: `httpx[http2]`, `cryptography` (yoksa sunucu yine açılır, bildirimler kapalı)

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
