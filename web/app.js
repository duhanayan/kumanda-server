// LoL Kumanda — telefon arayüzü
// Her saniye sunucudan durumu alır ve hangi ekranın gösterileceğine karar verir.

const $ = (s) => document.querySelector(s);

const POSITIONS = [
  ["UNSELECTED", "Seç…"], ["TOP", "Üst"], ["JUNGLE", "Orman"], ["MIDDLE", "Orta"],
  ["BOTTOM", "Alt"], ["UTILITY", "Destek"], ["FILL", "Farketmez"],
];
const POS_SHORT = { TOP: "Üst", JUNGLE: "Orman", MIDDLE: "Orta", BOTTOM: "Alt", UTILITY: "Destek" };
const POS_LABEL = { ...POS_SHORT, FILL: "Farketmez" };
const TIMER_PHASE = { PLANNING: "Planlama", BAN_PICK: "Yasakla / Seç", FINALIZATION: "Son hazırlık" };

// ---------------------------------------------------------------------------
// Erişim kodu: ilk açılışta adresten (?k=...) alınır ve telefonda saklanır.
// ---------------------------------------------------------------------------
const storage = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};

const url = new URL(location.href);
const DEMO = url.searchParams.get("demo"); // tasarım önizlemesi için: ?demo=champ vb.
let KEY = url.searchParams.get("k");
if (KEY) {
  storage.set("kumanda_key", KEY);
  url.searchParams.delete("k");
  history.replaceState(null, "", url.pathname + url.search);
} else {
  KEY = storage.get("kumanda_key");
}

// ---------------------------------------------------------------------------
// Sunucuyla konuşma
// ---------------------------------------------------------------------------
let needKey = false;

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { "X-Key": KEY || "", "Content-Type": "application/json" },
  });
  if (r.status === 401) {
    needKey = true;
    throw new Error("401");
  }
  return r.json();
}

// İstemcinin hata kodları → anlaşılır metin
const ERROR_TR = {
  GATEKEEPER_RESTRICTED: "Sıraya girilemiyor: lobide bir kısıtlama var.",
  INVALID_LOBBY: "Lobi geçersiz, lobiyi yeniden kur.",
  INVALID_PERMISSIONS: "Bunu sadece lobi lideri yapabilir.",
  LOBBY_NOT_FOUND: "Lobi bulunamadı.",
  INVALID_PARTY_SIZE: "Lobideki oyuncu sayısı bu modda oynanamaz.",
  QUEUE_NOT_ENABLED: "Bu mod şu an kapalı.",
  SUMMONER_NOT_FOUND: "Oyuncu bulunamadı.",
  INVITE_FAILED: "Davet gönderilemedi.",
};
function errorText(msg, status) {
  if (!msg) return `İstemci hata verdi (${status})`;
  if (ERROR_TR[msg]) {
    // Kısıtlama varsa sebebini de ekle
    const r = msg === "GATEKEEPER_RESTRICTED" && currentLobby && (currentLobby.restrictions || [])[0];
    return r ? `Sıraya girilemiyor: ${restrictionText(r)}` : ERROR_TR[msg];
  }
  return msg;
}

async function act(type, extra = {}, { silent = false } = {}) {
  if (DEMO) { toast(`Önizleme: ${type}`); return { ok: true }; }
  try {
    const res = await api("/api/action", { method: "POST", body: JSON.stringify({ type, ...extra }) });
    if (!res.ok && !silent) toast(errorText(res.message, res.status));
    poll();
    return res;
  } catch {
    toast("Bağlantı hatası");
    return { ok: false };
  }
}

const icon = (id) => `/icon/${id}?k=${encodeURIComponent(KEY || "")}`;
const asset = (p) => `/asset?p=${encodeURIComponent(p || "")}&k=${encodeURIComponent(KEY || "")}`;
const img = (p, alt = "") => (p ? el("img", { src: asset(p), alt }) : el("span"));

// ---------------------------------------------------------------------------
// Yardımcılar
// ---------------------------------------------------------------------------
function show(id) {
  document.querySelectorAll("main > section").forEach((s) => (s.hidden = s.id !== id));
}

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3000);
}

const mmss = (sec) => `${Math.floor(sec / 60)}:${String(Math.max(0, sec) % 60).padStart(2, "0")}`;

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue; // null/undefined özellikleri atla
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of children) e.append(c);
  return e;
}

// Maç bulununca ses çalabilmek için tarayıcı ilk dokunuşta izin istiyor.
let audioCtx = null;
document.addEventListener("pointerdown", () => {
  if (!audioCtx) try { audioCtx = new AudioContext(); } catch {}
}, { once: true });

function alertMatchFound() {
  if (navigator.vibrate) navigator.vibrate([300, 150, 300, 150, 600]);
  if (!audioCtx) return;
  [0, 0.25, 0.5].forEach((t) => {
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.frequency.value = 880;
    g.gain.setValueAtTime(0.25, audioCtx.currentTime + t);
    g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + t + 0.2);
    o.connect(g).connect(audioCtx.destination);
    o.start(audioCtx.currentTime + t);
    o.stop(audioCtx.currentTime + t + 0.2);
  });
}

// ---------------------------------------------------------------------------
// Sabit veriler (bir kez yüklenir)
// ---------------------------------------------------------------------------
let champList = [];        // [{id, name}] isme göre sıralı
const champName = {};      // id -> ad
let queuesLoaded = false;

async function loadChampions() {
  if (champList.length) return;
  try {
    champList = await api("/api/champions");
    champList.sort((a, b) => a.name.localeCompare(b.name, "tr"));
    champList.forEach((c) => (champName[c.id] = c.name));
    if (csActionId != null) drawGrid();
    if (lastState) render(lastState); // takım satırlarına şampiyon adlarını yaz
  } catch {}
}

async function loadQueues() {
  if (queuesLoaded) return;
  try {
    const qs = await api("/api/queues");
    if (qs.length) renderQueues(qs);
  } catch {}
}

// Modları gruplar halinde çizer (Dereceli, Normal, ARAM, …, Özel oyun ve antrenman).
function renderQueues(qs) {
  const groups = new Map();
  for (const q of qs) {
    if (!groups.has(q.group)) groups.set(q.group, []);
    groups.get(q.group).push(q);
  }
  $("#queues").replaceChildren(...[...groups].map(([name, items]) =>
    el("div", { class: "group" },
      el("h3", {}, name),
      el("div", { class: "list" }, ...items.map((q) =>
        el("button", { onclick: () => chooseMode(q) },
          q.name, el("span", { class: "tag" }, "Seç ›"))
      )))
  ));
  queuesLoaded = true;
}

function chooseMode(q) {
  pickingMode = false;
  if (q.custom) act("create_custom", { preset: q.custom });
  else act("create_lobby", { queueId: q.id });
}

// ---------------------------------------------------------------------------
// Ekranlar
// ---------------------------------------------------------------------------
let lastPhase = null;
let lastState = null;
let pickingMode = false;  // lobideyken "Modu değiştir"e basıldı mı?
let currentLobby = null;

// Sunucudaki arayüz dosyaları değişince sayfayı yenile (ana ekrandan açılan
// uygulamada yenileme düğmesi olmadığı için). Seçim panelinde bir şey yazarken
// veya rün düzenlerken kesmeyelim; panel kapanınca yenilenir.
let webVersion = null;
function checkVersion(v) {
  if (!v || DEMO) return;
  if (webVersion === null) { webVersion = v; return; }
  // Panel açıkken veya mesaj yazarken yenileme yapma; kapanınca yenilenir
  if (v !== webVersion && !sheetKind && !social.open && !auto.open) location.reload();
}

function render(st) {
  checkVersion(st.webVersion);
  lastState = st;
  $("#dot").classList.toggle("on", !!st.connected);
  $("#conn-text").textContent = st.connected ? "İstemciye bağlı" : "İstemci bulunamadı";
  document.body.classList.toggle("focus", !!st.connected && st.phase === "ReadyCheck");

  if (!st.connected) {
    $("#offline-title").textContent = "League istemcisi bulunamadı";
    $("#offline-text").textContent = "Mac'te League istemcisini açıp giriş yapın. Bağlantı kendiliğinden kurulacak.";
    $("#who").textContent = "";
    show("v-offline");
    lastPhase = null;
    return;
  }

  renderSocialSummary(st.social);
  renderAutoIndicator(st);
  const s = st.summoner || {};
  $("#who").textContent = s.name ? `${s.name}${s.tag ? " #" + s.tag : ""}` : "";
  $("#profile-av").textContent = (s.name || "?").slice(0, 2);

  const phase = st.phase;
  if (phase === "ReadyCheck" && lastPhase !== "ReadyCheck") alertMatchFound();
  lastPhase = phase;

  if (phase !== "Lobby") { pickingMode = false; lobbyChat.id = null; lobbyChat.key = ""; }
  if (phase !== "ChampSelect") resetLoadout();
  if (!["GameStart", "InProgress", "Reconnect"].includes(phase)) resetAnalysis();

  switch (phase) {
    case "None":
      loadQueues();
      $("#btn-back-lobby").hidden = true;
      show("v-home");
      break;
    case "Lobby":
      if (pickingMode) {
        loadQueues();
        $("#btn-back-lobby").hidden = false;
        show("v-home");
      } else {
        renderLobby(st.lobby);
        show("v-lobby");
      }
      break;
    case "Matchmaking": {
      const q = st.search || {};
      $("#queue-name").textContent = st.lobby ? st.lobby.queueName : "Sırada";
      $("#q-time").textContent = mmss(Math.round(q.timeInQueue || 0));
      $("#q-est").textContent = q.estimate ? `Tahmini: ${mmss(q.estimate)}` : "";
      show("v-queue");
      break;
    }
    case "ReadyCheck": {
      const rc = st.readyCheck || {};
      const left = Math.max(0, 12 - (rc.timer || 0));
      $("#r-timer").textContent = String(left);
      $("#r-ring").setAttribute("stroke-dasharray", `${(578 * left) / 12} 578`);
      $("#ready-mode").textContent = st.lobby ? st.lobby.queueName : "Maç bulundu";
      const answered = rc.response && rc.response !== "None";
      $("#r-status").textContent =
        rc.response === "Accepted" ? "Kabul edildi. Diğer oyuncular bekleniyor…" :
        rc.response === "Declined" ? "Reddedildi." : "";
      $("#btn-accept").disabled = answered;
      $("#btn-decline").disabled = answered;
      show("v-ready");
      break;
    }
    case "ChampSelect":
      renderChampSelect(st.champSelect);
      show("v-champ");
      break;
    case "GameStart":
    case "InProgress":
    case "Reconnect":
      renderGameStatus(st.game || {});
      loadAnalysis();
      show("v-game");
      break;
    case "PreEndOfGame":
    case "WaitingForStats":
    case "EndOfGame":
      show("v-end");
      break;
    default:
      $("#other-phase").textContent = `İstemci durumu: ${phase}`;
      show("v-other");
  }
}

// Rol simgeleri (harita köşesi fikrinden, kendi çizimimiz)
const ROLE_SVG = {
  TOP: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" opacity="0.35" stroke-width="1.8"/><path d="M5 19V5h14" stroke-width="3"/></svg>',
  JUNGLE: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 20h17"/><path d="M6 20 4 12.5l4 4.5"/><path d="M9.5 20 9 7.5l3.5 8"/><path d="M12.5 15.5 15.5 5l.5 15"/><path d="M16 14l4.5-3.5L18.5 20"/></svg>',
  MIDDLE: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" opacity="0.35" stroke-width="1.8"/><path d="M6 18 18 6" stroke-width="3" stroke-linecap="round"/></svg>',
  BOTTOM: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" opacity="0.35" stroke-width="1.8"/><path d="M5 19h14V5" stroke-width="3"/></svg>',
  UTILITY: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 5 6v5c0 5 3 8 7 10 4-2 7-5 7-10V6z"/></svg>',
  FILL: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="4" y="4" width="6.5" height="6.5"/><rect x="13.5" y="4" width="6.5" height="6.5"/><rect x="4" y="13.5" width="6.5" height="6.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5"/></svg>',
};
function roleIcon(pos) {
  const s = el("span", { style: "display:flex" });
  s.innerHTML = ROLE_SVG[pos] || ""; // sabit, kendi yazdığımız SVG
  return s;
}

// İstemcinin lobi kısıtlama kodları → anlaşılır metin
const RESTRICTION_TR = {
  QPPartyPositionCoverageRestriction: "Birinci roller takımda farklı olmalı: kırmızı işaretli oyuncular aynı rolü seçmiş.",
  PlayerLevelRestriction: "Bir oyuncunun seviyesi bu mod için yetersiz.",
  PlayerAvailableChampionRestriction: "Bir oyuncunun bu mod için yeterli şampiyonu yok.",
  PlayerTimedRestriction: "Bir oyuncunun sıra cezası var.",
  PlayerBannedRestriction: "Bir oyuncu bu modda oynayamıyor (ceza).",
  PlayerRankedSuspensionRestriction: "Bir oyuncunun dereceli cezası var.",
  PlayerLeaverBustedRestriction: "Bir oyuncu düşük öncelikli sırada.",
  PlayerDodgeRestriction: "Bir oyuncunun maçtan kaçma cezası var.",
  TeamMaxSizeRestriction: "Lobi bu mod için fazla kalabalık.",
  TeamMinSizeRestriction: "Lobi bu mod için yeterince kalabalık değil.",
  TeamSizeRestriction: "Lobideki oyuncu sayısı bu modda oynanamaz (ör. Esnek'te 4 kişi).",
  TeamHighMMRMaxSizeRestriction: "Yüksek ligde bu kadar kişiyle sıraya girilemez.",
  TeamDivisionRestriction: "Oyuncuların ligleri arasındaki fark bu mod için çok büyük.",
  TeamSkillRestriction: "Oyuncuların ligleri arasındaki fark bu mod için çok büyük.",
  PrerequisiteQueuesNotPlayedRestriction: "Bir oyuncu bu modun ön koşulunu tamamlamamış.",
  QueueDisabled: "Bu mod şu an kapalı.",
  QueueUnsupported: "Bu mod desteklenmiyor.",
  GameVersionMismatch: "Oyuncuların istemci sürümleri farklı.",
};
const restrictionText = (r) => RESTRICTION_TR[r.code] || `Sıraya girmeye engel bir durum var (${r.code}).`;

const DIFF_TR = { RSINTRO: "Giriş", RSBEGINNER: "Başlangıç", RSINTERMEDIATE: "Orta" };
const canManageBots = (lb) => lb && lb.isCustom && lb.isLeader;

// Lobi üye kartı: profil simgesi (botta şampiyon), isim, iki rol; boşsa kesik çerçeve
function memberCard(m, lb, team) {
  // Boş yer: davet paneli; özel oyunda lider isen "davet et / bot ekle" seçimi
  if (!m) {
    const bots = canManageBots(lb);
    return el("button", { class: "mcard empty", "aria-label": bots ? "Boş yer: oyuncu davet et veya bot ekle" : "Boş yer, oyuncu davet et",
      onclick: () => (bots ? openSlotPanel(team) : openInvitePanel()) },
      el("span", { class: "mav" }, "+"), el("span", { class: "mname" }, bots ? "Ekle" : "Davet et"));
  }
  if (m.bot) {
    const manage = canManageBots(lb);
    return el(manage ? "button" : "div", { class: "mcard bot", title: `${m.name} · ${DIFF_TR[m.difficulty] || "Bot"}`,
      onclick: manage ? () => openBotPanel(m) : null },
      el("span", { class: "mav" }, m.champion ? el("img", { src: icon(m.champion), alt: "" }) : "B"),
      el("span", { class: "mname" }, m.name || "Bot"),
      el("span", { class: "mroles muted" },
        BOT_ROLES.includes(m.botPosition) ? el("span", { class: "r1", title: POS_LABEL[m.botPosition] }, roleIcon(m.botPosition)) : "",
        DIFF_TR[m.difficulty] || "Bot"));
  }
  const pic = m.bot
    ? (m.champion ? el("img", { src: icon(m.champion), alt: "" }) : "B")
    : (profileIcon(m.icon) ? img(profileIcon(m.icon)) : (m.name || "?").slice(0, 2));
  const roles = [m.pos1, m.pos2].filter((p) => p && p !== "UNSELECTED");
  const roleLine = m.bot
    ? el("span", { class: "mroles muted" }, "Bot")
    : roles.length
      ? el("span", { class: "mroles" }, ...roles.map((p, i) => el("span", { class: i === 0 ? "r1" : "r2", title: POS_LABEL[p] || p }, roleIcon(p))))
      : el("span", { class: "mroles muted" }, lb.showPositions ? "Rol yok" : "");
  // Bu oyuncu bir kısıtlamadan etkileniyorsa kartı kırmızı işaretle
  const warn = (lb.restrictions || []).some((r) => (r.puuids || []).includes(m.puuid));
  return el("div", { class: "mcard" + (m.isMe ? " me" : "") + (warn ? " warn" : ""), title: `${m.name || ""}${roles.length ? " · " + roles.map((p) => POS_LABEL[p] || p).join(" / ") : ""}` },
    el("span", { class: "mav" }, pic, m.isLeader ? el("i", { class: "crown", title: "Lobi lideri" }) : ""),
    el("span", { class: "mname" }, m.isMe ? "Sen" : (m.name || "Oyuncu")),
    roleLine);
}

function renderLobby(lb) {
  if (!lb) return;
  currentLobby = lb;
  $("#lobby-queue").textContent = lb.queueName;
  $("#btn-search").textContent = lb.isCustom ? "Oyunu başlat" : "Sıraya gir";
  $("#btn-change-mode").hidden = !lb.isLeader;

  // Üyeler yan yana kartlarda: profil simgesi, isim, iki rol. Normal lobi 5'li tek satır,
  // özel oyun iki takım için 5'li iki satır.
  const members = lb.members.map((m) => (typeof m === "string" ? { name: m } : m));
  const perRow = Math.min(lb.maxTeam || 5, 5);
  const fill = (list) => [...list.slice(0, perRow), ...Array(Math.max(0, perRow - list.length)).fill(null)];
  if (lb.isCustom && members.some((m) => m.team)) {
    const blue = members.filter((m) => m.team === 100);
    const red = members.filter((m) => m.team === 200);
    $("#lobby-count").textContent = `Oyuncular · ${members.length} / ${perRow * 2}`;
    $("#lobby-members").replaceChildren(
      el("span", { class: "mrow-label blue" }, `Mavi takım · ${blue.length}/${perRow}`),
      el("div", { class: "mrow" }, ...fill(blue).map((m) => memberCard(m, lb, "100"))),
      el("span", { class: "mrow-label red" }, `Kırmızı takım · ${red.length}/${perRow}`),
      el("div", { class: "mrow" }, ...fill(red).map((m) => memberCard(m, lb, "200"))));
  } else {
    $("#lobby-count").textContent = `Takım · ${members.length} / ${perRow}`;
    $("#lobby-members").replaceChildren(el("div", { class: "mrow" }, ...fill(members).map((m) => memberCard(m, lb))));
  }

  const box = $("#positions");
  box.hidden = !lb.showPositions;
  // Rol düğmeleri (açılır liste yerine simgeli panel açar)
  lobbyPos = { p1: lb.pos1 || "UNSELECTED", p2: lb.pos2 || "UNSELECTED" };
  $("#pos2-btn").disabled = lobbyPos.p1 === "FILL";
  [["1", lobbyPos.p1], ["2", lobbyPos.p2]].forEach(([n, v]) => {
    $(`#pos${n}-icon`).replaceChildren(roleIcon(v));
    $(`#pos${n}-name`).textContent = POS_LABEL[v] || "Seç";
  });
  loadLobbyChat();

  // Rol zorunluluğu sadece sıralı modlarda; özel oyunda rol seçilebilir ama başlatmak için şart değil
  const needsRoles = lb.showPositions && !lb.isCustom &&
    (lobbyPos.p1 === "UNSELECTED" || (lobbyPos.p1 !== "FILL" && lobbyPos.p2 === "UNSELECTED"));
  // İstemcinin kısıtlamaları (aynı birincil rol, ceza, takım boyutu…): varsa sıraya girilemez
  const restrictions = lb.restrictions || [];
  $("#btn-search").disabled = !lb.isLeader || needsRoles || restrictions.length > 0;
  $("#lobby-note").textContent =
    restrictions.length ? restrictions.map(restrictionText).join(" ") :
    !lb.isLeader ? (lb.isCustom ? "Oyunu sadece lobi sahibi başlatabilir." : "Sıraya sadece lobi lideri girebilir.") :
    needsRoles ? "Sıraya girmeden önce rollerini seç." : "";
  $("#lobby-note").classList.toggle("warn", restrictions.length > 0);
}

// --- Şampiyon seçimi ---
let csActionId = null;   // şu an sıramız olan eylemin numarası
let csType = null;       // "pick" veya "ban"
let csSelected = 0;      // seçili şampiyon
let csAllowedKey = "";   // seçilebilir listesi değişti mi?
let csAllowed = [];

// Takım arkadaşı satırı (sol sütun): rol, şampiyon, ad ve durum; altında değişim düğmeleri
function teamRow(p) {
  const pic = el("div", { class: "pic" + (p.championId && !p.locked ? " hover" : "") });
  if (p.championId) pic.append(el("img", { src: icon(p.championId), alt: "" }));
  const champ = p.championId ? (champName[p.championId] || "") : "—";
  const who = p.isMe ? "Sen" : (p.name || "Takım arkadaşı");
  const status =
    p.acting === "ban" ? "yasaklıyor…" :
    p.acting === "pick" ? "seçiyor…" :
    p.championId && !p.locked ? "bakıyor" : "";
  return el("div", { class: "trow" + (p.isMe ? " me" : "") + (p.acting ? " acting" : "") + (p.locked ? " locked" : "") },
    pic,
    el("div", { class: "tinfo" },
      el("span", { class: "rl" }, POS_SHORT[p.position] || ""),
      el("span", { class: "ch" }, champ),
      el("span", { class: "st" + (status && (p.isMe || p.acting) ? " act" : "") }, status ? `${who} · ${status}` : who)),
    swapButtons(p));
}

// ---------------------------------------------------------------------------
// Rol / seçim sırası / şampiyon değişimi
// ---------------------------------------------------------------------------
const SWAP_KINDS = ["position", "order", "trade"];
const SWAP_LABEL = { position: "Rol", order: "Sıra", trade: "Şampiyon" };
const SWAP_WHAT = { position: "rol", order: "seçim sırası", trade: "şampiyon" };
let seenRequests = new Set();

function swap(kind, id, op) {
  return act("swap", { kind, id, op }).then((r) => {
    if (r.ok) toast({ request: "İstek gönderildi", cancel: "İstek iptal edildi", accept: "Kabul edildi", decline: "Reddedildi" }[op]);
    return r;
  });
}

// Takım arkadaşı satırının sağındaki tek değişim düğmesi; dokununca seçenekler açılır
function swapOptions(p) {
  return SWAP_KINDS.map((kind) => ({ kind, sw: p.swaps && p.swaps[kind] }))
    .filter(({ sw }) => sw && (sw.state === "AVAILABLE" || sw.state === "SENT"));
}

function swapButtons(p) {
  const opts = swapOptions(p);
  if (!opts.length) return "";
  const sent = opts.some(({ sw }) => sw.state === "SENT");
  return el("button", {
    class: "swap-btn" + (sent ? " sent" : ""),
    "aria-label": sent ? "Değişim istendi" : "Değişim iste",
    title: sent ? "Değişim istendi" : "Değişim iste",
    onclick: () => openSwapMenu(p),
  }, "⇄");
}

function openSwapMenu(p) {
  const who = p.name || (POS_SHORT[p.position] ? `${POS_SHORT[p.position]} oyuncusu` : "Takım arkadaşın");
  const items = swapOptions(p).map(({ kind, sw }) =>
    sw.state === "SENT"
      ? el("button", { class: "swap-opt sent", onclick: () => { closeSheet(); swap(kind, sw.id, "cancel"); } },
          el("b", {}, `${SWAP_LABEL[kind]} değişimi istendi`), el("span", { class: "muted small" }, "Dokun: isteği iptal et"))
      : el("button", { class: "swap-opt", onclick: () => { closeSheet(); swap(kind, sw.id, "request"); } },
          el("b", {}, `${SWAP_LABEL[kind]} değişimi`), el("span", { class: "muted small" }, `${who} ile ${SWAP_WHAT[kind]} değiş`)));
  openSheet("swap", "Değişim iste", items);
}

// Size gelen istekler: ekranın üstünde Kabul/Reddet kartı + uyarı
function renderRequests(cs) {
  const me = cs.myTeam.find((x) => x.isMe) || {};
  const reqs = [];
  for (const p of cs.myTeam) {
    for (const kind of SWAP_KINDS) {
      const sw = p.swaps && p.swaps[kind];
      if (sw && sw.state === "RECEIVED") reqs.push({ p, kind, sw });
    }
  }
  const ids = reqs.map((r) => `${r.kind}:${r.sw.id}`);
  if (ids.some((id) => !seenRequests.has(id))) alertMatchFound();
  seenRequests = new Set(ids);

  $("#cs-requests").replaceChildren(...reqs.map(({ p, kind, sw }) => {
    const who = p.name || (POS_SHORT[p.position] ? `${POS_SHORT[p.position]} oyuncusu` : "Takım arkadaşın");
    const detail =
      kind === "position" ? `Rolün ${POS_SHORT[me.position] || "?"} → ${POS_SHORT[p.position] || "?"} olacak` :
      kind === "trade" ? `${champName[me.championId] || "Şampiyonun"} ↔ ${champName[p.championId] || "onun şampiyonu"}` :
      "Seçim sıranız yer değiştirecek";
    return el("div", { class: "req compact" },
      el("div", { class: "req-text" },
        el("b", {}, `${who}: ${SWAP_WHAT[kind]} değişimi`),
        el("span", { class: "muted small" }, detail)),
      el("div", { class: "req-btns" },
        el("button", { class: "ghost danger", onclick: () => swap(kind, sw.id, "decline") }, "Reddet"),
        el("button", { class: "accept-sm", onclick: () => swap(kind, sw.id, "accept") }, "Kabul")));
  }));
}

// Rakip satırı (sağ sütun, aynalanmış): sadece kilitlenen şampiyonlar görünür
function enemySlot(p) {
  const pic = el("div", { class: "pic" + (p.championId && !p.locked ? " hover" : "") },
    p.championId ? el("img", { src: icon(p.championId), alt: "" }) : "?");
  const status = p.acting === "ban" ? "yasaklıyor…" : p.acting === "pick" ? "seçiyor…" : p.championId ? (p.locked ? "kilitli" : "bakıyor") : "bekliyor";
  return el("div", { class: "trow" + (p.acting ? " acting" : "") },
    pic,
    el("div", { class: "tinfo" },
      el("span", { class: "rl" }, POS_SHORT[p.position] || ""),
      el("span", { class: "ch" }, p.championId ? (champName[p.championId] || "") : "?"),
      el("span", { class: "st" + (p.acting ? " act" : "") }, status)));
}

// Yasaklar: her taraf için 5 slot, boşlar kesik çerçeve
function banRow(ids) {
  return Array.from({ length: 5 }, (_, i) => ids[i]
    ? el("span", { class: "ban", title: champName[ids[i]] || "" }, el("img", { src: icon(ids[i]), alt: champName[ids[i]] || "" }))
    : el("span", { class: "ban empty" }));
}

const SIDE_TEXT = { blue: ["MAVİ", "sol alttan başlarsın"], red: ["KIRMIZI", "sağ üstten başlarsın"] };
const SIDE_SVG = {
  blue: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" opacity="0.4"/><path d="M3 21h8v-8H3z" fill="currentColor"/></svg>',
  red: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" opacity="0.4"/><path d="M13 3h8v8h-8z" fill="currentColor"/></svg>',
};

function renderChampSelect(cs) {
  if (!cs) return;
  loadChampions();

  // Sıkı başlık: taraf, mod, aşama, süre
  const side = cs.side === "red" ? "red" : "blue";
  const sideEl = $("#cs-side");
  if (sideEl.dataset.side !== side) {
    sideEl.dataset.side = side;
    sideEl.className = `side ${side}`;
    sideEl.innerHTML = SIDE_SVG[side]; // sabit SVG
    sideEl.append(SIDE_TEXT[side][0]);
    sideEl.title = side === "blue" ? "Mavi taraf haritanın sol alt köşesinden başlar" : "Kırmızı taraf haritanın sağ üst köşesinden başlar";
  }
  $("#cs-mode").textContent = cs.queueName || "Şampiyon seçimi";
  $("#cs-phase").textContent = `${TIMER_PHASE[cs.timerPhase] || cs.timerPhase || ""} · ${SIDE_TEXT[side][1]}`;
  $("#cs-timer").textContent = cs.timeLeft > 0 ? cs.timeLeft : "–";

  renderRequests(cs);
  $("#cs-bans-mine").replaceChildren(...banRow(cs.bansMine || []));
  $("#cs-bans-theirs").replaceChildren(...banRow(cs.bansTheirs || []));
  $("#cs-team").replaceChildren(...cs.myTeam.map(teamRow));
  $("#cs-enemy").replaceChildren(...(cs.theirTeam || []).map(enemySlot));
  renderLoadout(cs);

  const a = cs.myAction;
  const me = cs.myTeam.find((p) => p.isMe) || {};
  const showSkins = !a && cs.skinSelectable;
  $("#cs-action").hidden = !a;
  $("#cs-skins").hidden = !showSkins;
  $("#cs-wait").hidden = !!a || showSkins;
  if (!a) {
    csActionId = null;
    $("#btn-lock").hidden = true;
    $("#btn-skip-ban").hidden = true;
    const locked = me.locked && me.championId;
    $("#cs-locked").hidden = !locked;
    if (locked) $("#cs-locked").textContent = `${champName[me.championId] || "Şampiyon"} kilitlendi`;
    $("#cs-wait").textContent = cs.timerPhase === "FINALIZATION" ? "Seçimler tamam. Maç birazdan başlıyor." : "Sıranı bekle…";
    return;
  }
  $("#cs-locked").hidden = true;
  $("#btn-lock").hidden = false;

  if (a.id !== csActionId) {
    csActionId = a.id;
    csType = a.type;
    csSelected = a.championId || 0;
    $("#cs-search").value = "";
    csAllowedKey = "";
    // Seçimde ve gösterme aşamasında filtre atanan rolle hazır gelsin (yasakta tüm roller)
    setRoleFilter(a.type === "pick" && POS_SHORT[cs.myPosition] ? cs.myPosition : "");
  }
  $("#cs-action-title").textContent =
    a.intent ? "Takımına göstermek istediğin şampiyonu seç" :
    a.type === "ban" ? "Yasaklanacak şampiyonu seç" : "Şampiyonunu seç";
  // Gösterme aşamasında kilitleme yok; seçim sırası gelince kilitlenir.
  $("#btn-lock").hidden = !!a.intent;
  $("#btn-lock").textContent = a.type === "ban" ? "Yasakla" : "Kilitle";
  $("#btn-skip-ban").hidden = a.type !== "ban";

  const key = (cs.allowed || []).join(",") + "|" + champList.length;
  if (key !== csAllowedKey) {
    csAllowedKey = key;
    csAllowed = cs.allowed || [];
    drawGrid();
  }
  updateLockButton();
}

let csRole = ""; // rol filtresi: "", TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY

function drawGrid() {
  const allowed = new Set(csAllowed);
  const term = $("#cs-search").value.trim().toLocaleLowerCase("tr");
  const list = champList.filter((c) =>
    allowed.has(c.id) &&
    (!term || c.name.toLocaleLowerCase("tr").includes(term)) &&
    (!csRole || (c.positions || []).includes(csRole)));
  $("#cs-grid").replaceChildren(...list.map((c) =>
    el("button", {
      class: "champ" + (c.id === csSelected ? " sel" : ""),
      "data-id": c.id,
      onclick: () => selectChampion(c.id),
    }, el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))
  ));
}

function selectChampion(id) {
  csSelected = id;
  document.querySelectorAll(".champ").forEach((b) => b.classList.toggle("sel", +b.dataset.id === id));
  updateLockButton();
  if (csActionId != null) act("hover", { actionId: csActionId, championId: id });
}

function updateLockButton() {
  $("#btn-lock").disabled = !csSelected;
}

// ---------------------------------------------------------------------------
// Sihirdar büyüleri ve rünler
// ---------------------------------------------------------------------------
let spellList = null;   // bu modda seçilebilen büyüler
let mySpells = [0, 0];
let runes = null;       // {pages, canAdd, recommended}
let runesKey = "";      // şampiyon/rol değişince önerileri yenile
let sheetKind = null;   // açık panel: "spell1" | "spell2" | "runes" | "overwrite"
let withSpells = true;  // önerilen rünlerle birlikte büyüleri de uygula

function resetLoadout() {
  seenRequests = new Set();
  skinsData = null;
  skinsKey = null;
  spellList = null;
  runes = null;
  runesKey = "";
  // Sadece şampiyon seçimine ait panelleri kapat (davet, rol, otomatik mod panelleri açık kalsın)
  if (CHAMP_SELECT_SHEETS.has(sheetKind)) closeSheet();
}
const CHAMP_SELECT_SHEETS = new Set(["spell1", "spell2", "runes", "overwrite", "editor", "swap"]);

async function loadSpells() {
  if (spellList) return;
  try {
    spellList = await api("/api/spells");
    renderSpellSlots();
    if (lastState) render(lastState); // takım satırlarına büyü simgelerini ekle
  } catch {}
}

async function loadRunes() {
  try {
    runes = await api("/api/runes");
    renderRuneButton();
    if (sheetKind === "runes") openRunes();
  } catch {}
}

function renderLoadout(cs) {
  renderSkinSection(cs);
  loadSpells();
  mySpells = cs.spells || [0, 0];
  renderSpellSlots();
  const key = `${cs.myChampionId}|${cs.myPosition}`;
  if (key !== runesKey) { runesKey = key; loadRunes(); }
}

const spellById = (id) => (spellList || []).find((s) => s.id === id);

let spellSlotsKey = "";
function renderSpellSlots() {
  const key = `${mySpells.join(",")}|${spellList ? spellList.length : 0}`;
  if (key === spellSlotsKey) return;
  spellSlotsKey = key;
  [1, 2].forEach((n) => {
    const s = spellById(mySpells[n - 1]);
    $(`#spell${n}`).replaceChildren(...(s ? [img(s.icon, s.name)] : []));
  });
}

function renderRuneButton() {
  const cur = runes && runes.pages.find((p) => p.current);
  $("#rune-key").replaceChildren(...(cur && cur.keystone ? [img(cur.keystone)] : []));
  $("#rune-name").textContent = cur ? cur.name : "Sayfa seç";
}

function openSheet(kind, title, children) {
  sheetKind = kind;
  $("#sheet-title").textContent = title;
  $("#sheet-body").replaceChildren(...children);
  $("#sheet").hidden = false;
  $("#sheet-bg").hidden = false;
}

function closeSheet() {
  sheetKind = null;
  $("#sheet").hidden = true;
  $("#sheet-bg").hidden = true;
}

function openSpellPicker(slot) {
  if (!spellList) { toast("Büyüler yükleniyor…"); return; }
  const current = mySpells[slot];
  openSheet(`spell${slot + 1}`, `${slot + 1}. büyü`, [
    el("div", { class: "spell-grid" }, ...spellList.map((s) =>
      el("button", { class: "spell-opt" + (s.id === current ? " sel" : ""), onclick: () => chooseSpell(slot, s.id) },
        img(s.icon, s.name), el("span", {}, s.name))
    )),
  ]);
}

function chooseSpell(slot, id) {
  const next = [...mySpells];
  const other = 1 - slot;
  if (next[other] === id) next[other] = next[slot]; // aynı büyü öbür kutudaysa yer değiştir
  next[slot] = id;
  mySpells = next;
  renderSpellSlots();
  closeSheet();
  act("spells", { spell1: next[0], spell2: next[1] });
}

function openRunes() {
  if (!runes) { toast("Rünler yükleniyor…"); return; }
  const recs = runes.recommended;
  const champ = champName[runesKey.split("|")[0]] || "";
  const recSection = recs.length
    ? [
        el("h4", {}, `Önerilen${champ ? " — " + champ : ""}`),
        (() => {
          const box = el("input", { type: "checkbox" });
          box.checked = withSpells;
          box.onchange = () => (withSpells = box.checked);
          return el("label", { class: "check" }, box, "Önerilen büyüleri de uygula");
        })(),
        ...recs.map((r) =>
          el("div", { class: "rec" },
            el("div", { class: "rec-top" },
              img(r.keystone.icon, r.keystone.name),
              el("div", { class: "rec-title" }, el("b", {}, r.keystone.name), el("span", { class: "muted small" }, r.descriptor)),
              el("div", { class: "rec-side" },
                el("div", { class: "styles" }, img(r.primary.icon, r.primary.name), img(r.secondary.icon, r.secondary.name)),
                recSpells(r.spells))),
            el("div", { class: "perk-row" }, ...r.perks.slice(1).map((p) => img(p.icon, p.name))),
            el("div", { class: "rec-actions" },
              el("button", { class: "ghost", onclick: () => openEditor({ name: `Kumanda: ${champ}`.trim(), ...r }) }, "Düzenle"),
              el("button", { class: "primary", onclick: () => applyRunes(r.index) }, "Uygula")))
        ),
      ]
    : [el("p", { class: "muted" }, "Önerileri görmek için önce bir şampiyonun üzerine gel.")];

  const pageSection = [
    el("h4", {}, "Sayfalarım"),
    ...runes.pages.map((p) =>
      el("div", { class: "page-wrap" },
        el("button", { class: "page-row" + (p.current ? " cur" : ""), onclick: () => choosePage(p.id) },
          img(p.keystone), el("span", { class: "name" }, p.name), p.current ? el("span", { class: "now" }, "Aktif") : ""),
        p.isEditable ? el("button", { class: "ghost small-btn", onclick: () => openEditor({ pageId: p.id, ...p }) }, "Düzenle") : "")
    ),
    el("button", { class: "ghost", onclick: () => openEditor({ name: "Kumanda" }) }, "Boş sayfayla başla"),
  ];
  openSheet("runes", "Rünler", [...recSection, ...pageSection]);
}

// Önerinin büyüleri: köşede sadece iki küçük simge (seçim yok; "Önerilen büyüleri de uygula" ile gelir)
function recSpells(ids) {
  if (!ids || ids.length !== 2 || !spellList) return "";
  const names = ids.map((id) => (spellById(id) || {}).name || "bu modda yok");
  return el("div", { class: "rec-spells", title: `Önerilen büyüler: ${names.join(" + ")}`, "aria-label": `Önerilen büyüler: ${names.join(" + ")}` },
    ...ids.map((id) => { const sp = spellById(id); return sp ? img(sp.icon, sp.name) : el("span", { class: "rec-spell-missing" }, "?"); }));
}

async function choosePage(id) {
  const res = await act("rune_page", { pageId: id });
  if (res.ok) { closeSheet(); loadRunes(); }
}

async function applyRunes(index, overwritePageId) {
  const extra = { index, withSpells };
  if (overwritePageId != null) extra.overwritePageId = overwritePageId;
  const res = await act("apply_runes", extra, { silent: true });
  if (res.message === "need_overwrite") return openOverwrite(index);
  if (!res.ok) return toast(res.message || "Rünler uygulanamadı");
  toast(!withSpells ? "Rünler uygulandı"
    : res.spells ? `Rünler uygulandı, büyüler uygulanamadı: ${res.spells}`
    : "Rünler ve büyüler uygulandı");
  closeSheet();
  loadRunes();
}

// Boş sayfa yoksa hangi sayfanın üzerine yazılacağını kullanıcıya soruyoruz.
function openOverwrite(index) {
  const editable = runes.pages.filter((p) => p.isEditable);
  openSheet("overwrite", "Boş rün sayfası yok", [
    el("p", { class: "muted" }, "Önerilen rünler hangi sayfanın üzerine yazılsın? O sayfadaki eski rünler silinir. Sayfanın adı \"Kumanda\" olarak değişir ve sonraki önerilerde hep bu sayfa kullanılır."),
    ...editable.map((p) =>
      el("button", { class: "page-row", onclick: () => applyRunes(index, p.id) },
        img(p.keystone), el("span", { class: "name" }, p.name), el("span", { class: "tag" }, "Üzerine yaz"))
    ),
    el("button", { class: "ghost", onclick: openRunes }, "Vazgeç"),
  ]);
}

// ---------------------------------------------------------------------------
// Otomatik mod paneli (otomasyonun kendisi Mac'teki sunucuda çalışır)
// ---------------------------------------------------------------------------
const auto = { open: false, data: null, s: null, spells: null };

async function openAuto() {
  if (social.open) closeSocial();
  $("#profile").hidden = true;
  setTab("auto-btn");
  auto.open = true;
  $("#auto").hidden = false;
  $("#auto-body").replaceChildren(el("p", { class: "muted center" }, "Yükleniyor…"));
  try {
    const [data, spells] = await Promise.all([api("/api/autopilot"), auto.spells ? auto.spells : api("/api/spells")]);
    auto.data = data;
    auto.s = { ...data.settings };
    auto.spells = spells;
    await loadChampions();
    drawAuto();
  } catch { $("#auto-body").replaceChildren(el("p", { class: "muted center" }, "Ayarlar yüklenemedi.")); }
}

function closeAuto() {
  setTab("tab-play");
  auto.open = false;
  $("#auto").hidden = true;
}

async function saveAuto() {
  const res = await act("autopilot_save", { settings: auto.s });
  if (!res.ok) return;
  try { auto.data = await api("/api/autopilot"); } catch {}
  drawAuto();
}

function prefChips(key) {
  const list = auto.s[key];
  return el("div", { class: "pref-list" },
    ...list.map((cid, i) => el("span", { class: "pref" },
      el("img", { src: icon(cid), alt: "" }),
      el("span", { class: "n" }, `${i + 1}.`), champName[cid] || cid,
      el("button", { "aria-label": "Kaldır", onclick: () => { auto.s[key] = list.filter((x) => x !== cid); saveAuto(); } }, "×"))),
    list.length < 3 ? el("button", { class: "add-btn", onclick: () => openAutoChampPicker(key) }, "+ Ekle") : "");
}

function openAutoChampPicker(key) {
  const other = key === "picks" ? auto.s.bans : auto.s.picks;
  let role = "";
  const search = el("input", { type: "search", placeholder: "Şampiyon ara…", autocomplete: "off" });
  const grid = el("div", { class: "grid", style: "padding-bottom:0" });
  const roles = el("div", { class: "role-filter" }, ...[["", "Tümü"], ["TOP", "Top"], ["JUNGLE", "Jungle"], ["MIDDLE", "Mid"], ["BOTTOM", "ADC"], ["UTILITY", "Supp"]]
    .map(([r, label]) => el("button", { class: r ? "" : "sel", onclick: (e) => {
      role = r;
      roles.querySelectorAll("button").forEach((b) => b.classList.toggle("sel", b === e.currentTarget));
      draw();
    } }, label)));
  const draw = () => {
    const term = search.value.trim().toLocaleLowerCase("tr");
    grid.replaceChildren(...champList
      .filter((c) => !auto.s[key].includes(c.id) && (!term || c.name.toLocaleLowerCase("tr").includes(term)) && (!role || (c.positions || []).includes(role)))
      .map((c) => el("button", { class: "champ" + (other.includes(c.id) ? " sel" : ""), onclick: () => {
        auto.s[key] = [...auto.s[key], c.id];
        closeSheet();
        saveAuto();
      } }, el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))));
  };
  search.oninput = draw;
  openSheet("autochamp", key === "picks" ? "Seçilecek şampiyon" : "Yasaklanacak şampiyon",
    [search, roles, key === "bans" && auto.s.picks.length ? el("p", { class: "muted small" }, "Çerçeveli olanlar seçim listende.") : "", grid]);
  draw();
}

function openAutoSpellPicker(slot) {
  const cur = auto.s.spells[slot];
  openSheet("autospell", `${slot + 1}. büyü`, [
    el("div", { class: "spell-grid" }, ...auto.spells.map((s) =>
      el("button", { class: "spell-opt" + (s.id === cur ? " sel" : ""), onclick: () => {
        const next = auto.s.spells.length === 2 ? [...auto.s.spells] : [4, 14];
        const other = 1 - slot;
        if (next[other] === s.id) next[other] = next[slot];
        next[slot] = s.id;
        auto.s.spells = next;
        closeSheet();
        saveAuto();
      } }, img(s.icon, s.name), el("span", {}, s.name)))),
    el("button", { class: "ghost", onclick: () => { auto.s.spells = []; closeSheet(); saveAuto(); } }, "Büyülere dokunma"),
  ]);
}

function drawAuto() {
  const s = auto.s;
  const toggle = el("input", { type: "checkbox" });
  toggle.checked = s.enabled;
  toggle.onchange = () => { s.enabled = toggle.checked; saveAuto(); };
  const accept = el("input", { type: "checkbox" });
  accept.checked = s.autoAccept;
  accept.onchange = () => { s.autoAccept = accept.checked; saveAuto(); };

  const spellBy = (id) => auto.spells.find((x) => x.id === id);
  const runeSel = el("select", {},
    el("option", { value: "none" }, "Rünlere dokunma"),
    el("option", { value: "recommended" }, "Şampiyona önerilen rünler"),
    ...auto.data.pages.map((p) => el("option", { value: String(p.id) }, `Sayfa: ${p.name}`)));
  runeSel.value = s.runes;
  runeSel.onchange = () => { s.runes = runeSel.value; saveAuto(); };

  const scroll = $("#auto-body").scrollTop;
  $("#auto-body").replaceChildren(
    el("label", { class: "switch-row" + (s.enabled ? " on" : "") },
      el("div", {}, el("b", {}, "Otomatik mod"),
        el("span", { class: "muted small" }, s.enabled ? "Açık: aşağıdaki ayarlar kendiliğinden uygulanır." : "Kapalı: hiçbir şey kendiliğinden yapılmaz.")),
      el("span", { class: "switch" }, toggle, el("span"))),

    el("label", { class: "check" }, accept, "Maç bulununca otomatik kabul et"),

    el("div", { class: "auto-sec" },
      el("h4", {}, "Seçilecek şampiyonlar (öncelik sırasıyla)"),
      prefChips("picks"),
      el("p", { class: "muted small" }, "Gösterme aşamasında ilki gösterilir. Sıran gelince yasaklanmamış ve alınmamış ilk şampiyon kilitlenir.")),

    el("div", { class: "auto-sec" },
      el("h4", {}, "Yasaklanacak şampiyonlar (öncelik sırasıyla)"),
      prefChips("bans"),
      el("p", { class: "muted small" }, "Takım arkadaşının gösterdiği veya zaten yasaklanmış şampiyon atlanır.")),

    el("div", { class: "auto-sec" },
      el("h4", {}, "Sihirdar büyüleri"),
      el("div", { class: "auto-spells" },
        ...[0, 1].map((i) => {
          const sp = spellBy(s.spells[i]);
          return el("button", { class: "spell-slot", onclick: () => openAutoSpellPicker(i) }, ...(sp ? [img(sp.icon, sp.name)] : []));
        }),
        el("span", { class: "muted small" }, s.spells.length ? s.spells.map((id) => (spellBy(id) || {}).name).join(" + ") : "Büyülere dokunulmaz"))),

    el("div", { class: "auto-sec" },
      el("h4", {}, "Rünler (şampiyon kilitlenince)"),
      runeSel),

    el("div", { class: "auto-sec" },
      el("h4", {}, "Son işlemler"),
      auto.data.events.length
        ? el("div", { class: "auto-log" }, ...auto.data.events.slice(0, 12).map((e) => el("div", {}, el("time", {}, e.time), e.text)))
        : el("p", { class: "muted small" }, "Henüz bir işlem yapılmadı.")));
  $("#auto-body").scrollTop = scroll;
}

function renderAutoIndicator(st) {
  const a = st.autopilot || {};
  $("#auto-btn").classList.toggle("auto-on", !!a.enabled);
  const show = a.enabled && ["None", "Lobby", "Matchmaking", "ReadyCheck", "ChampSelect"].includes(st.phase);
  const banner = $("#auto-banner");
  banner.hidden = !show;
  if (show) {
    banner.replaceChildren("⚡ Otomatik mod açık", a.last ? el("span", {}, `· ${a.last.text}`) : "");
  }
  // Panel açıksa son işlemleri canlı tut
  if (auto.open && auto.data && a.last && (!auto.data.events[0] || auto.data.events[0].time !== a.last.time || auto.data.events[0].text !== a.last.text)) {
    api("/api/autopilot").then((d) => { auto.data = d; if (auto.open && !sheetKind) drawAuto(); }).catch(() => {});
  }
}

$("#auto-btn").onclick = () => (auto.open ? closeAuto() : openAuto());
$("#auto-banner").onclick = openAuto;
$("#auto-close").onclick = closeAuto;

// ---------------------------------------------------------------------------
// Arkadaşlar, davetler ve sohbet
// ---------------------------------------------------------------------------
const QUEUE_SHORT = { 420: "Dereceli Tek/Çift", 440: "Dereceli Esnek", 400: "Draft", 480: "Swiftplay", 490: "Hızlı oyun", 450: "ARAM", 2400: "ARAM: Mayhem", 1700: "Arena", 1750: "Arena", 3140: "Antrenman" };
const social = { open: false, tab: "friends", conv: null, friends: null, convs: null, busy: false, timer: null };
let prevUnread = null;
let seenInvites = new Set();

// Çevrimdışı arkadaşlarda simge -1 geliyor; o zaman baş harf gösterilir
const profileIcon = (id) => (id > 0 ? `/lol-game-data/assets/v1/profile-icons/${id}.jpg` : "");

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const now = new Date();
  const hm = d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString() ? hm : `${d.toLocaleDateString("tr-TR", { day: "2-digit", month: "2-digit" })} ${hm}`;
}

function ago(ms) {
  if (!ms) return "";
  const min = Math.floor((Date.now() - ms) / 60000);
  if (min < 60) return `${Math.max(1, min)} dk önce`;
  if (min < 1440) return `${Math.floor(min / 60)} sa önce`;
  return `${Math.floor(min / 1440)} g önce`;
}

function friendStatus(f) {
  if (f.availability === "offline") return { text: `Çevrimdışı${f.lastSeen ? " · " + ago(f.lastSeen) : ""}` };
  if (f.availability === "mobile") return { text: "Mobil" };
  if (f.product && f.product !== "league_of_legends") {
    const other = { riot_client: "Riot istemcisinde", valorant: "Valorant oynuyor", bacon: "Legends of Runeterra oynuyor", tft: "TFT oynuyor" }[f.product];
    return { text: other || "Başka bir Riot oyununda" };
  }
  if (f.status === "inGame") {
    const parts = ["Oyunda", QUEUE_SHORT[f.queueId] || "", champName[f.championId] || "", f.since ? `${Math.max(1, Math.floor((Date.now() - f.since) / 60000))} dk` : ""];
    return { text: parts.filter(Boolean).join(" · "), cls: "ingame" };
  }
  if (f.status === "championSelect") return { text: "Şampiyon seçiminde", cls: "ingame" };
  if (f.status === "inQueue") return { text: `Sırada${QUEUE_SHORT[f.queueId] ? " · " + QUEUE_SHORT[f.queueId] : ""}`, cls: "ingame" };
  if (f.statusMessage) return { text: f.statusMessage };
  return { text: f.availability === "away" ? "Uzakta" : "Çevrimiçi" };
}

function canInvite(f) {
  const st = lastState || {};
  return st.phase === "Lobby" && st.lobby && st.lobby.isLeader !== false &&
    ["chat", "away"].includes(f.availability) && (!f.product || f.product === "league_of_legends") &&
    !["inGame", "championSelect", "inQueue"].includes(f.status) && !!f.summonerId;
}

// Başlıktaki rozet, yeni mesaj uyarısı ve gelen davetler (her saniye)
function renderSocialSummary(s) {
  s = s || { unread: 0, invites: [] };
  const badge = $("#social-badge");
  badge.hidden = !s.unread;
  badge.textContent = s.unread > 99 ? "99+" : String(s.unread);
  $("#chats-badge").hidden = !s.unread;
  $("#chats-badge").textContent = badge.textContent;
  if (prevUnread !== null && s.unread > prevUnread && !(social.open && social.conv)) {
    if (navigator.vibrate) navigator.vibrate(120);
    toast("Yeni mesaj");
  }
  prevUnread = s.unread;
  if (social.open && social.tab === "chats" && !social.conv && s.unread !== social.lastUnread) loadSocial();
  social.lastUnread = s.unread;

  const ids = s.invites.map((i) => String(i.id));
  if (ids.some((id) => !seenInvites.has(id))) alertMatchFound();
  seenInvites = new Set(ids);
  $("#invites").replaceChildren(...s.invites.map((inv) =>
    el("div", { class: "req" },
      el("b", {}, `${inv.from || "Bir arkadaşın"} seni lobisine davet ediyor`),
      inv.queue ? el("span", { class: "muted small" }, inv.queue) : "",
      el("div", { class: "req-actions" },
        el("button", { class: "ghost danger", onclick: () => act("invite_answer", { invitationId: inv.id, op: "decline" }) }, "Reddet"),
        el("button", { class: "accept-sm", onclick: () => act("invite_answer", { invitationId: inv.id, op: "accept" }).then((r) => r.ok && toast("Lobiye katıldın")) }, "Kabul et")))));
}

function openSocial(tab, conv) {
  if (auto.open) closeAuto();
  $("#profile").hidden = true;
  setTab("social-btn");
  social.open = true;
  social.tab = tab || social.tab;
  social.conv = conv || null;
  lastMsgKey = "";
  delete $("#social-body").dataset.scrolled;
  $("#social-body").replaceChildren();
  $("#social").hidden = false;
  drawSocialFrame();
  loadSocial();
  clearInterval(social.timer);
  social.timer = setInterval(loadSocial, 2500);
}

function closeSocial() {
  setTab("tab-play");
  social.open = false;
  social.conv = null;
  clearInterval(social.timer);
  $("#social").hidden = true;
}

function drawSocialFrame() {
  const inConv = !!social.conv;
  $("#social-tabs").hidden = inConv;
  $("#chat-form").hidden = !inConv;
  $("#social-back").hidden = !inConv;
  $("#social-title").textContent = inConv ? social.conv.name : social.tab === "friends" ? "Arkadaşlar" : "Sohbetler";
  document.querySelectorAll("#social-tabs .tab").forEach((b) => b.classList.toggle("sel", b.dataset.tab === social.tab));
}

async function loadSocial() {
  if (!social.open || DEMO) return;
  // Önceki istek sürüyorsa bitince tekrar yükle (sohbet açılırken ilk yükleme kaçmasın)
  if (social.busy) { social.again = true; return; }
  social.busy = true;
  social.again = false;
  try {
    if (social.conv) {
      const msgs = await api(`/api/messages?id=${encodeURIComponent(social.conv.id)}`);
      if (social.conv) drawMessages(msgs);
    } else if (social.tab === "friends") {
      social.friends = await api("/api/friends");
      if (!social.conv && social.tab === "friends") drawFriends();
    } else {
      social.convs = await api("/api/conversations");
      if (!social.conv && social.tab === "chats") drawConversations();
    }
  } catch {}
  social.busy = false;
  if (social.again) loadSocial();
}

function avatar(iconId, name, availability) {
  return el("div", { class: "favatar" },
    profileIcon(iconId) ? img(profileIcon(iconId)) : el("span", { class: "ph" }, (name || "?").slice(0, 1).toUpperCase()),
    availability ? el("i", { class: availability }) : "");
}

function friendRow(f) {
  const st = friendStatus(f);
  return el("div", { class: "frow" + (f.availability === "offline" ? " off" : "") },
    avatar(f.icon, f.name, f.availability),
    el("div", { class: "finfo" },
      el("b", {}, f.name, f.tag ? el("span", { class: "muted" }, ` #${f.tag}`) : ""),
      el("span", { class: st.cls || "" }, st.text)),
    el("div", { class: "factions" },
      canInvite(f) ? el("button", { class: "primary", onclick: () => act("invite", { summonerId: f.summonerId }).then((r) => r.ok && toast(`${f.name} davet edildi`)) }, "Davet") : "",
      el("button", { onclick: () => openSocial("chats", { id: f.id, name: f.name, group: false }) }, "Mesaj")));
}

function drawFriends() {
  const list = social.friends || [];
  const online = list.filter((f) => f.availability !== "offline");
  const offline = list.filter((f) => f.availability === "offline");
  const body = $("#social-body");
  const scroll = body.scrollTop;
  body.replaceChildren(
    el("p", { class: "sgroup" }, `Çevrimiçi (${online.length})`),
    ...online.map(friendRow),
    el("p", { class: "sgroup" }, `Çevrimdışı (${offline.length})`),
    ...offline.map(friendRow));
  body.scrollTop = scroll;
}

function drawConversations() {
  const list = social.convs || [];
  const body = $("#social-body");
  if (!list.length) return body.replaceChildren(el("p", { class: "muted center" }, "Henüz sohbet yok. Arkadaşlar sekmesinden mesaj gönderebilirsin."));
  body.replaceChildren(...list.map((c) => {
    const last = c.last;
    const preview = !last ? "" : last.system ? "" : `${last.mine ? "Sen: " : ""}${last.body}`;
    return el("button", { class: "crow", onclick: () => openSocial("chats", { id: c.id, name: c.name, group: c.group }) },
      avatar(null, c.group ? "#" : c.name, null),
      el("div", { class: "finfo" },
        el("b", {}, c.name, c.tag ? el("span", { class: "muted" }, ` #${c.tag}`) : ""),
        el("span", {}, preview)),
      el("div", { class: "ctime" }, last ? fmtTime(last.time) : "", c.unread ? el("div", { class: "cunread" }, String(c.unread)) : ""));
  }));
}

let lastMsgKey = "";
function drawMessages(msgs) {
  const key = msgs.map((m) => m.id).join(",");
  if (key === lastMsgKey) return; // değişmediyse kaydırmayı bozma
  lastMsgKey = key;
  const body = $("#social-body");
  const atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 80;
  body.replaceChildren(el("div", { class: "msgs" },
    ...(msgs.length ? msgs : []).map((m) => m.system
      ? el("div", { class: "msg sys" }, m.body)
      : el("div", { class: "msg" + (m.mine ? " mine" : "") },
          social.conv && social.conv.group && !m.mine && m.from ? el("span", { class: "mfrom" }, m.from) : "",
          m.body,
          el("span", { class: "mtime" }, fmtTime(m.time)))),
    msgs.length ? "" : el("p", { class: "muted center" }, "Henüz mesaj yok. İlk mesajı sen yaz.")));
  if (atBottom || !body.dataset.scrolled) { body.scrollTop = body.scrollHeight; body.dataset.scrolled = "1"; }
}

$("#social-btn").onclick = () => (social.open ? closeSocial() : openSocial(social.tab));
$("#social-close").onclick = closeSocial;
$("#social-back").onclick = () => { social.conv = null; lastMsgKey = ""; delete $("#social-body").dataset.scrolled; drawSocialFrame(); $("#social-body").replaceChildren(); loadSocial(); };
document.querySelectorAll("#social-tabs .tab").forEach((b) => {
  b.onclick = () => { social.tab = b.dataset.tab; drawSocialFrame(); $("#social-body").replaceChildren(); loadSocial(); };
});
$("#chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const input = $("#chat-input");
  const body = input.value.trim();
  if (!body || !social.conv) return;
  input.value = "";
  const res = await act("send_message", { conversationId: social.conv.id, body, group: social.conv.group });
  if (!res.ok) { input.value = body; return; } // hata mesajı act() içinde gösterildi
  lastMsgKey = "";
  loadSocial();
};

// ---------------------------------------------------------------------------
// Kostüm ve renk seçimi (şampiyon kilitlendikten sonra)
// ---------------------------------------------------------------------------
let skinsData = null; // {skins: [{id, name, tile, chromas: [...]}], lockedCount}
let skinsKey = null;  // hangi şampiyonun kostümleri yüklü
let mySkinId = 0;

function renderSkinSection(cs) {
  if (!cs.skinSelectable) return;
  if (skinsKey !== cs.myChampionId) { skinsKey = cs.myChampionId; skinsData = null; loadSkins(); }
  if (mySkinId !== (cs.skinId || 0)) { mySkinId = cs.skinId || 0; skinViewKey = ""; }
  drawSkins();
}

async function loadSkins() {
  try {
    const tile = "/lol-game-data/assets/ASSETS/Characters/Ahri/Skins/Base/Images/ahri_splash_tile_0.jpg";
    skinsData = DEMO
      ? { lockedCount: 8, skins: [
          { id: 103000, name: "Ahri", tile, chromas: [] },
          { id: 103001, name: "Önizleme Kostümü", tile, chromas: [
            { id: 103101, name: "Önizleme (Yakut)", color: "#e5534b" }, { id: 103102, name: "Önizleme (Safir)", color: "#5b9cf0" }] },
        ] }
      : await api("/api/skins");
    skinViewKey = "";
    drawSkins();
  } catch {}
}

function findSkin(id) {
  for (const s of (skinsData && skinsData.skins) || []) {
    if (s.id === id) return { skin: s, chroma: null };
    const c = s.chromas.find((x) => x.id === id);
    if (c) return { skin: s, chroma: c };
  }
  return { skin: null, chroma: null };
}

// Kilitledikten sonra kostümler, şampiyon listesinin yerinde çizilir
let skinViewKey = "";
function drawSkins() {
  const box = $("#cs-skins");
  const key = `${mySkinId}|${skinsData ? skinsData.skins.length : -1}`;
  if (key === skinViewKey) return; // her saniye yeniden çizip görselleri titretme
  skinViewKey = key;
  if (!skinsData) return box.replaceChildren(el("h3", {}, "Kostümünü seç"), el("p", { class: "muted small" }, "Kostümler yükleniyor…"));
  const { skin: cur, chroma: curChroma } = findSkin(mySkinId);
  const champ = champName[skinsKey] || "";
  const children = [
    el("div", { style: "display:flex;align-items:baseline;justify-content:space-between;gap:8px" },
      el("h3", {}, "Kostümünü seç"), el("span", { class: "muted small" }, `${champ} · ${skinsData.skins.length} kostümün var`)),
    el("div", { class: "skin-grid" }, ...skinsData.skins.map((s) =>
      el("button", { class: "skin-opt" + (cur && cur.id === s.id ? " sel" : ""), onclick: () => chooseSkin(s.id) },
        s.tile ? img(s.tile, s.name) : el("span", { class: "skin-ph" }), el("span", {}, s.name)))),
  ];
  if (cur && cur.chromas.length) {
    children.push(el("span", { class: "label" }, `Renkler · ${cur.name}`),
      el("div", { class: "chroma-row" },
        el("button", { class: "chroma" + (!curChroma ? " sel" : ""), title: "Varsayılan", onclick: () => chooseSkin(cur.id) },
          el("span", { class: "chroma-dot base" })),
        ...cur.chromas.map((c) =>
          el("button", { class: "chroma" + (curChroma && curChroma.id === c.id ? " sel" : ""), title: c.name, onclick: () => chooseSkin(c.id) },
            el("span", { class: "chroma-dot", style: `background:${c.color}` })))),
      el("p", { class: "muted small" }, curChroma ? curChroma.name : "Varsayılan renk"));
  }
  if (skinsData.lockedCount) children.push(el("p", { class: "muted small" }, `Sahip olmadığın ${skinsData.lockedCount} kostüm gizlendi.`));
  const scroll = box.querySelector(".skin-grid") ? box.querySelector(".skin-grid").scrollTop : 0;
  box.replaceChildren(...children);
  if (box.querySelector(".skin-grid")) box.querySelector(".skin-grid").scrollTop = scroll;
}

async function chooseSkin(id) {
  const res = await act("skin", { skinId: id });
  if (!res.ok) return;
  mySkinId = id;
  skinViewKey = "";
  drawSkins();
}

// ---------------------------------------------------------------------------
// Lobi sohbeti: lobideyken ekranda doğrudan görünür
// ---------------------------------------------------------------------------
const lobbyChat = { id: null, room: null, busy: false, next: 0, key: "" };

async function loadLobbyChat(force) {
  if (DEMO) return drawLobbyMessages(DEMO_LOBBY_MSGS);
  // Lobi değiştiyse (ör. dereceli lobiden özel oyuna) eski sohbet odasını unut
  const room = (currentLobby && currentLobby.chatId) || "";
  if (room !== lobbyChat.room) {
    lobbyChat.room = room;
    lobbyChat.id = null;
    lobbyChat.key = "";
    lobbyChat.next = 0;
    delete $("#lobby-msgs").dataset.scrolled;
  }
  if (lobbyChat.busy || (!force && Date.now() < lobbyChat.next)) return;
  lobbyChat.busy = true;
  try {
    if (!lobbyChat.id) {
      const convs = await api("/api/conversations");
      // Önce lobinin kendi sohbet odasını ara, yoksa herhangi bir grup sohbeti
      const roomId = (currentLobby && currentLobby.chatId) || "";
      const g = (roomId && convs.find((c) => c.id.startsWith(roomId))) || convs.find((c) => c.group);
      lobbyChat.id = g ? g.id : null;
    }
    if (lobbyChat.id) drawLobbyMessages(await api(`/api/messages?id=${encodeURIComponent(lobbyChat.id)}`));
    else $("#lobby-msgs").replaceChildren(el("p", { class: "muted small center" }, "Lobi sohbeti henüz açılmadı."));
  } catch {}
  lobbyChat.busy = false;
  lobbyChat.next = Date.now() + 2500;
}

function drawLobbyMessages(msgs) {
  const key = msgs.map((m) => m.id).join(",");
  if (key === lobbyChat.key) return;
  lobbyChat.key = key;
  const box = $("#lobby-msgs");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  box.replaceChildren(...(msgs.length ? msgs.map((m) => m.system
    ? el("div", { class: "msg sys" }, m.body)
    : el("div", { class: "msg" + (m.mine ? " mine" : "") },
        !m.mine && m.from ? el("span", { class: "mfrom" }, m.from) : "",
        m.body,
        el("span", { class: "mtime" }, fmtTime(m.time))))
    : [el("p", { class: "muted small center" }, "Henüz mesaj yok.")]));
  if (atBottom || !box.dataset.scrolled) { box.scrollTop = box.scrollHeight; box.dataset.scrolled = "1"; }
}

const DEMO_LOBBY_MSGS = [
  { id: 1, system: true, body: "Gölge katıldı" },
  { id: 2, from: "Gölge", body: "selam, destek oynarım", time: new Date().toISOString() },
  { id: 3, mine: true, body: "süper, ben ortadayım", time: new Date().toISOString() },
];

$("#lobby-chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const input = $("#lobby-chat-input");
  const body = input.value.trim();
  if (!body) return;
  if (!lobbyChat.id) { lobbyChat.next = 0; await loadLobbyChat(true); }
  if (!lobbyChat.id) return toast("Lobi sohbeti bulunamadı");
  input.value = "";
  const res = await act("send_message", { conversationId: lobbyChat.id, body, group: true });
  if (!res.ok) { input.value = body; return; }
  lobbyChat.key = "";
  loadLobbyChat(true);
};
$("#btn-invite").onclick = () => openSocial("friends");

// ---------------------------------------------------------------------------
// Alt sekme çubuğu: Oyna / Sohbet / Otomatik / Profil
// ---------------------------------------------------------------------------
function setTab(name) {
  ["tab-play", "social-btn", "auto-btn", "tab-profile"].forEach((id) =>
    $(`#${id}`).classList.toggle("active", id === name));
}
function closeOverlays() {
  if (social.open) closeSocial();
  if (auto.open) closeAuto();
  $("#profile").hidden = true;
  setTab("tab-play");
}
$("#tab-play").onclick = closeOverlays;
$("#tab-profile").onclick = () => {
  if (!$("#profile").hidden) return closeOverlays();
  closeOverlays();
  $("#profile").hidden = false;
  setTab("tab-profile");
};
$("#profile-close").onclick = closeOverlays;

// ---------------------------------------------------------------------------
// Maç öncesi analiz
// ---------------------------------------------------------------------------
const TIER_TR = {
  IRON: "Demir", BRONZE: "Bronz", SILVER: "Gümüş", GOLD: "Altın", PLATINUM: "Platin",
  EMERALD: "Zümrüt", DIAMOND: "Elmas", MASTER: "Master", GRANDMASTER: "Grandmaster", CHALLENGER: "Challenger",
};
const TEST_GAME = url.searchParams.get("test"); // geçmiş bir maçla deneme: ?test=<maç numarası>
let analysisReady = false;
let analysisBusy = false;
let analysisNext = 0;

function resetAnalysis() {
  analysisReady = false;
  analysisNext = 0;
  gameWasLoaded = null;
}

// Yükleme ekranı → oyun başladı. Yükleme bitince telefon titrer ve ses çıkarır.
let gameWasLoaded = null;
function renderGameStatus(g) {
  const loaded = !!g.loaded;
  if (gameWasLoaded === false && loaded) { alertMatchFound(); toast("Oyun başladı!"); }
  gameWasLoaded = loaded;
  $("#game-status").classList.toggle("loaded", loaded);
  $("#game-status-text").textContent = loaded ? "Oyun başladı" : "Yükleme ekranı…";
  $("#game-time").textContent = loaded ? mmss(g.gameTime || 0) : "";
}

function rankText(r) {
  if (!r) return el("span", { class: "muted" }, "Derecesiz");
  return el("span", { class: `tier ${r.tier}` }, `${TIER_TR[r.tier] || r.tier} ${r.division || ""}`.trim() + (r.lp != null ? ` · ${r.lp} LP` : ""));
}

const pct = (w, n) => Math.round((w / n) * 100);
const wrClass = (w, n) => (n >= 5 ? (w / n >= 0.55 ? "wr-good" : w / n <= 0.45 ? "wr-bad" : "") : "");

function playerCard(p) {
  const name = p.bot ? `Bot${p.name ? " · " + p.name : ""}` : (p.name || "Oyuncu");
  const loadout = [];
  if (p.spellIcons && p.spellIcons.some(Boolean)) loadout.push(el("div", { class: "pc-mini" }, ...p.spellIcons.map((s) => img(s))));
  if (p.runes && p.runes.keystone) loadout.push(el("div", { class: "pc-mini round", title: p.runes.keystoneName || "" }, img(p.runes.keystone), img(p.runes.secondary)));
  const top = el("div", { class: "pc-top" },
    p.championId ? el("img", { src: icon(p.championId), alt: "" }) : el("span", { class: "ph" }),
    ...loadout,
    el("div", { class: "pc-id" },
      el("b", {}, p.isMe ? "Sen" : name, p.tag && !p.isMe ? el("span", { class: "tag" }, ` #${p.tag}`) : ""),
      el("span", { class: "small" }, p.bot ? el("span", { class: "muted" }, "Yapay zeka") : rankText(p.rank))),
    p.form
      ? el("div", { class: "pc-form" },
          el("b", { class: wrClass(p.form.wins, p.form.games) }, `%${pct(p.form.wins, p.form.games)}`),
          el("span", { class: "muted small" }, `${p.form.wins}G ${p.form.games - p.form.wins}M`),
          el("div", { class: "dots", title: "Son 10 maç (soldaki en yeni)" }, ...p.form.last.map((w) => el("i", { class: w ? "w" : "" }))))
      : "");

  const champName_ = champName[p.championId] || "Şampiyon";
  const parts = [];
  if (p.champ) {
    parts.push(el("b", {}, champName_), ` ${p.champ.games} maç `,
      el("span", { class: wrClass(p.champ.wins, p.champ.games) }, `%${pct(p.champ.wins, p.champ.games)}`),
      ` · KDA ${p.champ.kda}`);
  } else if (!p.bot) {
    parts.push(el("b", {}, champName_), " son maçlarda yok");
  }
  if (p.mastery) parts.push(` · Ustalık ${p.mastery.level} (${Math.round(p.mastery.points / 1000)}K)`);

  return el("div", { class: "pcard" + (p.isMe ? " me" : "") },
    top,
    parts.length ? el("div", { class: "pc-champ" }, ...parts) : "",
    p.tags && p.tags.length ? el("div", { class: "chips2" }, ...p.tags.map((t) => el("span", { class: `chip2 ${t.kind}` }, t.text))) : "");
}

function renderAnalysis(res) {
  const loading = res.status === "loading";
  $("#an-loading").hidden = !loading && res.status !== "nodata";
  $("#an-status").textContent =
    res.status === "nodata" ? "Oyuncu bilgisi alınamadı." : `Oyuncular analiz ediliyor… ${res.done || 0}/${res.total || 10}`;
  $("#an-bar").style.width = res.total ? `${(100 * (res.done || 0)) / res.total}%` : "0";
  if (res.status !== "ready" || !res.data) return;
  loadChampions();
  $("#an-teams").replaceChildren(...res.data.teams.map((t, i) => {
    const avg = t.avgRank ? `Ort. ${TIER_TR[t.avgRank.tier] || t.avgRank.tier} ${t.avgRank.division}`.trim() : "";
    const bans = t.bans && t.bans.length
      ? el("div", { class: "an-bans" }, el("span", { class: "muted small" }, "Yasaklar"), ...t.bans.map((id) => el("img", { src: icon(id), alt: champName[id] || "" })))
      : "";
    return el("div", { class: "an-team " + (i === 0 ? "mine" : "theirs") },
      el("div", { class: "an-team-head" }, el("h3", {}, i === 0 ? "Takımın" : "Rakip takım"), el("span", { class: "muted small" }, avg)),
      bans,
      ...t.players.map(playerCard));
  }));
}

async function loadAnalysis() {
  if (analysisBusy || Date.now() < analysisNext) return;
  analysisBusy = true;
  try {
    const res = await api("/api/analysis" + (TEST_GAME ? `?test=${encodeURIComponent(TEST_GAME)}` : ""));
    renderAnalysis(res);
    analysisReady = res.status === "ready";
    if (analysisReady) await loadChampions().then(() => renderAnalysis(res)); // şampiyon adları için
  } catch {}
  analysisBusy = false;
  // Hazır olunca da arada bir yenile: büyü/rün bilgisi oyun yüklenince gelir.
  analysisNext = Date.now() + (analysisReady ? 10000 : 1500);
  if (DEMO && !analysisReady) setTimeout(loadAnalysis, 1600); // önizlemede döngü yok
}

// ---------------------------------------------------------------------------
// Rün düzenleyici
// Kurallar: ana ağaçtan 1 ana rün + 3 satırdan birer rün; ikincil ağaçtan
// farklı satırlarda 2 rün; 3 satırdan birer istatistik parçası.
// ---------------------------------------------------------------------------
let tree = null;
let ed = null; // düzenleyici durumu

const styleById = (id) => tree.find((s) => s.id === id);
const rowsOf = (style, type) => style.slots.filter((s) => s.type === type);
const has = (row, id) => row.perks.some((p) => p.id === id);

function defaultTarget(pageId) {
  const editable = runes.pages.filter((p) => p.isEditable);
  if (pageId != null && editable.some((p) => p.id === pageId)) return pageId;
  const kumanda = editable.find((p) => p.name.startsWith("Kumanda"));
  if (kumanda) return kumanda.id;
  if (runes.canAdd) return "new";
  return null; // kullanıcı seçmeli: sormadan başka sayfanın üzerine yazmıyoruz
}

async function openEditor(src) {
  if (!runes) return toast("Rünler yükleniyor…");
  try { if (!tree) tree = await api("/api/rune-tree"); } catch { return toast("Rün ağacı yüklenemedi"); }
  const p = styleById(src.primaryStyleId) || tree[0];
  const subId = p.allowedSubStyles.includes(src.subStyleId) ? src.subStyleId : p.allowedSubStyles[0];
  const ids = src.perkIds || [];
  ed = {
    primary: p.id, sub: subId, ks: null, prim: [null, null, null], sec: [], shards: [null, null, null],
    name: src.name || "Kumanda", source: src.pageId ?? null, target: defaultTarget(src.pageId), info: null,
  };
  // Mevcut seçimi düzenleyiciye aktar
  if (has(rowsOf(p, "kKeyStone")[0], ids[0])) ed.ks = ids[0];
  rowsOf(p, "kMixedRegularSplashable").forEach((row, i) => { if (has(row, ids[1 + i])) ed.prim[i] = ids[1 + i]; });
  const s = styleById(subId);
  ids.slice(4, 6).forEach((id) => {
    const r = rowsOf(s, "kMixedRegularSplashable").findIndex((row) => has(row, id));
    if (r >= 0 && !ed.sec.some((x) => x.row === r)) ed.sec.push({ row: r, id });
  });
  rowsOf(p, "kStatMod").forEach((row, i) => { if (has(row, ids[6 + i])) ed.shards[i] = ids[6 + i]; });
  drawEditor();
}

function edPerkIds() {
  const sec = [...ed.sec].sort((a, b) => a.row - b.row).map((x) => x.id);
  return [ed.ks, ...ed.prim, ...sec, ...ed.shards];
}

function edValid() {
  return ed.ks && ed.prim.every(Boolean) && ed.sec.length === 2 && ed.shards.every(Boolean);
}

function perkButton(perk, selected, cls, onPick) {
  return el("button", {
    class: `ed-perk ${cls}` + (selected ? " sel" : ""),
    "aria-label": perk.name,
    onclick: () => { ed.info = perk; onPick(); drawEditor(); },
  }, img(perk.icon, perk.name));
}

function styleTabs(ids, current, onPick) {
  return el("div", { class: "ed-tabs" }, ...ids.map((id) => {
    const s = styleById(id);
    return el("button", { class: "ed-tab" + (id === current ? " sel" : ""), "aria-label": s.name, onclick: () => { onPick(id); drawEditor(); } },
      img(s.icon, s.name));
  }));
}

function drawEditor() {
  const body = $("#sheet-body");
  const scroll = body.scrollTop;
  const p = styleById(ed.primary);
  const s = styleById(ed.sub);

  // Ad ve hedef sayfa
  const nameInput = el("input", { value: ed.name, maxlength: "40", placeholder: "Sayfa adı" });
  nameInput.oninput = () => (ed.name = nameInput.value);
  const target = el("select");
  if (ed.target == null) target.append(el("option", { value: "" }, "Kaydedilecek sayfayı seç…"));
  if (runes.canAdd) target.append(el("option", { value: "new" }, "Yeni sayfa"));
  runes.pages.filter((pg) => pg.isEditable).forEach((pg) => target.append(el("option", { value: pg.id }, pg.name)));
  target.value = ed.target == null ? "" : String(ed.target);
  target.onchange = () => { ed.target = target.value === "new" ? "new" : target.value ? +target.value : null; drawEditor(); };
  const targetName = (runes.pages.find((pg) => pg.id === ed.target) || {}).name || "";
  // Uyarı sadece kullanıcının kendi sayfasının üzerine yazılacaksa (Kumanda sayfası hariç)
  const overwriting = ed.target != null && ed.target !== "new" && ed.target !== ed.source && !targetName.startsWith("Kumanda");

  const children = [
    nameInput,
    el("label", { class: "check" }, "Kaydet:", target),
    overwriting ? el("p", { class: "ed-warn" }, `"${targetName}" sayfasındaki eski rünler silinecek.`) : "",

    el("h4", {}, `Ana ağaç — ${p.name}`),
    styleTabs(tree.map((x) => x.id), ed.primary, (id) => {
      if (id === ed.primary) return;
      ed.primary = id; ed.ks = null; ed.prim = [null, null, null];
      const np = styleById(id);
      if (!np.allowedSubStyles.includes(ed.sub)) { ed.sub = np.allowedSubStyles[0]; ed.sec = []; }
    }),
    el("div", {},
      ...rowsOf(p, "kKeyStone").map((row) => el("div", { class: "ed-row" },
        ...row.perks.map((pk) => perkButton(pk, ed.ks === pk.id, "key", () => (ed.ks = pk.id))))),
      ...rowsOf(p, "kMixedRegularSplashable").map((row, i) => el("div", { class: "ed-row" },
        ...row.perks.map((pk) => perkButton(pk, ed.prim[i] === pk.id, "", () => (ed.prim[i] = pk.id)))))),

    el("h4", {}, `İkincil ağaç — ${s.name} (2 seç)`),
    styleTabs(p.allowedSubStyles, ed.sub, (id) => { if (id !== ed.sub) { ed.sub = id; ed.sec = []; } }),
    el("div", {},
      ...rowsOf(s, "kMixedRegularSplashable").map((row, r) => el("div", { class: "ed-row" },
        ...row.perks.map((pk) => perkButton(pk, ed.sec.some((x) => x.id === pk.id), "", () => {
          const same = ed.sec.find((x) => x.row === r);
          if (same) same.id = pk.id;           // aynı satırda değiştir
          else {
            ed.sec.push({ row: r, id: pk.id });
            if (ed.sec.length > 2) ed.sec.shift(); // en eski seçimi bırak
          }
        }))))),

    el("h4", {}, "İstatistik parçaları"),
    el("div", {},
      ...rowsOf(p, "kStatMod").map((row, i) => el("div", { class: "ed-row" },
        ...row.perks.map((pk) => perkButton(pk, ed.shards[i] === pk.id, "shard", () => (ed.shards[i] = pk.id)))))),

    el("div", { class: "ed-info" }, ...(ed.info
      ? [el("b", {}, ed.info.name), ed.info.desc]
      : ["Bir rüne dokunarak seç. Açıklaması burada görünür."])),
    el("div", { class: "ed-save" },
      el("button", { class: "primary big", disabled: "", id: "ed-save-btn", onclick: saveEditor },
        ed.target == null ? "Önce kaydedilecek sayfayı seç" : "Kaydet ve kullan")),
  ];
  openSheet("editor", "Rün sayfası düzenle", children);
  $("#ed-save-btn").disabled = !(edValid() && ed.target != null);
  $("#sheet-body").scrollTop = scroll;
}

async function saveEditor() {
  if (!edValid() || ed.target == null) return;
  const res = await act("save_page", {
    pageId: ed.target, name: ed.name,
    primaryStyleId: ed.primary, subStyleId: ed.sub, selectedPerkIds: edPerkIds(),
  });
  if (!res.ok) return;
  toast("Rün sayfası kaydedildi");
  closeSheet();
  loadRunes();
}

$("#spell1").onclick = () => openSpellPicker(0);
$("#spell2").onclick = () => openSpellPicker(1);
$("#rune-btn").onclick = openRunes;
$("#sheet-close").onclick = closeSheet;
$("#sheet-bg").onclick = closeSheet;

// ---------------------------------------------------------------------------
// Düğmeler
// ---------------------------------------------------------------------------
$("#btn-search").onclick = () => act(currentLobby && currentLobby.isCustom ? "start_custom" : "search_start");
$("#btn-change-mode").onclick = () => { pickingMode = true; poll(); };
$("#btn-back-lobby").onclick = () => { pickingMode = false; poll(); };
$("#btn-leave").onclick = () => act("leave_lobby");
$("#btn-cancel").onclick = () => act("search_cancel");
$("#btn-accept").onclick = () => act("accept");
$("#btn-decline").onclick = () => act("decline");
$("#btn-again").onclick = () => act("play_again");
$("#btn-lock").onclick = () => {
  if (csActionId != null && csSelected) act("lock", { actionId: csActionId, championId: csSelected });
};
$("#cs-search").oninput = drawGrid;
function setRoleFilter(role) {
  csRole = role;
  document.querySelectorAll("#cs-roles button").forEach((x) => x.classList.toggle("sel", x.dataset.role === role));
}
document.querySelectorAll("#cs-roles button").forEach((b) => {
  b.onclick = () => { setRoleFilter(b.dataset.role); drawGrid(); };
});
// İstemcideki gibi yasak hakkını boş geçmek (-1 = yasak yok)
$("#btn-skip-ban").onclick = () => {
  if (csActionId != null && csType === "ban") act("lock", { actionId: csActionId, championId: -1 });
};

// ---------------------------------------------------------------------------
// Rol seçim paneli: simge + rol adı
// ---------------------------------------------------------------------------
let lobbyPos = { p1: "UNSELECTED", p2: "UNSELECTED" };
const ROLE_ORDER = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY", "FILL"];

function openRolePicker(slot) {
  const cur = slot === 1 ? lobbyPos.p1 : lobbyPos.p2;
  const other = slot === 1 ? lobbyPos.p2 : lobbyPos.p1;
  const roles = slot === 2 ? ROLE_ORDER.filter((r) => r !== "FILL") : ROLE_ORDER; // ikinci rolde "Farketmez" yok
  openSheet("role", `${slot}. rol`, [
    el("div", { class: "role-list" }, ...roles.map((r) =>
      el("button", { class: "role-opt" + (r === cur ? " sel" : ""), onclick: () => chooseRole(slot, r) },
        el("span", { class: "ri" }, roleIcon(r)),
        el("span", { class: "rn" }, POS_LABEL[r]),
        r === other ? el("span", { class: "tag" }, slot === 1 ? "2. rolün" : "1. rolün") : ""))),
  ]);
}

function chooseRole(slot, role) {
  let { p1, p2 } = lobbyPos;
  if (slot === 1) {
    if (role === p2) p2 = p1; // 2. roldeki rolü seçtiyse yer değiştir
    p1 = role;
  } else {
    if (role === p1) p1 = p2;
    p2 = role;
  }
  if (p1 === "FILL") p2 = "UNSELECTED";
  lobbyPos = { p1, p2 };
  closeSheet();
  act("positions", { first: p1, second: p2 });
}
$("#pos1-btn").onclick = () => openRolePicker(1);
$("#pos2-btn").onclick = () => openRolePicker(2);

// ---------------------------------------------------------------------------
// Davet paneli: önce çevrimiçi arkadaşlar, sonra son oynananlar
// ---------------------------------------------------------------------------
const invited = new Set(); // bu lobide davet edilenler (düğmeyi "Davet edildi" yap)

async function openInvitePanel() {
  openSheet("invite", "Davet et", [el("p", { class: "muted" }, "Yükleniyor…")]);
  let friends = [], recent = [];
  try {
    [friends, recent] = await Promise.all([api("/api/friends"), api("/api/recent-players"), loadChampions()]);
  } catch { if (sheetKind === "invite") openSheet("invite", "Davet et", [el("p", { class: "muted" }, "Liste yüklenemedi.")]); return; }
  if (sheetKind !== "invite") return; // panel bu arada kapatıldı
  const inLobby = new Set(((currentLobby && currentLobby.members) || []).map((m) => m.name));
  const online = friends.filter((f) => f.availability !== "offline" && !inLobby.has(f.name));

  const inviteBtn = (id, name, enabled) => {
    const done = invited.has(String(id));
    const b = el("button", { class: done ? "" : "primary", disabled: done || !enabled ? "" : null }, done ? "Davet edildi" : "Davet");
    b.onclick = async () => {
      b.disabled = true;
      const res = await act("invite", { summonerId: id });
      if (res.ok) { invited.add(String(id)); b.textContent = "Davet edildi"; b.className = ""; toast(`${name} davet edildi`); }
      else b.disabled = false;
    };
    return b;
  };

  openSheet("invite", "Davet et", [
    el("h4", {}, `Çevrimiçi arkadaşlar · ${online.length}`),
    ...(online.length ? online.map((f) => {
      const st = friendStatus(f);
      return el("div", { class: "frow" },
        avatar(f.icon, f.name, f.availability),
        el("div", { class: "finfo" }, el("b", {}, f.name, f.tag ? el("span", { class: "muted" }, ` #${f.tag}`) : ""), el("span", { class: st.cls || "" }, st.text)),
        el("div", { class: "factions" }, inviteBtn(f.summonerId, f.name, canInviteStatus(f))));
    }) : [el("p", { class: "muted small" }, "Şu an çevrimiçi arkadaşın yok.")]),
    el("h4", {}, "Son oynadıkların"),
    ...(recent.length ? recent.map((r) =>
      el("div", { class: "frow" },
        el("div", { class: "favatar" }, r.championId ? el("img", { src: icon(r.championId), alt: "" }) : el("span", { class: "ph" }, (r.name || "?").slice(0, 1))),
        el("div", { class: "finfo" },
          el("b", {}, r.name, r.tag ? el("span", { class: "muted" }, ` #${r.tag}`) : ""),
          el("span", {}, `${champName[r.championId] ? champName[r.championId] + " · " : ""}${r.time ? ago(new Date(r.time).getTime()) : ""}`)),
        el("div", { class: "factions" }, inviteBtn(r.summonerId, r.name, true)))
    ) : [el("p", { class: "muted small" }, "Son maç bilgisi yok.")]),
  ]);
}

// ---------------------------------------------------------------------------
// Özel oyun botları: ekle, zorluk/şampiyon değiştir, çıkar (sadece lobi lideri)
// ---------------------------------------------------------------------------
let botList = null; // eklenebilir bot şampiyonları
let botDifficulty = "RSINTERMEDIATE";

async function loadBots() {
  if (!botList) {
    try { botList = await api("/api/bots"); } catch { botList = null; }
  }
  await loadChampions();
  return botList || [];
}

// Bot rolü: 5 koridor (botlarda "Farketmez" yok); "" = istemci seçsin
const BOT_ROLES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"];
let botRole = "";
function botRoleRow(current, onPick) {
  return el("div", { class: "botrole-row" }, ...BOT_ROLES.map((r) =>
    el("button", { class: "botrole-opt" + (r === current ? " sel" : ""), "aria-label": POS_LABEL[r], title: POS_LABEL[r], onclick: () => onPick(r) },
      roleIcon(r), el("span", {}, POS_SHORT[r]))));
}

function difficultyRow(current, onPick) {
  return el("div", { class: "diff-row" }, ...Object.entries(DIFF_TR).map(([k, label]) =>
    el("button", { class: "diff-opt" + (k === current ? " sel" : ""), onclick: () => onPick(k) }, label)));
}

// Boş yere dokununca: oyuncu mu bot mu?
function openSlotPanel(team) {
  openSheet("slot", team === "200" ? "Kırmızı takıma ekle" : "Mavi takıma ekle", [
    el("div", { class: "role-list" },
      el("button", { class: "role-opt", onclick: openInvitePanel }, el("span", { class: "rn" }, "Oyuncu davet et"), el("span", { class: "tag" }, "›")),
      el("button", { class: "role-opt", onclick: () => openBotPicker({ team }) }, el("span", { class: "rn" }, "Bot ekle"), el("span", { class: "tag" }, "›"))),
  ]);
}

// Bot şampiyonu seçici: yeni bot ekler ya da var olan botun şampiyonunu değiştirir
async function openBotPicker({ team, bot }) {
  openSheet("botpick", bot ? "Bot şampiyonu" : "Bot ekle", [el("p", { class: "muted" }, "Yükleniyor…")]);
  const bots = await loadBots();
  if (sheetKind !== "botpick") return;
  if (!bot) botDifficulty = botDifficulty || "RSINTERMEDIATE";
  const ids = new Set(bots.map((b) => b.id));
  const search = el("input", { type: "search", placeholder: "Şampiyon ara…", autocomplete: "off" });
  const grid = el("div", { class: "grid" });
  const diffBox = el("div");
  const drawDiff = () => diffBox.replaceChildren(difficultyRow(bot ? bot.difficulty : botDifficulty, (d) => {
    if (bot) bot.difficulty = d; else botDifficulty = d;
    drawDiff();
  }));
  // Yeni bot eklerken rol de seçilebilir (şampiyon değiştirirken mevcut rol korunur)
  const roleBox = el("div");
  const drawRole = () => roleBox.replaceChildren(botRoleRow(botRole, (r) => { botRole = botRole === r ? "" : r; drawRole(); }));
  const draw = () => {
    const term = search.value.trim().toLocaleLowerCase("tr");
    grid.replaceChildren(...champList.filter((c) => ids.has(c.id) && (!term || c.name.toLocaleLowerCase("tr").includes(term)))
      .map((c) => el("button", { class: "champ" + (bot && bot.champion === c.id ? " sel" : ""), onclick: async () => {
        closeSheet();
        const res = bot
          ? await act("bot_update", { botUuid: bot.botUuid, internalName: bot.internalName, team: bot.team, championId: c.id, difficulty: bot.difficulty, position: bot.botPosition })
          : await act("bot_add", { team, championId: c.id, difficulty: botDifficulty, position: botRole });
        if (res.ok) toast(bot ? "Bot güncellendi" : `${c.name} botu eklendi`);
      } }, el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))));
  };
  search.oninput = draw;
  drawDiff();
  drawRole();
  openSheet("botpick", bot ? "Bot şampiyonu" : "Bot ekle", [
    el("h4", {}, "Zorluk"), diffBox,
    ...(bot ? [] : [el("h4", {}, "Rol (isteğe bağlı)"), roleBox]),
    search, grid]);
  draw();
}

// Var olan bot: zorluk, şampiyon, çıkar
function openBotPanel(m) {
  const b = { ...m, team: String(m.team || "100") };
  openSheet("bot", `Bot · ${m.name}`, [
    el("h4", {}, "Zorluk"),
    difficultyRow(m.difficulty, async (d) => {
      if (d === m.difficulty) return;
      closeSheet();
      const res = await act("bot_update", { botUuid: b.botUuid, internalName: b.internalName, team: b.team, championId: b.champion, difficulty: d, position: b.botPosition });
      if (res.ok) toast(`Zorluk: ${DIFF_TR[d]}`);
    }),
    el("h4", {}, "Rol"),
    botRoleRow(m.botPosition, async (r) => {
      if (r === m.botPosition) return;
      closeSheet();
      const res = await act("bot_update", { botUuid: b.botUuid, internalName: b.internalName, team: b.team, championId: b.champion, difficulty: b.difficulty, position: r });
      if (res.ok) toast(`Rol: ${POS_LABEL[r]}`);
    }),
    el("button", { class: "outline-btn", style: "height:46px", onclick: () => openBotPicker({ bot: b }) }, "Şampiyonu değiştir"),
    el("button", { class: "outline-btn copper", style: "height:46px", onclick: async () => {
      closeSheet();
      const res = await act("bot_remove", { botUuid: b.botUuid, internalName: b.internalName, team: b.team });
      if (res.ok) toast("Bot çıkarıldı");
    } }, "Botu çıkar"),
  ]);
}

// Arkadaş lobiye davet edilebilir mi (oyunda/sırada değilse)
function canInviteStatus(f) {
  return ["chat", "away"].includes(f.availability) && (!f.product || f.product === "league_of_legends") &&
    !["inGame", "championSelect", "inQueue"].includes(f.status) && !!f.summonerId;
}
$("#btn-invite").onclick = openInvitePanel;


$("#key-save").onclick = () => {
  KEY = $("#key-input").value.trim();
  storage.set("kumanda_key", KEY);
  needKey = false;
  queuesLoaded = false;
  champList = [];
  poll();
};

// ---------------------------------------------------------------------------
// Ana döngü
// ---------------------------------------------------------------------------
let polling = false;
let pollTimer;

async function poll() {
  clearTimeout(pollTimer);
  if (DEMO) { render(demoState(DEMO)); return; }
  if (!KEY) needKey = true;
  if (needKey) {
    $("#key-error").textContent = KEY ? "Kod hatalı, tekrar deneyin." : "";
    $("#dot").classList.remove("on");
    show("v-key");
    return;
  }
  if (!polling) {
    polling = true;
    try {
      render(await api("/api/state"));
    } catch (e) {
      if (needKey) { polling = false; return poll(); }
      $("#dot").classList.remove("on");
      $("#offline-title").textContent = "Sunucuya ulaşılamıyor";
      $("#offline-text").textContent = "Mac'te server.py çalışıyor mu? Telefon ve Mac aynı Wi-Fi'da mı?";
      show("v-offline");
    }
    polling = false;
  }
  pollTimer = setTimeout(poll, 1000);
}

// Sayfa arka plandan dönünce hemen güncelle.
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

// ---------------------------------------------------------------------------
// Tasarım önizlemesi (?demo=home|lobby|queue|ready|champ|game|end)
// Gerçek istemciye hiçbir komut göndermez.
// ---------------------------------------------------------------------------
function demoState(kind) {
  const base = { connected: true, summoner: { name: "Önizleme", tag: "EUW" } };
  const lobby = { queueId: 420, queueName: "Ranked Solo/Duo", showPositions: true, pos1: "MIDDLE", pos2: "TOP", isLeader: true, maxTeam: 5, members: [
    { name: "Önizleme", isLeader: true, isMe: true, icon: 29, pos1: "MIDDLE", pos2: "TOP" },
    { name: "Arkadaş", isLeader: false, icon: 4568, pos1: "UTILITY", pos2: "BOTTOM" },
    { name: "Yeni gelen", isLeader: false, pos1: "", pos2: "" },
    { name: "Esnek", isLeader: false, icon: 1, pos1: "FILL", pos2: "UNSELECTED" }] };
  if (kind === "custom") return { ...base, phase: "Lobby", lobby: {
    queueId: 3100, queueName: "Sihirdar Vadisi — özel oyun", isCustom: true, showPositions: false, isLeader: true, maxTeam: 5,
    members: [
      { name: "Önizleme", isLeader: true, isMe: true, icon: 29, team: 100 },
      { name: "Lux", bot: true, champion: 99, team: 100, difficulty: "RSINTERMEDIATE", botUuid: "a", botPosition: "UTILITY" },
      { name: "Udyr", bot: true, champion: 77, team: 100, difficulty: "RSBEGINNER", botUuid: "b" },
      { name: "Arkadaş", icon: 4568, team: 200 }, { name: "Karthus", bot: true, champion: 30, team: 200, difficulty: "RSINTRO", botUuid: "c" },
    ] } };
  if (kind === "home") {
    renderQueues([
      { id: 420, name: "Ranked Solo/Duo", group: "Dereceli" }, { id: 440, name: "Ranked Flex", group: "Dereceli" },
      { id: 400, name: "Draft Pick", group: "Normal" }, { id: 450, name: "ARAM", group: "ARAM" },
      { custom: "practice", name: "Antrenman aracı", group: "Özel oyun ve antrenman" },
    ]);
    return { ...base, phase: "None" };
  }
  if (kind === "lobby") return { ...base, phase: "Lobby", lobby };
  if (kind === "queue") return { ...base, phase: "Matchmaking", lobby, search: { timeInQueue: 83, estimate: 140 } };
  if (kind === "ready") return { ...base, phase: "ReadyCheck", lobby, readyCheck: { response: "None", timer: 3 } };
  if (kind === "skin") return {
    ...base, phase: "ChampSelect", champSelect: {
      myAction: null, allowed: null, side: "red", queueName: "Ranked Solo/Duo",
      myTeam: [{ championId: 266, locked: true, position: "TOP", name: "Oyuncu1" }, { championId: 103, locked: true, position: "MIDDLE", isMe: true }],
      theirTeam: [{ championId: 86, locked: true, position: "" }, { championId: 0 }],
      bansMine: [157, 238, 555, 64, 22], bansTheirs: [1, 12, 32], timerPhase: "FINALIZATION", timeLeft: 41,
      myChampionId: 103, myPosition: "MIDDLE", spells: [4, 14], skinSelectable: true, skinId: 103101,
    },
  };
  if (kind === "plan") return {
    ...base, phase: "ChampSelect", champSelect: {
      myAction: { id: 7, type: "pick", championId: 0, intent: true },
      allowed: [1, 103, 266, 84, 12, 32, 34, 22, 136, 268],
      myTeam: [{ championId: 0, position: "", isMe: true, spells: [4, 14] }, { championId: 0, name: "Bot", spells: [4, 7] }],
      theirTeam: [{ championId: 86, locked: true }, { championId: 0 }],
      bans: [], timerPhase: "PLANNING", timeLeft: 28, myChampionId: 0, myPosition: "", spells: [4, 14],
    },
  };
  if (kind === "champ") return {
    ...base, phase: "ChampSelect", champSelect: {
      myAction: { id: 1, type: "pick", championId: 0 },
      allowed: [1, 103, 266, 84, 12, 32, 34, 22, 136, 268, 432, 53, 63, 201, 51, 164, 69, 31, 42, 122, 131, 119, 36, 245, 60, 28, 81, 9, 114, 105],
      myTeam: [
        { championId: 266, locked: true, position: "TOP", name: "Oyuncu1", spells: [4, 12],
          swaps: { position: { id: 1, state: "AVAILABLE" }, order: { id: 1, state: "AVAILABLE" } } },
        { championId: 64, locked: true, position: "JUNGLE", name: "", spells: [4, 11],
          swaps: { position: { id: 2, state: "SENT" } } },
        { championId: 103, locked: false, position: "MIDDLE", isMe: true, acting: "pick", spells: [4, 14] },
        { championId: 222, locked: false, position: "BOTTOM", name: "Oyuncu4", spells: [4, 7],
          swaps: { position: { id: 4, state: "RECEIVED" }, trade: { id: 4, state: "INVALID" } } },
        { championId: 0, locked: false, position: "UTILITY", name: "", spells: [4, 3] },
      ],
      theirTeam: [
        { championId: 86 }, { championId: 0, acting: "pick" }, { championId: 134 }, { championId: 0 }, { championId: 0 },
      ],
      bans: [157, 238, 555], timerPhase: "BAN_PICK", timeLeft: 24,
      myChampionId: 103, myPosition: "MIDDLE", spells: [4, 14], skinSelectable: true, skinId: 103101,
    },
  };
  if (kind === "game") return { ...base, phase: "InProgress", game: { loaded: false } };
  if (kind === "end") return { ...base, phase: "EndOfGame" };
  return { connected: false };
}

poll();
