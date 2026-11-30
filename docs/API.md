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
| `GET /api/desktop/info` | `{name, hosts, port, key, pairUrl, qrSvg, webUrl, connected, phase, phones}`. `qrSvg`: segno ile çizilmiş satır içi SVG (segno yoksa `null`). `phones`: son 10 sn'de `/api/state` soran farklı uzak IP sayısı. `phase`: istemci kapalıysa `null`. |
| `POST /api/desktop/rotate-key` | Yeni kod üretir; yanıt yeni `info`. |
| `POST /api/desktop/open-web` | Web arayüzünü varsayılan tarayıcıda açar. |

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
| `/api/analysis` | Maç öncesi analiz: `{status: "idle"|"loading"|"ready"|"nodata", done, total, data: {teams: [...]}}`. `?test=<gameId>` geçmiş maçla dener. Oyuncu: `rank: {queue, queueCode: "solo"|"flex", tier, division, lp}`, `tags: [{text, kind: "good"|"bad"|"info", code, params}]`, `icon` (profil simgesi; botlarda ve bilinmiyorsa `0`). |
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
    "members": [{
      "name", "icon", "puuid", "isMe", "isLeader", "pos1", "pos2",
      "team": 100 | 200 | null,      // özel oyunda takım
      "bot": false, "champion": 0, "botUuid", "internalName", "difficulty", "botPosition"
    }]
  },
  "search": {"timeInQueue": 83, "estimate": 140},          // Matchmaking
  "readyCheck": {"response": "None"|"Accepted"|"Declined", "timer": 3},  // ReadyCheck (12 sn)

  "champSelect": {                   // ChampSelect
    "myAction": {"id", "type": "pick"|"ban", "championId", "intent": bool} | null,
    "allowed": [championId],         // seçilebilir/yasaklanabilir; myAction yoksa null
    "myTeam": [{"cellId", "championId", "locked", "acting": "pick"|"ban"|null,
                "position": "MIDDLE", "isMe", "name", "spells": [4, 14],
                "swaps": {"position"|"order"|"trade": {"id", "state"}}}],
    "theirTeam": [{"championId", "locked", "acting", "position"}],
    "bans": [championId], "bansMine": [...], "bansTheirs": [...],
    "myChampionId", "myPosition", "spells": [4, 14], "skinId", "skinSelectable",
    "timerPhase": "PLANNING"|"BAN_PICK"|"FINALIZATION", "timeLeft": 24,
    "side": "blue"|"red", "queueName": "…", "queueNameCode": null, "queueNameParams": null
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
| `create_custom` | `preset`: `sr`/`aram`/`practice` | Özel oyun / antrenman |
| `start_custom` | — | Özel oyunu başlat |
| `leave_lobby` | — | |
| `positions` | `first`, `second` | Rol tercihi |
| `search_start` / `search_cancel` | — | Sıra |
| `accept` / `decline` | — | Maç bulundu |
| `hover` | `actionId`, `championId` | Üzerine gel / göster |
| `lock` | `actionId`, `championId` | Kilitle/yasakla (`-1` = yasak yok) |
| `spells` | `spell1`, `spell2` | |
| `rune_page` | `pageId` | Aktif sayfa |
| `apply_runes` | `index`, `withSpells`, `overwritePageId?` | Önerilen rün; boş sayfa yoksa `message: "need_overwrite"`, `code: "NEED_OVERWRITE"` (409) |
| `save_page` | `pageId` (`"new"` olabilir), `name`, `primaryStyleId`, `subStyleId`, `selectedPerkIds[9]` | Rün düzenleyici |
| `skin` | `skinId` | Kostüm/renk |
| `swap` | `kind`: position/order/trade, `id`, `op`: request/accept/decline/cancel | Değişim |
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
