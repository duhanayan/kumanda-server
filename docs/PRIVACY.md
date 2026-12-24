# Privacy Policy

**League Remote**: League of Legends phone remote (desktop app and iOS/Android app)

Effective date: **2026-12-24**

A Turkish translation is provided at the end: [Turkish translation (Türkçe)](#turkish-translation-türkçe).

## Summary

League Remote does not sell or share personal data. There are no accounts and no advertising. Your
game data stays between your phone and your own computer on your local network. Optional notifications pass through a small relay that stores nothing (see "Push notifications" below), and
the apps send diagnostic reports, and the phone app sends anonymous usage statistics through Google
Analytics for Firebase. Neither contains a Riot ID, chat, friends or other personal details, and both
can be turned off at any time (see "Diagnostic reports" and "Usage statistics" below).

## How League Remote works

- The **desktop app** runs on your own computer. It talks to the League of Legends client that is
  running on the same computer (via the client's local API on `127.0.0.1`) and serves the League Remote
  interface on your local network.
- The **phone app** connects directly to that desktop app over your local
  network (Wi-Fi). Nothing is routed through servers operated by the developer, except optional
  notifications (see "Push notifications" below).

## Data we collect

**Only diagnostic reports and anonymous usage statistics.** The developer does not collect names,
Riot IDs, match history, friends or chat. Both are described under "Diagnostic reports" and "Usage
statistics" below. The notification relay described below only passes messages on to Apple or Google and keeps nothing.

## Data processed on your own devices

To work, League Remote handles some data locally. This data never leaves your devices or network,
except as described under "Push notifications" below:

- **League client data** (lobby, champion select, friends, chat, match information) is read from the
  League client on your computer and shown on your phone. It is not stored by the phone app beyond
  what is needed to display it.
- **Access key:** pairing creates a random access key that is stored on your computer (`.kumanda_key`)
  and on your phone, so only your paired devices can control the desktop app.
- **Settings** such as language, the computer's address and autopilot presets are stored locally
  on your phone or computer.
- **Optional debug logs** (if present) are written only to your computer's League Remote data folder and
  are never uploaded.

## Internet connections made by the desktop app

The desktop app makes a few requests to public servers. None of them contains your Riot ID, game
data, access key or any other personal data; like any web request, they reveal your IP address to
the server you connect to:

- **Updates:** the packaged app checks GitHub (`api.github.com`) for a newer League Remote release at start
  and every 2 hours, and downloads it from GitHub. Running from source or setting
  `KUMANDA_NO_UPDATE=1` turns this off.
- **Game mode names:** official translations of game mode names are downloaded from CommunityDragon
  (`raw.communitydragon.org`), a public mirror of League of Legends game data, for your phone's
  language.

The phone app connects only to your own computer; fonts are bundled and game
images come from your computer. The only exception is the phone app's demo mode, which loads
champion and icon images from CommunityDragon.

## Diagnostic reports

To find and fix errors and slow spots, the phone app and the desktop app send diagnostic reports to
the developer's report server (`reports.leagueremote.com`). Cloudflare hosts it as a service provider
and may process the data outside your country.

- **What is sent:** error reports (the kind of error, where in the app's code it happened, the screen
  you were on and the app's recent log lines) and performance summaries (how smoothly screens run,
  battery and heat, speed, memory use), together with the app version, operating system, device model
  and a random installation ID that is not linked to you or your Riot account.
- **What is never sent:** Riot IDs, player names, friends, chat, match details, your access key,
  passwords or e-mail addresses. Your IP address is not stored.
- **Purpose and legal basis:** keeping the apps working and fast, which is the developer's legitimate
  interest (EU GDPR, Turkish KVKK). Reports are not used for advertising or profiling and are not
  sold or shared.
- **How long:** reports are deleted automatically after at most 180 days.
- **Turning them off:** there is one switch for error reports and one for performance statistics, in
  the phone app under **Profile → Diagnostics** and in the desktop app's window under
  **Diagnostics**. Turning a switch off stops sending at once.

## Usage statistics (phone app)

To see which features are used and where the app is hard to use, the phone app sends anonymous usage
statistics to Google Analytics for Firebase (Google acts as a service provider and may process the
data outside your country).

- **What is sent:** which screens and tabs you open and for how long, which buttons and commands you
  use (for example "find match", "lock in", "pair"), the game mode and champion ids involved, error
  codes, counts and durations, together with the app version, operating system, device model,
  language, approximate country (derived by Google from the IP address, which Google does not store)
  and a random app instance ID that is not linked to you or your Riot account.
- **What is never sent:** Riot IDs, player or friend names, chat text, account ids, the computer's
  name or address, your access key, passwords or e-mail addresses. The advertising ID is not
  collected, and the data is not used for advertising, tracking across apps or profiling.
- **Purpose and legal basis:** improving the app, which is the developer's legitimate interest (EU
  GDPR, Turkish KVKK).
- **How long:** Google keeps the event data for 2 months.
- **Turning it off:** in the phone app under **Profile → Diagnostics → Share usage statistics**.
  Turning it off stops sending at once. Demo mode only records that it was started and ended.

## Permissions

- **Camera:** used only to scan the pairing QR code shown by the desktop app. No photos or videos are
  taken, stored or sent.
- **Local network:** used to find and connect to the League Remote desktop app on your own network.
- **Notifications (optional):** used to alert you when a match is found or when it is your turn to
  pick or ban. You can deny or revoke this at any time.

## Push notifications (optional)

If you enable notifications, the app registers its push tokens (issued by Apple on iPhone and by Google's Firebase Cloud Messaging on Android) with **your own** desktop app. The tokens are stored only on your computer (in the League Remote data folder). When a match
is found, when it is your turn, or when the lock screen Live Activity changes, your computer sends a
short request to the League Remote push relay (`push.leagueremote.com`), which forwards it to Apple Push Notification service (APNs) for an iPhone or to Firebase Cloud Messaging (FCM) for an Android phone. The sending keys must stay with the developer, which is why the relay exists.

Each relay request contains only: the push token, the event (for example "match found" or "your
turn"), the queue name, the name of the champion you picked, the phase and its timer, and your
computer's local network address (so tapping the notification opens the right computer). It does
not contain your Riot ID, summoner name, chat, friends or match history. Notification texts are
fixed phrases built into the app.

The relay is stateless: it does not store or log requests and keeps nothing after passing the notification to Apple or Google. It runs on Cloudflare Workers, whose platform may keep standard technical logs (such
as IP addresses) under its own privacy policy. If you set up your own APNs key on your computer, notifications for an iPhone go directly from your computer to Apple and the relay is not used. Turning
notifications off in the app or setting `KUMANDA_PUSH_RELAY=off` stops all relay requests.

## Third parties

League Remote does not include advertising or cross-app tracking SDKs. The phone app includes Google
Analytics for Firebase for anonymous usage statistics (see "Usage statistics" above). Besides the
League client on your computer and the game's local Live Client Data API, it communicates with GitHub
and CommunityDragon (see "Internet connections" above), the developer's report server (hosted on
Cloudflare), Google Analytics for Firebase and, if you turn on notifications, the League Remote push relay (hosted on Cloudflare Workers) and Apple APNs or Google Firebase Cloud Messaging. Your use of League of Legends is governed by Riot Games' own
terms and privacy policy.

## Children

League Remote is not directed at children and does not knowingly collect personal data from them.

## Changes

If this policy changes, the updated version will be published at this address with a new effective
date.

## Contact

Questions or requests: open an issue at
<https://github.com/duhanayan/league-remote-desktop/issues>. The current version of this policy is at
<https://leagueremote.com/privacy.html>.

*League Remote isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or
anyone officially involved in producing or managing Riot Games properties. Riot Games, and all
associated properties are trademarks or registered trademarks of Riot Games, Inc.*

---

## Turkish translation (Türkçe)

*Turkish translation of the policy above.*

### Özet

League Remote kişisel veri satmaz veya paylaşmaz. Hesap ve reklam yoktur. Oyun verilerin yerel
ağında, telefonun ile kendi bilgisayarın arasında kalır. İsteğe bağlı bildirimler hiçbir şey
saklamayan küçük bir röleden geçer (aşağıdaki "Anlık bildirimler" bölümüne bak). Uygulamalar ayrıca
tanılama raporları gönderir, telefon uygulaması da Google Analytics for Firebase üzerinden anonim
kullanım istatistikleri gönderir. İkisinde de Riot ID, sohbet, arkadaş veya başka kişisel bilgi yoktur
ve ikisi de istediğin zaman kapatılabilir (aşağıdaki "Tanılama raporları" ve "Kullanım istatistikleri"
bölümlerine bak).

### League Remote nasıl çalışır

- **Masaüstü uygulaması** kendi bilgisayarında çalışır. Aynı bilgisayarda açık olan League of
  Legends istemcisiyle (istemcinin `127.0.0.1` üzerindeki yerel API'si aracılığıyla) konuşur ve
  League Remote arayüzünü yerel ağında sunar.
- **Telefon uygulaması** bu masaüstü uygulamasına yerel ağ (Wi-Fi) üzerinden
  doğrudan bağlanır. İsteğe bağlı bildirimler dışında hiçbir şey geliştiricinin
  işlettiği bir sunucudan geçmez (aşağıdaki "Anlık bildirimler" bölümüne bak).

### Topladığımız veriler

**Yalnız tanılama raporları ve anonim kullanım istatistikleri.** Geliştirici ad, Riot ID, maç
geçmişi, arkadaş veya sohbet toplamaz. İkisi aşağıda "Tanılama raporları" ve "Kullanım istatistikleri"
bölümlerinde anlatılır. Aşağıda anlatılan bildirim
rölesi iletileri yalnız Apple'a veya Google'a aktarır ve hiçbir şey saklamaz.

### Kendi cihazlarında işlenen veriler

League Remote'un çalışması için bazı veriler yerel olarak işlenir. Bu veriler, aşağıdaki "Anlık
bildirimler" bölümünde anlatılan durum dışında cihazlarından veya ağından çıkmaz:

- **League istemcisi verileri** (lobi, şampiyon seçimi, arkadaşlar, sohbet, maç bilgileri)
  bilgisayarındaki istemciden okunur ve telefonunda gösterilir. Telefon uygulaması bunları
  göstermek için gerekenin ötesinde saklamaz.
- **Erişim kodu:** eşleştirme rastgele bir erişim kodu üretir; kod bilgisayarında (`.kumanda_key`)
  ve telefonunda saklanır, böylece masaüstü uygulamasını yalnız eşlediğin cihazlar yönetebilir.
- **Ayarlar** (dil, bilgisayarın adresi, otomatik mod ayarları) telefonunda veya bilgisayarında
  yerel olarak saklanır.
- **İsteğe bağlı hata ayıklama kayıtları** (varsa) yalnız bilgisayarındaki League Remote veri klasörüne
  yazılır, hiçbir yere yüklenmez.

### Masaüstü uygulamasının internet bağlantıları

Masaüstü uygulaması herkese açık birkaç sunucuya istek gönderir. Bunların hiçbiri Riot ID'ni, oyun
verilerini, erişim kodunu veya başka bir kişisel veriyi içermez; her web isteği gibi, bağlanılan
sunucu IP adresini görür:

- **Güncellemeler:** paketlenmiş uygulama açılışta ve 2 saatte bir GitHub'da (`api.github.com`) yeni
  bir League Remote sürümü olup olmadığına bakar ve yeni sürümü GitHub'dan indirir. Kaynak koddan
  çalıştırmak veya `KUMANDA_NO_UPDATE=1` ayarlamak bunu kapatır.
- **Oyun modu adları:** oyun modu adlarının resmî çevirileri, telefonunun dili için League of Legends
  oyun verilerinin herkese açık bir kopyası olan CommunityDragon'dan (`raw.communitydragon.org`)
  indirilir.

Telefon uygulaması yalnız kendi bilgisayarına bağlanır; yazı tipleri uygulamayla
gelir, oyun görselleri bilgisayarından alınır. Tek istisna telefon uygulamasının demo modudur: şampiyon
ve simge görsellerini CommunityDragon'dan yükler.

### Tanılama raporları

Hataları ve yavaş çalışan yerleri bulup düzeltmek için telefon uygulaması ve masaüstü uygulaması,
geliştiricinin rapor sunucusuna (`reports.leagueremote.com`) tanılama raporları gönderir. Sunucuyu
hizmet sağlayıcı olarak Cloudflare barındırır ve verileri ülken dışında işleyebilir.

- **Ne gönderilir:** hata raporları (hatanın türü, uygulama kodunda nerede oluştuğu, o sırada açık
  olan ekran ve uygulamanın son günlük satırları) ve performans özetleri (ekranların akıcılığı, pil
  ve ısınma, hız, bellek kullanımı); bunlarla birlikte uygulama sürümü, işletim sistemi, cihaz modeli
  ve seninle ya da Riot hesabınla ilişkilendirilmeyen rastgele bir kurulum kimliği.
- **Ne asla gönderilmez:** Riot ID, oyuncu adları, arkadaşlar, sohbet, maç ayrıntıları, erişim
  anahtarın, parolalar veya e-posta adresleri. IP adresin saklanmaz.
- **Amaç ve hukuki dayanak:** uygulamaların çalışır ve hızlı kalması; bu, geliştiricinin meşru
  menfaatidir (AB GDPR, KVKK). Raporlar reklam veya profilleme için kullanılmaz, satılmaz ve
  paylaşılmaz.
- **Ne kadar süre:** raporlar en geç 180 gün sonra kendiliğinden silinir.
- **Kapatmak için:** hata raporları ve performans istatistikleri için ayrı birer düğme vardır;
  telefon uygulamasında **Profil → Tanılama**, masaüstü uygulamasının penceresinde **Tanılama**
  bölümünde. Düğmeyi kapatınca gönderim hemen durur.

### Kullanım istatistikleri (telefon uygulaması)

Hangi özelliklerin kullanıldığını ve uygulamanın nerede zor kullanıldığını görmek için telefon
uygulaması Google Analytics for Firebase'e anonim kullanım istatistikleri gönderir (Google hizmet
sağlayıcı olarak çalışır ve verileri ülken dışında işleyebilir).

- **Ne gönderilir:** hangi ekranları ve sekmeleri ne kadar süre açtığın, hangi düğmeleri ve komutları
  kullandığın (örneğin "sıraya gir", "kilitle", "eşle"), ilgili oyun modu ve şampiyon kimlikleri,
  hata kodları, sayılar ve süreler; bunlarla birlikte uygulama sürümü, işletim sistemi, cihaz modeli,
  dil, yaklaşık ülke (Google tarafından IP adresinden çıkarılır, Google IP adresini saklamaz) ve
  seninle ya da Riot hesabınla ilişkilendirilmeyen rastgele bir uygulama örneği kimliği.
- **Ne asla gönderilmez:** Riot ID, oyuncu veya arkadaş adları, sohbet metni, hesap kimlikleri,
  bilgisayarın adı veya adresi, erişim anahtarın, parolalar veya e-posta adresleri. Reklam kimliği
  toplanmaz; veriler reklam, uygulamalar arası izleme veya profilleme için kullanılmaz.
- **Amaç ve hukuki dayanak:** uygulamayı geliştirmek; bu, geliştiricinin meşru menfaatidir (AB GDPR,
  KVKK).
- **Ne kadar süre:** Google olay verilerini 2 ay saklar.
- **Kapatmak için:** telefon uygulamasında **Profil → Tanılama → Kullanım istatistiklerini paylaş**.
  Kapatınca gönderim hemen durur. Demo modunda yalnız demonun başladığı ve bittiği kaydedilir.

### İzinler

- **Kamera:** yalnız masaüstü uygulamasının gösterdiği eşleştirme QR kodunu okumak için kullanılır.
  Fotoğraf veya video çekilmez, saklanmaz, gönderilmez.
- **Yerel ağ:** kendi ağındaki League Remote masaüstü uygulamasını bulmak ve ona bağlanmak için kullanılır.
- **Bildirimler (isteğe bağlı):** maç bulunduğunda veya seçim/yasaklama sırası sana geldiğinde haber
  vermek için kullanılır. İstediğin zaman reddedebilir veya kapatabilirsin.

### Anlık bildirimler (isteğe bağlı)

Bildirimleri açarsan uygulama anlık bildirim jetonlarını (iPhone'da Apple'ın, Android'de Google'ın Firebase Cloud Messaging hizmetinin verdiği) **kendi** masaüstü uygulamana kaydeder. Jetonlar yalnız bilgisayarında (League Remote veri klasöründe) saklanır. Maç
bulunduğunda, sıra sana geldiğinde veya kilit ekranındaki canlı etkinlik değiştiğinde bilgisayarın
League Remote bildirim rölesine (`push.leagueremote.com`) kısa bir istek gönderir, röle de bunu iPhone için Apple Push Notification service'e (APNs), Android telefon için Firebase Cloud Messaging'e (FCM) iletir. Gönderim anahtarlarının geliştiricide kalması gerektiği için röle vardır.

Her röle isteği yalnız şunları içerir: anlık bildirim jetonu, olay ("maç bulundu", "sıra sende"
gibi), sıra adı, seçtiğin şampiyonun adı, aşama ve süresi, bir de bilgisayarının yerel ağ adresi
(bildirime dokununca doğru bilgisayar açılsın diye). Riot ID, sihirdar adı, sohbet, arkadaşlar veya
maç geçmişi gönderilmez. Bildirim metinleri uygulamaya gömülü sabit ifadelerdir.

Röle durumsuzdur: istekleri saklamaz veya kaydetmez, bildirimi Apple'a veya Google'a ilettikten sonra hiçbir şey tutmaz. Cloudflare Workers üzerinde çalışır; bu platform kendi gizlilik politikası kapsamında standart
teknik kayıtlar (IP adresi gibi) tutabilir. Bilgisayarına kendi APNs anahtarını kurarsan iPhone bildirimleri doğrudan bilgisayarından Apple'a gider ve röle kullanılmaz. Uygulamada bildirimleri
kapatmak veya `KUMANDA_PUSH_RELAY=off` ayarlamak tüm röle isteklerini durdurur.

### Üçüncü taraflar

League Remote'ta reklam veya uygulamalar arası izleme SDK'sı yoktur. Telefon uygulamasında anonim
kullanım istatistikleri için Google Analytics for Firebase bulunur (yukarıdaki "Kullanım
istatistikleri" bölümüne bak). League Remote, bilgisayarındaki League istemcisi ve oyunun yerel Live
Client Data API'si dışında GitHub ve CommunityDragon ile (yukarıdaki "internet bağlantıları"
bölümüne bak), geliştiricinin rapor sunucusuyla (Cloudflare üzerinde), Google Analytics for Firebase
ile ve bildirimleri açarsan League Remote bildirim rölesi (Cloudflare Workers üzerinde) ve Apple APNs veya Google Firebase Cloud Messaging ile iletişim kurar. League of Legends kullanımın Riot Games'in kendi
koşullarına ve gizlilik politikasına tabidir.

### Çocuklar

League Remote çocuklara yönelik değildir ve çocuklardan bilerek kişisel veri toplamaz.

### Değişiklikler

Bu politika değişirse güncel sürüm yeni yürürlük tarihiyle bu adreste yayımlanır.

### İletişim

Soru ve talepler için: <https://github.com/duhanayan/league-remote-desktop/issues> adresinde bir issue aç. Bu politikanın güncel
sürümü: <https://leagueremote.com/tr/privacy.html>.

*League Remote, Riot Games tarafından onaylanmamıştır ve Riot Games'in ya da Riot Games mülklerinin
üretimi veya yönetiminde resmî olarak yer alan herhangi birinin görüşlerini yansıtmaz. Riot Games
ve ilişkili tüm mülkler, Riot Games, Inc.'in ticari markaları veya tescilli ticari markalarıdır.*
