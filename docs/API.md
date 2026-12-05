# Kumanda Server API

Sunucu varsayılan olarak `http://<bilgisayar-ip>:8765` adresinde dinler.

## Kimlik doğrulama

Her `/api/*` isteği erişim kodunu taşır:

- Başlık: `X-Key: <kod>` (tercih edilen), veya
- Sorgu: `?k=<kod>` (görseller `<img>` ile yüklendiği için `/icon` ve `/asset`'te gerekli)

Yanlış/eksik kod → `401 {"message": "Erişim kodu hatalı", "code": "BAD_KEY"}`.
İstemci kapalı → `503 {"message": "League istemcisi bulunamadı", "code": "CLIENT_NOT_FOUND"}`.

## QR ile eşleştirme

Masaüstü uygulaması (ve `python3 server.py` terminalde) şu adresi QR kodu olarak gösterir:

```
kumanda://pair?v=1&hosts=192.168.1.4,10.0.0.12&port=8765&key=C5l36E25&name=DUHAN-PC
```

| Parametre | Anlamı |
|---|---|
| `v` | Sözleşme sürümü, `1`. Uygulama tanımadığı ana sürümde "uygulamayı güncelle" demeli. |
| `hosts` | Bilgisayarın yerel ağ IPv4 adresleri, virgülle, en olası ilk sırada: varsayılan rotanın arayüzü önce; loopback, `169.254.*` ve sanal bağdaştırıcılar (docker, vEthernet/WSL, utun/VPN, VirtualBox/VMware…) atlanır. |
| `port` | Sunucu portu (varsayılan 8765). |
| `key` | Erişim kodu (URL kodlu). |
| `name` | Bilgisayarın adı (URL kodlu, isteğe bağlı). |

Uygulama her adresi sırayla (veya paralel, ~2,5 sn zaman aşımıyla) `GET /api/state` + `X-Key` ile dener:
`200` veya `503 CLIENT_NOT_FOUND` = eşleşti, `401` = kod eski (QR yenilenmiş), hiçbiri = "aynı Wi-Fi'da mısınız?".
Tüm `hosts` listesini saklar; kayıtlı adres ulaşılmaz olunca diğerlerini bir kez dener.

**Kod yenileme:** masaüstündeki "Yeni kod oluştur" yeni kodu hemen yazar, eski kod o anda `401` alır;
telefonların QR'ı yeniden taraması gerekir.

### Masaüstü uçları (sadece bu bilgisayar)

Masaüstü penceresi (`/desktop.html`) için. Erişim kodu **istemez**, ama sadece `127.0.0.1`'den gelen,
`Host` başlığı `127.0.0.1`/`localhost` olan ve `X-Kumanda-Desktop: 1` başlığını taşıyan istekleri kabul eder;
diğerleri `403 LOCAL_ONLY` alır. `desktop.*` dosyaları da ağdan istenirse `404` döner.

| Uç | Dönen |
|---|---|
| `GET /api/desktop/info` | `{name, hosts, port, key, pairUrl, qrSvg, webUrl, connected, phase, phones, phone, summoner, pairRequests, pushUi}`. `qrSvg`: segno ile çizilmiş satır içi SVG (segno yoksa `null`). `phone`: bağlı telefon `{name, web}` ya da `null` (bkz. "Tek telefon"); `phones`: 0/1 (eski alan). `summoner`: istemcide oturum açmış oyuncu `{name, tag, icon}` ya da `null`. `phase`: istemci kapalıysa `null`. |
| `POST /api/desktop/rotate-key` | Yeni kod üretir; yanıt yeni `info`. |
| `GET /api/desktop/push` | Bildirim durumu: `{configured, depsMissing: [...], keyId, teamId, hasKey, devices: [{id, name, platform, env, events, updatedAt}], lastError: {status, reason, time} \| null, lastOk}`. Özel anahtarın içeriği ve cihaz belirteçleri **dönmez**; `id` belirtecin özetinin ilk 12 hanesi. |
| `POST /api/desktop/push/config` | `{keyId, teamId, p8?}` → yeni durum. `p8`: .p8 dosyasının metni (≤ 16 KB); verilmezse kayıtlı anahtar kalır, sadece kimlikler değişir. Hata: `400 PUSH_BAD_IDS / PUSH_BAD_KEY_FILE / PUSH_NEED_KEY_FILE / PUSH_DEPS_MISSING`. |
| `POST /api/desktop/push/clear` | Anahtarı ve `apns.json`'u siler → yeni durum. |
| `POST /api/desktop/push/test` | `PUSH_TEST`'i tüm cihazlara gönderir, sonuçları ≤ 15 sn bekler: `{results: [{id, name, ok, status, reason, removed?}], status}`. Hata: `400 PUSH_NOT_CONFIGURED / PUSH_DEPS_MISSING / PUSH_NO_DEVICES`. |
| `POST /api/desktop/push/remove-device` | `{id}` → cihazı siler → yeni durum. |

## Bildirimler (iPhone, APNs)

Sözleşme v1. Telefon kilitliyken de üç olayda bildirim: **maç bulundu**, **yasaklama sırası**, **seçim sırası**.
iPhone'a bildirimi sunucu APNs üzerinden gönderir; Android uygulaması sunucu bildirimi kullanmaz, aynı
tespit kurallarını `/api/state` üzerinden kendi arka plan servisinde uygular.

### Olaylar

Sunucunun otomatik mod döngüsü (saniyede bir; otomatik mod kapalıyken de, bildirim alacak cihaz ve APNs
anahtarı varsa) istemciyi okur ve olayları otomatik mod harekete geçmeden önce aynı anlık görüntüden çıkarır:

| olay | ne zaman | tekrar anahtarı (`dedupe`) |
|---|---|---|
| `ready_check` | Aşama `ReadyCheck` oldu ve benim `playerResponse`'um `None` | Aşamaya giriş zamanı (epoch sn) |
| `ban_turn` | Şampiyon seçiminde benim `ban` eylemim `isInProgress` ve tamamlanmamış; zamanlayıcı `PLANNING` **değil** (gösterme aşaması sayılmaz) | Eylem `id`'si |
| `pick_turn` | Aynısı `pick` için | Eylem `id`'si |

Aynı tekrar anahtarı için ikinci bildirim gönderilmez. Eylem kimlikleri her şampiyon seçiminde baştan
(0'dan) başladığı için görülenler seçim oturumu değişince ya da seçimden çıkılınca sıfırlanır.
Otomatik mod olayı kendisi halledecekse (maç kabulü açık / ayarlı yasak / ayarlı seçim) bildirim yine
gider ama `*_AUTO` gövdesiyle.

### Kayıt (`X-Key` gerekir)

```jsonc
// POST /api/push/register
{"platform": "ios", "token": "<hex cihaz belirteci>", "env": "sandbox" | "production",
 "bundleId": "com.duhanayan.kumanda", "name": "<cihaz adı>",
 "events": {"ready_check": true, "ban_turn": true, "pick_turn": true}}
// → {"ok": true, "configured": bool}       configured = sunucuda APNs anahtarı var (ve bileşenler kurulu)
```

- Aynı belirteç yeniden kaydolursa kayıt güncellenir (ad, ortam, olay tercihleri). En çok 20 cihaz; aşılırsa en eskisi düşer.
- Eksik alanlar: `env` → `production`, `bundleId` → `com.duhanayan.kumanda`, `events` içinde olmayan olay → `true`.
- Hatalı gövde: `400 {"code": "PUSH_INVALID_REGISTRATION", "params": {"field": "platform"|"token"|"env"|"bundleId"|"events"|"body"}}`.
  `platform` şimdilik sadece `ios`; `token` 64–200 onaltılık karakter.
- `POST /api/push/unregister` `{"token": "..."}` → `{"ok": true}` (kayıt yoksa da).
- `GET /api/push/status` → `{"configured": bool, "devices": [{"name", "platform", "events"}]}` (belirteç dönmez).

Kayıtlar veri klasöründe `push_devices.json` (0600). APNs `410` veya `400 BadDeviceToken` dönerse cihaz silinir.

### APNs anahtarı

Token tabanlı kimlik: App Store Connect → Users and Access → Integrations → Keys'ten indirilen
`AuthKey_<KEYID>.p8` (P-256), Key ID ve Team ID. Veri klasöründe `apns.json` `{"keyId", "teamId", "keyPath"}`
ve anahtarın 0600 kopyası `apns_key.p8` durur. Ayarlamak için:

- Masaüstü penceresi → **Bildirimler**: .p8 dosyasını seç, Key ID / Team ID gir, **Kaydet**; **Test bildirimi gönder**.
- Penceresiz: `python3 server.py --apns-key ~/Downloads/AuthKey_ABC123DEFG.p8 --apns-key-id ABC123DEFG --apns-team-id DEF123GHIJ`
  (kaydeder ve sunucuyu başlatır; anahtar verilmezse kayıtlı anahtar kalır, sadece kimlikler değişir).

Aynı anahtar her iki ortamda geçerlidir; hangi sunucuya (`api.sandbox.push.apple.com` / `api.push.apple.com`)
gidileceğini cihazın kayıttaki `env`'i belirler. JWT (ES256, `{alg, kid}` / `{iss, iat}`) 45 dk önbelleklenir.
Bağımlılıklar `httpx[http2]` ve `cryptography`; kurulu değilse sunucu yine açılır, `configured` `false` olur.

### Gönderilen bildirim

```json
{"aps": {"alert": {"title-loc-key": "PUSH_READY_CHECK_TITLE", "loc-key": "PUSH_READY_CHECK_BODY", "loc-args": []},
         "sound": "default", "category": "READY_CHECK", "interruption-level": "time-sensitive", "thread-id": "kumanda"},
 "kumanda": {"event": "ready_check", "host": "192.168.1.4:8765"}}
```

Başlıklar: `apns-push-type: alert`, `apns-priority: 10`, `apns-topic: <bundleId>`,
`apns-collapse-id: <olay>-<dedupe>`, `apns-expiration`: `ready_check` için şimdi + 15 sn, sıra olaylarında
şimdi + kalan süre (en az 10 sn). `kumanda.host`: telefonun sunucuya ulaşacağı ilk yerel ağ adresi ve port.
Gönderim arka planda tek iş parçacığında, kuyrukla yapılır (döngüyü bekletmez; bağlantı 5 sn, istek 10 sn
zaman aşımı). `429/500/503` ve ağ hatasında bir kez, `403 ExpiredProviderToken`'da JWT yenilenip bir kez
yeniden denenir; diğer `403`'ler (ör. `InvalidProviderToken`: Key ID / Team ID / anahtar uyuşmuyor)
loglanır ve masaüstündeki durumda `lastError` olarak görünür.

| olay | `title-loc-key` | `loc-key` | `loc-args` | `category` |
|---|---|---|---|---|
| `ready_check` | `PUSH_READY_CHECK_TITLE` | `PUSH_READY_CHECK_BODY` / `PUSH_READY_CHECK_BODY_AUTO` | `[]` | `READY_CHECK` (eylemler `ACCEPT`, `DECLINE`) |
| `ban_turn` | `PUSH_BAN_TURN_TITLE` | `PUSH_BAN_TURN_BODY` / `PUSH_BAN_TURN_BODY_AUTO` | `["<kalan sn>"]` / `[]` | `TURN` |
| `pick_turn` | `PUSH_PICK_TURN_TITLE` | `PUSH_PICK_TURN_BODY` / `PUSH_PICK_TURN_BODY_AUTO` | `["<kalan sn>"]` / `[]` | `TURN` |
| `push_test` | `PUSH_TEST_TITLE` | `PUSH_TEST_BODY` | `[]` | yok (`interruption-level: active`) |

Yerelleştirme anahtarlarının tam listesi (iOS uygulamasının `Localizable.strings`'inde, 22 dilde):
`PUSH_READY_CHECK_TITLE`, `PUSH_READY_CHECK_BODY`, `PUSH_READY_CHECK_BODY_AUTO`, `PUSH_BAN_TURN_TITLE`,
`PUSH_BAN_TURN_BODY`, `PUSH_BAN_TURN_BODY_AUTO`, `PUSH_PICK_TURN_TITLE`, `PUSH_PICK_TURN_BODY`,
`PUSH_PICK_TURN_BODY_AUTO`, `PUSH_TEST_TITLE`, `PUSH_TEST_BODY`.

## Dil desteği

Sunucunun ürettiği metinler (hatalar, mod grupları, analiz etiketleri, otomatik mod
kayıtları…) Türkçedir ve geriye dönük uyumluluk için **aynen kalır**. Her birinin yanında
dilden bağımsız bir **kod** (ve gerekiyorsa `params`) gelir; istemci kodu kendi diline
çevirir, tanımadığı kodda Türkçe metne düşer. İstemciden (LCU) gelen adlar (sıra adları,
şampiyon, büyü, rün, kostüm adları) zaten istemcinin dilindedir, kod taşımaz.
`/api/state` → `locale` istemcinin dilini verir (ör. `"tr_TR"`). Kod tablosu: [Kodlar](#kodlar).

## Okuma uçları (GET)

| Uç | Dönen |
|---|---|
| `/api/state` | Uygulamanın tüm ekranını belirleyen anlık durum (aşağıda). Saniyede bir sorgulanır. |
| `/api/queues` | Oynanabilir modlar: `[{id?, custom?, name, nameCode?, group, groupCode}]`. `custom` varsa (`sr`, `aram`, `practice`) `create_custom` ile kurulur; bunlarda `nameCode` var (sunucu adı). `groupCode`: `ranked normal aram arena bots custom`. |
| `/api/champions` | `[{id, name, positions: ["TOP"…]}]` (isme göre sıralı). |
| `/api/spells` | Şu anki modda seçilebilir büyüler: `[{id, name, icon}]` (`icon` → `/asset`). |
| `/api/runes` | `{pages: [...], canAdd, recommended: [...]}` (şampiyon seçiminde). |
| `/api/rune-tree` | Rün düzenleyici için ağaçlar: `[{id, name, icon, allowedSubStyles, slots: [{type, perks: [{id,name,icon,desc}]}]}]`. |
| `/api/skins` | Kilitli şampiyonun açık kostümleri: `{skins: [{id,name,tile,chromas:[{id,name,color,preview}]}], lockedCount}`. |
| `/api/analysis` | Maç öncesi analiz: `{status: "idle"|"loading"|"ready"|"nodata", done, total, data: {teams: [...]}}`. `?test=<gameId>` geçmiş maçla dener. Oyuncu: `rank: {queue, queueCode: "solo"|"flex", tier, division, lp}`, `tags: [{text, kind: "good"|"bad"|"info", code, params}]`, `icon` (profil simgesi; botlarda ve bilinmiyorsa `0`). `loading` iken de `data` gelir: biten oyuncular dolu, analizi sürenler yalnız temel bilgiyle ve `pending: true` (takım `avgRank` yalnız `ready` iken). |
| `/api/friends` | Arkadaşlar (çevrimiçiler önce). |
| `/api/conversations` | Sohbetler (grup sohbetleri önce): `[{id, type, group, name, nameCode, tag, icon, unread, last}]`. `nameCode` sadece grup sohbetlerinde. `icon`: birebir sohbette karşıdakinin profil simgesi (grup sohbetlerinde ve bilinmiyorsa `0`). |
| `/api/messages?id=<sohbet>` | Son 100 mesaj `[{id, body, time, mine, system, from, fromIcon, notice}]`. `fromIcon`: başkasının sohbet mesajında gönderenin profil simgesi (kendi mesajlarında, bildirimlerde ve bulunamazsa `0`). `system` = ortada gösterilecek bildirim; tanınan bildirimlerde `notice: {code, name}` (yoksa `null`). |
| `/api/recent-players` | Son oynanan oyuncular (davet için): `[{summonerId, name, tag, championId, icon, time}]`. `icon` profil simgesi (bulunamazsa `0`). |
| `/api/bots` | Özel oyunda eklenebilir botlar `[{id, difficulties}]`. |
| `/api/autopilot` | `{settings, events: [{time, text, code, params}], pages}`. |
| `/icon/<championId>` | Şampiyon simgesi (PNG). |
| `/asset?p=/lol-game-data/assets/...` | İstemcinin oyun görselleri (büyü, rün, profil simgesi, kostüm). Sadece bu önek kabul edilir. |

**Profil simgeleri.** `icon` / `fromIcon` alanları profil simgesi kimliğidir; resim
`/asset?p=/lol-game-data/assets/v1/profile-icons/<id>.jpg` adresindedir. `0` (veya
arkadaş listesindeki gibi negatif değer) "bilinmiyor" demektir: istemci baş harf
göstermelidir. Bu alanlar sonradan eklendi; eski sunucular göndermez, istemciler
eksikse `0` saymalıdır. Sunucu ad/simge bilgisini istemciden puuid veya summonerId ile
önbellekli sorar (15 dk; bulunamayanlar 1 dk tekrar sorulmaz), son oynananlarda tek
toplu istek kullanır.
| `/api/pair-info` | Eşleştirme bilgisi: `{"v": 1, "name": "DUHAN-PC", "hosts": ["192.168.1.4", "10.0.0.12"], "port": 8765}`. İstemci kapalıyken de çalışır. Uygulama bağlandıktan sonra adres listesini tazelemek için kullanır (bkz. [QR ile eşleştirme](#qr-ile-eşleştirme)). |

### `/api/state`

```jsonc
{
  "connected": true,                 // false ise sadece webVersion ve serverName var
  "serverName": "DUHAN-PC",          // bilgisayarın adı (uygulamada "Bağlı: DUHAN-PC"); her zaman var
  "phase": "Lobby",                  // None | Lobby | Matchmaking | ReadyCheck | ChampSelect |
                                     // GameStart | InProgress | Reconnect | PreEndOfGame | WaitingForStats | EndOfGame
  "webVersion": "…",                 // web arayüzü dosya sürümü (web/ ve alt klasörleri; web istemcisi kendini yeniler)
  "locale": "tr_TR",                 // istemcinin dili (/riotclient/region-locale), bilinmiyorsa null
  "summoner": {"name": "…", "tag": "EUW", "icon": 3501},   // icon: profil simgesi (bilinmiyorsa 0)
  "social": {"unread": 0, "invites": [{"id", "from", "fromId", "fromCode",   // fromCode: "unknown_friend" | null
                                       "fromIcon",                         // davet edenin profil simgesi (bilinmiyorsa 0)
                                       "queue", "queueNameCode", "queueNameParams"}]},
  "autopilot": {"enabled": false, "last": {"time", "text", "code", "params"} | null},

  "lobby": {                         // Lobby/Matchmaking/ReadyCheck'te
    "queueId": 420, "queueName": "Ranked Solo/Duo", "isCustom": false,
    "queueNameCode": null,           // ad sunucuda üretildiyse kod (ör. "custom_sr"), istemci adıysa null
    "queueNameParams": null,         // queue_unknown için {"id": 1234}
    "showPositions": true, "pos1": "MIDDLE", "pos2": "TOP",
    "isLeader": true, "maxSize": 5, "maxTeam": 5,
    "chatId": "…",                   // lobi sohbet odası (sohbet id'si bununla başlar)
    "restrictions": [{"code": "QPPartyPositionCoverageRestriction", "puuids": [...], "args": {}}],
                                     // + Kumanda'nın kendi "PlayersNotReady" kodu: Lobby aşamasında lobiye henüz
                                     //   dönmemiş (ready: false) oyuncular; sıraya girmek INVALID_PLAYER verirdi
    "members": [{
      "name", "icon", "puuid", "isMe", "isLeader", "pos1", "pos2",
      "team": 100 | 200 | null,      // özel oyunda takım
      "bot": false, "champion": 0, "botUuid", "internalName", "difficulty", "botPosition"
    }]
  },
  "search": {"timeInQueue": 83, "estimate": 140},          // Matchmaking
  "penalty": {                       // None/Lobby/Matchmaking; yalnız ceza varken
    "queueLockout": {"seconds": 272, "reason": "QUEUE_DODGER", "mine": false, "name": "Arkadaş"},  // sıra yasağı
    "lowPriority": {"seconds": 241, "total": 300, "reason": "LEAVER_BUSTED", "mine": true, "names": []},
    "rankedRestriction": {"games": 2},           // dereceliden önce oynanacak normal oyun
    "warnings": [{"type": "PunishmentIncurred", "games": 5}],  // bilgisayarda onay bekleyen uyarılar
    "ban": {"permanent": false, "seconds": 86400, "reason": "…"}
  },
  "readyCheck": {"response": "None"|"Accepted"|"Declined", "timer": 3},  // ReadyCheck (12 sn)

  "champSelect": {                   // ChampSelect
    "myAction": {"id", "type": "pick"|"ban", "championId", "intent": bool} | null,
    "allowed": [championId],         // seçilebilir/yasaklanabilir; myAction yoksa null
    "myTeam": [{"cellId", "championId", "locked", "acting": "pick"|"ban"|null,
                "position": "MIDDLE", "isMe", "name", "bot": bool, "spells": [4, 14],
                "swaps": {"position"|"order"|"trade": {"id", "state"}}}],
    "theirTeam": [{"championId", "locked", "acting", "position",
                   "name": "…"|"",     // ad sadece istemci gösteriyorsa; gizli (HIDDEN) adlar hep ""
                   "bot": bool}],      // istemci botu açıkça bildiriyorsa (isHumanoid / hesapsız görünür oyuncu)
                                     // Ad yoksa uygulama "Bot" ya da theirTeam sırasına göre "Rakip 1", "Rakip 2"… yazar
    "bans": [championId], "bansMine": [...], "bansTheirs": [...],
    "myChampionId", "myPosition", "spells": [4, 14], "skinId", "skinSelectable",
    "timerPhase": "PLANNING"|"BAN_PICK"|"FINALIZATION", "timeLeft": 24, "timeTotal": 30,
    "currentActionType": "ban"|"pick"|null,  // şu an süren (tamamlanmamış) eylemlerin türü; planlamada null
    "canQuit": bool,                 // istemci "Çık" düğmesini gösteriyor mu (özel oyun: true, eşleşmeli: false)
    "side": "blue"|"red", "queueName": "…", "queueNameCode": null, "queueNameParams": null,
    "hasBans": true, "hasRunes": true, "hasSpells": true, // modda yasak / rün / büyü seçimi var mı
                                     // (kör seçim, ARAM, özel oyun: yasak yok; Arena, Swarm: rün ve büyü yok)
    "bench": [{"championId", "isPriority": bool}] | null,
                                     // ARAM "Kullanılabilir şampiyonlar": kimsenin seçmediği şampiyonlar
                                     // (oturumda benchEnabled → benchChampions); bank yoksa null
    "subset": [championId] | null,   // yeni ARAM: seçim başında sunulan 2–3 şampiyon; sadece seçim
                                     // eylemim sürerken ve allowSubsetChampionPicks açıksa
                                     // (GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list)
    "rerollsRemaining": 0            // kalan yeniden zar atma hakkı (allowRerolling kapalıysa 0)
  },
  "game": {"loaded": true, "gameTime": 81}                 // GameStart/InProgress
                                     // yükleme ekranında: {"loaded": false, "loadingSeconds": 37}
                                     // "loaded" = oyun içi "GameStart" olayı geldi (yükleme bitti); yükleme yüzdesi
                                     // hiçbir yerel API'de yok
}
```

Rol değerleri her zaman büyük harf: `TOP JUNGLE MIDDLE BOTTOM UTILITY FILL UNSELECTED`.
Swap `state`: `AVAILABLE | SENT | RECEIVED | INVALID | BUSY`.

## Komutlar (POST `/api/action`)

Gövde: `{"type": "<komut>", ...}`. Yanıt her zaman 200:

```jsonc
{"ok": bool, "status": <istemci kodu>, "message": <mesaj | null>, "spells": <not | null>,
 "code": <sunucu hata kodu | null>,   // sadece mesajı sunucu ürettiyse; LCU mesajlarında null
 "params": {...},                     // varsa (ör. UNKNOWN_COMMAND → {"type"})
 "spellsCode": <büyü notu kodu | null>, "spellsParams": {...}}  // apply_runes + withSpells
```

İstek çözülemezse `400 {"ok": false, "message": "Hatalı istek", "code": "BAD_REQUEST"}`,
istemci kapalıysa `503 {"ok": false, "message": "…", "code": "CLIENT_NOT_FOUND"}`.

| type | Alanlar | Açıklama |
|---|---|---|
| `create_lobby` | `queueId` | Lobi kur / modu değiştir |
| `quit_champselect` | — | Özel oyunda şampiyon seçimini iptal eder, herkes lobiye döner (`POST /lol-lobby/v1/lobby/custom/cancel-champ-select`). `canQuit` false ise `409 QUIT_NOT_ALLOWED` |
| `create_custom` | `preset`: `sr`/`aram`/`practice` | Özel oyun / antrenman |
| `start_custom` | — | Özel oyunu başlat |
| `leave_lobby` | — | |
| `positions` | `first`, `second` | Rol tercihi |
| `search_start` / `search_cancel` | — | Sıra |
| `accept` / `decline` | — | Maç bulundu |
| `hover` | `actionId`, `championId` | Üzerine gel / göster |
| `lock` | `actionId`, `championId` | Kilitle/yasakla (`-1` = yasak yok). ARAM'da `subset` kartından seçmek de budur |
| `spells` | `spell1`, `spell2` | |
| `rune_page` | `pageId` | Aktif sayfa |
| `apply_runes` | `index`, `withSpells`, `overwritePageId?` | Önerilen rün; boş sayfa yoksa `message: "need_overwrite"`, `code: "NEED_OVERWRITE"` (409) |
| `save_page` | `pageId` (`"new"` olabilir), `name`, `primaryStyleId`, `subStyleId`, `selectedPerkIds[9]` | Rün düzenleyici |
| `skin` | `skinId` | Kostüm/renk |
| `swap` | `kind`: position/order/trade, `id`, `op`: request/accept/decline/cancel | Değişim |
| `bench_swap` | `championId` | ARAM: şampiyonumu banktaki şampiyonla değiştir (`POST /lol-champ-select/v1/session/bench/swap/{championId}`). Şampiyon bankta değilse `409 BENCH_CHAMPION_UNAVAILABLE` |
| `reroll` | — | ARAM: yeniden zar at (`POST /lol-champ-select/v1/session/my-selection/reroll`). `rerollsRemaining` 0 ise `409 REROLL_NOT_ALLOWED` |
| `send_message` | `conversationId`, `body`, `group` | |
| `invite` | `summonerId` | Lobiye davet |
| `invite_answer` | `invitationId`, `op`: accept/decline | |
| `bot_add` | `team` ("100"/"200"), `championId`, `difficulty`, `position?` | Özel oyun |
| `bot_update` | `botUuid`, `internalName`, `team`, `championId`, `difficulty`, `position` | |
| `bot_remove` | `botUuid`, `internalName`, `team` | |
| `autopilot_save` | `settings`: `{enabled, autoAccept, picks[≤3], bans[≤3], spells[0|2], runes}` | |
| `play_again` | — | |

Bot zorlukları: `RSINTRO`, `RSBEGINNER`, `RSINTERMEDIATE`.
Sık hata kodları: `GATEKEEPER_RESTRICTED`, `INVALID_LOBBY`, `INVALID_PERMISSIONS`.

## Kodlar

### Hata kodları (`code`)

Hata gövdelerinde (`{"message", "code", "params"?}`) ve komut yanıtlarında.

| Kod | Türkçe mesaj | params |
|---|---|---|
| `BAD_KEY` | Erişim kodu hatalı | |
| `CLIENT_NOT_FOUND` | League istemcisi bulunamadı | |
| `BAD_REQUEST` | Hatalı istek | |
| `NOT_FOUND` | Bulunamadı | |
| `NO_CONVERSATION` | Sohbet seçilmedi | |
| `LOCAL_ONLY` | Sadece bu bilgisayardan kullanılabilir (`403`, masaüstü uçları) | |
| `INVALID_PATH` | Geçersiz yol | |
| `ASSET_NOT_FOUND` | Görsel yok | |
| `ICON_NOT_FOUND` | Simge yok | |
| `UNKNOWN_COMMAND` | Bilinmeyen komut: … | `type` |
| `UNKNOWN_CUSTOM_MODE` | Bilinmeyen özel mod | |
| `INVALID_POSITION` | Geçersiz rol | |
| `SPELLS_NOT_ALLOWED` | Bu büyüler bu modda seçilemez | |
| `INVALID_OP` | Geçersiz işlem | |
| `INVALID_SWAP` | Geçersiz değişim isteği | |
| `BENCH_CHAMPION_UNAVAILABLE` | Bu şampiyon bankta değil | `championId` |
| `REROLL_NOT_ALLOWED` | Yeniden zar atma hakkın yok | |
| `RUNES_INVALID` | Rün seçimi eksik veya kurallara aykırı | |
| `CANNOT_ADD_PAGE` | Yeni sayfa açılamıyor, mevcut bir sayfaya kaydet | |
| `PAGE_NOT_EDITABLE` | Bu sayfa düzenlenemiyor | |
| `PICK_CHAMPION_FIRST` | Önce bir şampiyon seç | |
| `RECOMMENDATION_NOT_FOUND` | Öneri bulunamadı | |
| `NEED_OVERWRITE` | `need_overwrite` (409; uygulama sayfa sormalı) | |
| `SKIN_NOT_SELECTABLE` | Bu kostüm seçilemiyor | |
| `EMPTY_MESSAGE` | Boş mesaj gönderilemez | |
| `MESSAGE_TOO_LONG` | Mesaj çok uzun | `max` |
| `AUTOPILOT_INVALID_RUNES` | Geçersiz rün seçimi | |
| `AUTOPILOT_NEED_TWO_SPELLS` | İki büyü seçmelisin | |
| `PUSH_INVALID_REGISTRATION` | Geçersiz bildirim kaydı | `field` |
| `PUSH_BAD_IDS` | Key ID ve Team ID 10 karakter olmalı (büyük harf ve rakam) (masaüstü) | |
| `PUSH_BAD_KEY_FILE` | Anahtar dosyası geçersiz (.p8 bekleniyor) (masaüstü) | |
| `PUSH_NEED_KEY_FILE` | Önce .p8 anahtar dosyasını seç (masaüstü) | |
| `PUSH_DEPS_MISSING` | Bildirim bileşenleri eksik (masaüstü) | |
| `PUSH_NOT_CONFIGURED` | Bildirim anahtarı yok (masaüstü) | |
| `PUSH_NO_DEVICES` | Kayıtlı cihaz yok (masaüstü) | |

`code` null ise `message` istemcinin (LCU) kendi mesajıdır; sık görülenler:
`GATEKEEPER_RESTRICTED`, `INVALID_LOBBY`, `INVALID_PERMISSIONS`, `LOBBY_NOT_FOUND`,
`INVALID_PARTY_SIZE`, `QUEUE_NOT_ENABLED`, `SUMMONER_NOT_FOUND`, `INVITE_FAILED`.

### Büyü notu (`spellsCode`)

| Kod | Anlamı | params |
|---|---|---|
| `SPELLS_NO_DATA` | Öneride büyü bilgisi yok | |
| `SPELLS_NOT_IN_MODE` | Önerilen büyüler bu modda seçilemiyor | `spell1`, `spell2` |
| `SPELLS_REJECTED` | İstemci kabul etmedi | `detail` |

### Mod grupları (`groupCode`)

`ranked` Dereceli · `normal` Normal · `aram` ARAM · `arena` Arena ve etkinlik ·
`bots` Yapay zekaya karşı · `custom` Özel oyun ve antrenman

### Sunucu mod adları (`nameCode` / `queueNameCode`)

| Kod | Türkçe ad | İstemci sıra no. |
|---|---|---|
| `custom_sr` | Sihirdar Vadisi — özel oyun | 3100 |
| `custom_draft` | Sihirdar Vadisi — özel oyun (seçmeli) | 3110 |
| `custom_all_random` | Sihirdar Vadisi — özel oyun (tamamen rastgele) | 3120 |
| `custom_tournament` | Sihirdar Vadisi — özel oyun (turnuva seçmeli) | 3130 |
| `practice` | Antrenman aracı | 3140 |
| `custom_aram` | ARAM — özel oyun | 3200 |
| `custom_aram_draft` | ARAM — özel oyun (seçmeli) | 3210 |
| `custom_aram_all_random` | ARAM — özel oyun (tamamen rastgele) | 3220 |
| `custom_aram_tournament` | ARAM — özel oyun (turnuva seçmeli) | 3230 |
| `custom_aram_mayhem` | ARAM: Mayhem — özel oyun | 3270 |
| `custom` | Özel oyun (bilinmeyen özel oyun) | |
| `queue_unknown` | Mod {id} (`params: {"id"}`) | |

Tabloda olmayan sıra numaraları için önce istemcinin kendi (yerelleştirilmiş) adı kullanılır.

### Lig sırası (`rank.queueCode`)

`solo` (Tek/Çift) · `flex` (Esnek)

### Analiz etiketleri (`tags[].code`)

| Kod | Türkçe | kind | params |
|---|---|---|---|
| `new_on_champ` | Bu şampiyonda yeni | bad | |
| `main_champ` | Ana şampiyonu | good | |
| `champ_expert` | Şampiyon uzmanı | good | |
| `champ_long_break` | Bu şampiyonu uzun süredir oynamıyor | info | |
| `win_streak` | {n} galibiyet serisi | good | `n` |
| `loss_streak` | {n} mağlubiyet serisi | bad | `n` |
| `in_form` | Formda | good | |
| `out_of_form` | Formsuz | bad | |
| `good_on_champ` | Bu şampiyonda başarılı | good | |
| `no_recent_games` | Son maç bilgisi yok | info | |

### Sohbet

Grup sohbeti `nameCode`: `champ_select` · `lobby` · `post_game` · `club` · `group`.

Bildirim `notice.code` (`name` = ilgili oyuncu, yoksa boş):

| Kod | Türkçe |
|---|---|
| `you_party_owner` | Artık lobi liderisin. |
| `party_owner` | {name} artık lobi lideri. |
| `joined_lobby` | {name} lobiye katıldı. |
| `left_lobby` | {name} lobiden ayrıldı. |
| `kicked_lobby` | {name} lobiden atıldı. |
| `joined_room` / `you_joined_room` | {name} katıldı / Sen katıldın |
| `left_room` / `you_left_room` | {name} ayrıldı / Sen ayrıldın |

Davet: `fromCode: "unknown_friend"` → ad bulunamadı ("Bir arkadaşın").

### Otomatik mod kayıtları (`events[].code`, `autopilot.last.code`)

| Kod | Türkçe | params |
|---|---|---|
| `autopilot_enabled` | Otomatik mod açıldı | |
| `settings_saved` | Ayarlar kaydedildi | |
| `match_accepted` | Maç kabul edildi | |
| `match_accept_failed` | Maç kabul edilemedi ({status}) | `status` |
| `spells_set` | Büyüler ayarlandı | |
| `spells_failed` | Büyüler ayarlanamadı: … | `reason` (büyü notu kodu) + o kodun params'ı |
| `champ_hovered` | {champion} gösterildi | `championId`, `champion` |
| `champ_banned` / `champ_ban_failed` | {champion} yasaklandı / yasaklanamadı ({status}) | `championId`, `champion`, `status`? |
| `champ_locked` / `champ_lock_failed` | {champion} kilitlendi / kilitlenemedi ({status}) | `championId`, `champion`, `status`? |
| `no_champion_left` | Uygun şampiyon kalmadı, yasak/seçim sana kaldı | `kind`: `ban`/`pick` |
| `runes_applied` | Önerilen rünler uygulandı | |
| `runes_failed` | Rünler uygulanamadı ({status}) | `status` |
| `runes_need_page` | Önerilen rünler için boş sayfa yok; … | |
| `rune_page_set` | Rün sayfası seçildi | |
| `rune_page_failed` | Rün sayfası seçilemedi ({status}) | `status` |
| `error` | Hata: … | `error` |

`champion` istemci dilindeki addır; çeviride `championId` ile kendi şampiyon listenizden ad alın.


## Yerel ağda bulunma ve onaylı eşleşme

Sunucu kendini Bonjour/mDNS ile `_kumanda._tcp.local.` olarak duyurur (TXT: `v=1`, `name`, `ver`; erişim kodu duyurulmaz).
Aşağıdaki uçlar **kod istemez**:

- `GET /api/hello` → `{"app": "kumanda", "name", "version", "pairRequest": true, "summoner": {"name", "tag", "icon"} | null}`:
  adresin Kumanda olduğunu ve istemcide kimin oturum açtığını (eşleşmeden önce göstermek için) öğrenir; istemci kapalıysa `summoner: null`.
- `GET /api/hello/icon` → oturumdaki oyuncunun profil simgesi (JPEG); yoksa 404. Başka görsele kodsuz erişim yok.
- `POST /api/pair-request` `{"device": "Duhan'ın iPhone'u"}` → `201 {"id", "code", "name", "ttl"}`. Bilgisayar penceresinde cihaz adı ve
  4 haneli `code` ile "İzin ver / Reddet" sorulur. Aynı anda en fazla 4 bekleyen istek (`429 PAIR_BUSY`); aynı IP'nin eski isteği düşer.
- `GET /api/pair-request?id=…` → `{"status": "pending" | "approved" | "denied" | "expired"}`; `approved` iken bir kez `"key"` döner
  (yalnız isteği açan IP'ye). İstekler 120 sn sonra düşer.
- Masaüstü (yalnız bu bilgisayar): `/api/desktop/info` → `pairRequests: [{id, device, code, ip}]`; `POST /api/desktop/pair-decide {id, allow}`.

## Tek telefon

Aynı anda yalnız bir telefon bağlanabilir. Son 10 sn içinde kodlu bir `/api/*` isteği (GET uçları ve `POST /api/action`) gönderen uzak cihaz "bağlı telefon"dur; o sürede başka bir IP'den gelen istekler `409 {code: "PHONE_BUSY", params: {device}}` alır (`device`: bağlı telefonun adı). Bağlı telefon 10 sn istek göndermezse yer boşalır. Bu bilgisayardaki tarayıcı (127.0.0.1) sayılmaz; görseller (`/icon`, `/asset`) ve bildirim kaydı (`/api/push/*`) bu kurala girmez. Bilgisayarda onaylanan QR'sız eşleşme (`GET /api/pair-request` → `approved`) eski telefonun yerini alır.

Cihaz adı: uygulama her istekte `X-Kumanda-Device: iPhone 11` başlığını gönderir (ASCII, en çok 40 karakter). Başlık yoksa ad User-Agent'tan tahmin edilir (`iPhone`, `Android`…) ve `web: true` olur.

Bağlantıyı kesme ve yer değiştirme:
- `POST /api/desktop/phone-disconnect` (yalnız bu bilgisayar): bağlı telefon düşer; o IP `409 {code: "PHONE_KICKED"}` alır, bilgisayarda izin verilene ya da Kumanda yeniden açılana (veya yeni kod oluşturulana) kadar.
- Telefon `POST /api/pair-request {device}` gönderir. Doğru `X-Key` ile gelirse istek "yer değiştirme"dir: `code: ""`, `takeover: true`, bilgisayarda kodsuz onay. Kodsuz gelirse normal QR'sız eşleşme (4 haneli kod). `/api/desktop/info` → `pairRequests[]` her istekte `takeover` ve `replaces` (izin verilirse bağlantısı kesilecek telefonun adı ya da `null`) taşır.
- İzin verilince (`GET /api/pair-request` → `approved`) istek sahibi bağlı telefon olur, eski telefon `PHONE_KICKED` alır.
