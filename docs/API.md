# Kumanda Server API

Sunucu varsayılan olarak `http://<bilgisayar-ip>:8765` adresinde dinler.

## Kimlik doğrulama

Her `/api/*` isteği erişim kodunu taşır:

- Başlık: `X-Key: <kod>` (tercih edilen), veya
- Sorgu: `?k=<kod>` (görseller `<img>` ile yüklendiği için `/icon` ve `/asset`'te gerekli)

Yanlış/eksik kod → `401 {"message": "Erişim kodu hatalı"}`.
İstemci kapalı → `503 {"message": "League istemcisi bulunamadı"}`.

## Okuma uçları (GET)

| Uç | Dönen |
|---|---|
| `/api/state` | Uygulamanın tüm ekranını belirleyen anlık durum (aşağıda). Saniyede bir sorgulanır. |
| `/api/queues` | Oynanabilir modlar: `[{id?, custom?, name, group}]`. `custom` varsa (`sr`, `aram`, `practice`) `create_custom` ile kurulur. |
| `/api/champions` | `[{id, name, positions: ["TOP"…]}]` (isme göre sıralı). |
| `/api/spells` | Şu anki modda seçilebilir büyüler: `[{id, name, icon}]` (`icon` → `/asset`). |
| `/api/runes` | `{pages: [...], canAdd, recommended: [...]}` (şampiyon seçiminde). |
| `/api/rune-tree` | Rün düzenleyici için ağaçlar: `[{id, name, icon, allowedSubStyles, slots: [{type, perks: [{id,name,icon,desc}]}]}]`. |
| `/api/skins` | Kilitli şampiyonun açık kostümleri: `{skins: [{id,name,tile,chromas:[{id,name,color,preview}]}], lockedCount}`. |
| `/api/analysis` | Maç öncesi analiz: `{status: "idle"|"loading"|"ready"|"nodata", done, total, data: {teams: [...]}}`. `?test=<gameId>` geçmiş maçla dener. |
| `/api/friends` | Arkadaşlar (çevrimiçiler önce). |
| `/api/conversations` | Sohbetler (grup sohbetleri önce). |
| `/api/messages?id=<sohbet>` | Son 100 mesaj `[{id, body, time, mine, system, from}]`. `system` = ortada gösterilecek bildirim. |
| `/api/recent-players` | Son oynanan oyuncular (davet için). |
| `/api/bots` | Özel oyunda eklenebilir botlar `[{id, difficulties}]`. |
| `/api/autopilot` | `{settings, events, pages}`. |
| `/icon/<championId>` | Şampiyon simgesi (PNG). |
| `/asset?p=/lol-game-data/assets/...` | İstemcinin oyun görselleri (büyü, rün, profil simgesi, kostüm). Sadece bu önek kabul edilir. |

### `/api/state`

```jsonc
{
  "connected": true,                 // false ise diğer alanlar yok
  "phase": "Lobby",                  // None | Lobby | Matchmaking | ReadyCheck | ChampSelect |
                                     // GameStart | InProgress | Reconnect | PreEndOfGame | WaitingForStats | EndOfGame
  "webVersion": "…",                 // web arayüzü dosya sürümü (web istemcisi kendini yeniler)
  "summoner": {"name": "…", "tag": "EUW"},
  "social": {"unread": 0, "invites": [{"id", "from", "fromId", "queue"}]},
  "autopilot": {"enabled": false, "last": {"time", "text"} | null},

  "lobby": {                         // Lobby/Matchmaking/ReadyCheck'te
    "queueId": 420, "queueName": "Ranked Solo/Duo", "isCustom": false,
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
    "side": "blue"|"red", "queueName": "…"
  },
  "game": {"loaded": true, "gameTime": 81}                 // GameStart/InProgress
}
```

Rol değerleri her zaman büyük harf: `TOP JUNGLE MIDDLE BOTTOM UTILITY FILL UNSELECTED`.
Swap `state`: `AVAILABLE | SENT | RECEIVED | INVALID | BUSY`.

## Komutlar (POST `/api/action`)

Gövde: `{"type": "<komut>", ...}`. Yanıt her zaman 200:
`{"ok": bool, "status": <istemci kodu>, "message": <istemci mesajı | null>, "spells": <not>}`.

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
| `apply_runes` | `index`, `withSpells`, `overwritePageId?` | Önerilen rün; boş sayfa yoksa `message: "need_overwrite"` (409) |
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
