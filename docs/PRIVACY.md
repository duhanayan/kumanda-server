# Privacy Policy

**League Remote**: League of Legends phone remote (desktop app, iOS/Android app and web interface)

Effective date: **2026-12-09**

A Turkish translation is provided at the end: [Turkish translation (Türkçe)](#turkish-translation-türkçe).

## Summary

League Remote does not collect, sell or share any personal data. There are no accounts, no analytics,
no advertising and no tracking. Your game data stays between your phone and your own computer on
your local network. The only exception is optional iPhone notifications, which pass through a small
relay that stores nothing (see "Push notifications" below).

## How League Remote works

- The **desktop app** runs on your own computer. It talks to the League of Legends client that is
  running on the same computer (via the client's local API on `127.0.0.1`) and serves the League Remote
  interface on your local network.
- The **phone app** and the **web interface** connect directly to that desktop app over your local
  network (Wi-Fi). Nothing is routed through servers operated by the developer, except optional
  iPhone notifications (see "Push notifications" below) and diagnostic reports (see "Data we collect").

## Data we collect

**Only diagnostic reports, and only while they are switched on.** The developer does not collect names,
Riot IDs, match history, friends or chat. Both apps can send error reports and performance summaries to
`reports.leagueremote.com`; both are on by default and each has its own switch (phone: Profile →
Diagnostics; desktop: Diagnostics section of the window). Personal data is removed before sending. The
full, current text is the policy on [leagueremote.com/privacy.html](https://leagueremote.com/privacy.html).
The notification relay described below only passes messages on to Apple and keeps nothing.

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

The phone app and the web interface connect only to your own computer; fonts are bundled and game
images come from your computer. The only exception is the phone app's demo mode, which loads
champion and icon images from CommunityDragon.

## Permissions

- **Camera:** used only to scan the pairing QR code shown by the desktop app. No photos or videos are
  taken, stored or sent.
- **Local network:** used to find and connect to the League Remote desktop app on your own network.
- **Notifications (optional):** used to alert you when a match is found or when it is your turn to
  pick or ban. You can deny or revoke this at any time.

## Push notifications (optional, iPhone)

If you enable notifications on iPhone, the app registers Apple push tokens with **your own**
desktop app. The tokens are stored only on your computer (in the League Remote data folder). When a match
is found, when it is your turn, or when the lock screen Live Activity changes, your computer sends a
short request to the League Remote push relay (`push.leagueremote.com`), which forwards it to Apple Push
Notification service (APNs). Apple requires the sending key to stay with the developer, which is
why the relay exists.

Each relay request contains only: the push token, the event (for example "match found" or "your
turn"), the queue name, the name of the champion you picked, the phase and its timer, and your
computer's local network address (so tapping the notification opens the right computer). It does
not contain your Riot ID, summoner name, chat, friends or match history. Notification texts are
fixed phrases built into the app.

The relay is stateless: it does not store or log requests and keeps nothing after passing the
notification to Apple. It runs on Cloudflare Workers, whose platform may keep standard technical logs (such
as IP addresses) under its own privacy policy. If you set up your own APNs key on your computer,
notifications go directly from your computer to Apple and the relay is not used. Turning
notifications off in the app or setting `KUMANDA_PUSH_RELAY=off` stops all relay requests. On Android,
notifications are generated by the app itself; no push service is used. While notifications are
on, a background service keeps the connection to your own computer open so the app can notice a
match or your turn; it connects only to your computer.

## Third parties

League Remote does not include third-party analytics, advertising or tracking SDKs. League Remote communicates
only with the League client on your computer, the game's local Live Client Data API, GitHub and
CommunityDragon (see "Internet connections" above), and, only if you turn on iPhone notifications,
the League Remote push relay (hosted on Cloudflare Workers) and Apple APNs. Your use of League of Legends is
governed by Riot Games' own terms and privacy policy.

## Children

League Remote does not knowingly collect any data from anyone, including children.

## Changes

If this policy changes, the updated version will be published at this address with a new effective
date.

## Contact

Questions or requests: open an issue at
<https://github.com/duhanayan/kumanda-server/issues>. The current version of this policy is at
<https://leagueremote.com/privacy.html>.

*League Remote isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or
anyone officially involved in producing or managing Riot Games properties. Riot Games, and all
associated properties are trademarks or registered trademarks of Riot Games, Inc.*

---

## Turkish translation (Türkçe)

*Turkish translation of the policy above.*

### Özet

League Remote hiçbir kişisel veri toplamaz, satmaz veya paylaşmaz. Hesap, analiz, reklam ve izleme
yoktur. Oyun verilerin yerel ağında, telefonun ile kendi bilgisayarın arasında kalır. Tek istisna
isteğe bağlı iPhone bildirimleridir: bunlar hiçbir şey saklamayan küçük bir röleden geçer (aşağıdaki
"Anlık bildirimler" bölümüne bak).

### League Remote nasıl çalışır

- **Masaüstü uygulaması** kendi bilgisayarında çalışır. Aynı bilgisayarda açık olan League of
  Legends istemcisiyle (istemcinin `127.0.0.1` üzerindeki yerel API'si aracılığıyla) konuşur ve
  League Remote arayüzünü yerel ağında sunar.
- **Telefon uygulaması** ve **web arayüzü** bu masaüstü uygulamasına yerel ağ (Wi-Fi) üzerinden
  doğrudan bağlanır. İsteğe bağlı iPhone bildirimleri dışında hiçbir şey geliştiricinin
  işlettiği bir sunucudan geçmez (aşağıdaki "Anlık bildirimler" bölümüne bak).

### Topladığımız veriler

**Hiçbiri.** Geliştirici League Remote'tan hiçbir veri toplamaz veya saklamaz: ad, Riot ID, maç geçmişi,
cihaz kimliği, kullanım istatistiği veya çökme raporu yoktur. Aşağıda anlatılan bildirim rölesi
mesajları yalnız Apple'a iletir ve hiçbir şey tutmaz.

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

Telefon uygulaması ve web arayüzü yalnız kendi bilgisayarına bağlanır; yazı tipleri uygulamayla
gelir, oyun görselleri bilgisayarından alınır. Tek istisna telefon uygulamasının demo modudur: şampiyon
ve simge görsellerini CommunityDragon'dan yükler.

### İzinler

- **Kamera:** yalnız masaüstü uygulamasının gösterdiği eşleştirme QR kodunu okumak için kullanılır.
  Fotoğraf veya video çekilmez, saklanmaz, gönderilmez.
- **Yerel ağ:** kendi ağındaki League Remote masaüstü uygulamasını bulmak ve ona bağlanmak için kullanılır.
- **Bildirimler (isteğe bağlı):** maç bulunduğunda veya seçim/yasaklama sırası sana geldiğinde haber
  vermek için kullanılır. İstediğin zaman reddedebilir veya kapatabilirsin.

### Anlık bildirimler (isteğe bağlı, iPhone)

iPhone'da bildirimleri açarsan uygulama Apple anlık bildirim jetonlarını **kendi** masaüstü
uygulamana kaydeder. Jetonlar yalnız bilgisayarında (League Remote veri klasöründe) saklanır. Maç
bulunduğunda, sıra sana geldiğinde veya kilit ekranındaki canlı etkinlik değiştiğinde bilgisayarın
League Remote bildirim rölesine (`push.leagueremote.com`) kısa bir istek gönderir, röle de bunu Apple Push
Notification service'e (APNs) iletir. Apple gönderim anahtarının geliştiricide kalmasını istediği
için röle vardır.

Her röle isteği yalnız şunları içerir: anlık bildirim jetonu, olay ("maç bulundu", "sıra sende"
gibi), sıra adı, seçtiğin şampiyonun adı, aşama ve süresi, bir de bilgisayarının yerel ağ adresi
(bildirime dokununca doğru bilgisayar açılsın diye). Riot ID, sihirdar adı, sohbet, arkadaşlar veya
maç geçmişi gönderilmez. Bildirim metinleri uygulamaya gömülü sabit ifadelerdir.

Röle durumsuzdur: istekleri saklamaz veya kaydetmez, bildirimi Apple'a ilettikten sonra hiçbir şey
tutmaz. Cloudflare Workers üzerinde çalışır; bu platform kendi gizlilik politikası kapsamında standart
teknik kayıtlar (IP adresi gibi) tutabilir. Bilgisayarına kendi APNs anahtarını kurarsan
bildirimler doğrudan bilgisayarından Apple'a gider ve röle kullanılmaz. Uygulamada bildirimleri
kapatmak veya `KUMANDA_PUSH_RELAY=off` ayarlamak tüm röle isteklerini durdurur. Android'de
bildirimleri uygulamanın kendisi üretir; anlık bildirim servisi kullanılmaz. Bildirimler açıkken
bir arka plan hizmeti, maçı veya sıranı fark edebilmek için kendi bilgisayarınla bağlantıyı açık
tutar; yalnız bilgisayarına bağlanır.

### Üçüncü taraflar

League Remote'ta üçüncü taraf analiz, reklam veya izleme SDK'sı yoktur. League Remote yalnız bilgisayarındaki
League istemcisiyle, oyunun yerel Live Client Data API'siyle, GitHub ve CommunityDragon ile
(yukarıdaki "internet bağlantıları" bölümüne bak) ve yalnız iPhone bildirimlerini açarsan League Remote
bildirim rölesi (Cloudflare Workers üzerinde) ve Apple APNs ile iletişim kurar. League of Legends kullanımın Riot Games'in kendi koşullarına ve gizlilik
politikasına tabidir.

### Çocuklar

League Remote, çocuklar dahil hiç kimseden bilerek veri toplamaz.

### Değişiklikler

Bu politika değişirse güncel sürüm yeni yürürlük tarihiyle bu adreste yayımlanır.

### İletişim

Soru ve talepler için: <https://github.com/duhanayan/kumanda-server/issues> adresinde bir issue aç. Bu politikanın güncel
sürümü: <https://leagueremote.com/tr/privacy.html>.

*League Remote, Riot Games tarafından onaylanmamıştır ve Riot Games'in ya da Riot Games mülklerinin
üretimi veya yönetiminde resmî olarak yer alan herhangi birinin görüşlerini yansıtmaz. Riot Games
ve ilişkili tüm mülkler, Riot Games, Inc.'in ticari markaları veya tescilli ticari markalarıdır.*
