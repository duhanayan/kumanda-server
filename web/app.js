// LoL Kumanda - telefon arayüzü
// Her saniye sunucudan durumu alır ve hangi ekranın gösterileceğine karar verir.

const $ = (s) => document.querySelector(s);

// Metinler web/i18n/<dil>.js dosyalarında; t(anahtar, parametreler) etkin dildeki metni verir.
const LANG = I18N.lang; // BCP 47 (ör. "tr-TR"): tarih biçimi ve alfabetik sıralama için
const LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"];
const posShort = (p) => (LANES.includes(p) ? t(`role.${p}`) : "");                       // "Üst"
const posLabel = (p) => (LANES.includes(p) || p === "FILL" ? t(`role.${p}`) : "");        // + "Farketmez"
const timerPhase = (ph) => (I18N.has(`phase.${ph}`) ? t(`phase.${ph}`) : ph || "");
const lower = (x) => String(x || "").toLocaleLowerCase(LANG);

// Sunucunun dilden bağımsız kodları → etkin dildeki metin; tanınmayan kodda sunucunun (Türkçe) metni
function codeText(prefix, code, params, fallback) {
  return code && I18N.has(prefix + code) ? t(prefix + code, params || {}) : fallback;
}
const groupName = (q) => codeText("group.", q.groupCode, null, q.group);
const queueTitle = (name, code, params) => codeText("queueName.", code, params, name || "");

// ---------------------------------------------------------------------------
// Erişim kodu: ilk açılışta adresten (?k=...) alınır ve telefonda saklanır.
// ---------------------------------------------------------------------------
const storage = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  remove(k) { try { localStorage.removeItem(k); } catch {} },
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
    // Dil: sunucu mod adlarını bu dilde verir (istemci başka dilde olsa da)
    headers: { "X-Key": KEY || "", "Content-Type": "application/json", "X-Kumanda-Lang": I18N.locale },
  });
  if (r.status === 401) {
    needKey = true;
    throw new Error("401");
  }
  return r.json();
}

// Hata metni: önce sunucunun kendi kodu (res.code), sonra istemcinin (LCU) hata kodları
// (error.<KOD>), en son gelen mesajın kendisi.
function errorText(res) {
  const { message: msg, status, code } = res || {};
  if (code && I18N.has(`serverError.${code}`)) return t(`serverError.${code}`, res.params || {});
  if (!msg) return t("error.client", { status });
  if (I18N.has(`error.${msg}`)) {
    // Kısıtlama varsa sebebini de ekle
    const r = msg === "GATEKEEPER_RESTRICTED" && currentLobby && (currentLobby.restrictions || [])[0];
    return r ? t("error.restricted", { reason: restrictionText(r) }) : t(`error.${msg}`);
  }
  return msg;
}

async function act(type, extra = {}, { silent = false } = {}) {
  if (DEMO) { toast(t("common.preview", { type })); return { ok: true }; }
  try {
    const res = await api("/api/action", { method: "POST", body: JSON.stringify({ type, ...extra }) });
    if (!res.ok && !silent) toast(errorText(res));
    poll();
    return res;
  } catch {
    toast(t("common.connectionError"));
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
  // Davet ve otomatik mod şeritleri yalnız mod seçimi ve lobide görünür (style.css)
  document.body.dataset.view = id;
}

// İstemci kapalı (server=false) veya sunucuya ulaşılamıyor (server=true)
// [block]: {kind: "busy" | "kicked", device}: başka bir telefon bağlı ya da bağlantı bilgisayardan kesildi.
function showOffline(server, block = null) {
  const iconBox = $("#offline-icon");
  const kind = block ? block.kind : String(server);
  if (iconBox.dataset.kind !== kind) {
    iconBox.dataset.kind = kind;
    iconBox.replaceChildren(svgIcon(server ? "wifiOff" : "play", 44));
  }
  const device = (block && block.device) || "?";
  $("#offline-title").textContent = block ? t(block.kind === "kicked" ? "offline.kickedTitle" : "offline.busyTitle")
    : server ? t("offline.serverTitle") : t("offline.clientTitle");
  $("#offline-text").textContent = block ? (block.kind === "kicked" ? t("offline.kickedText") : t("offline.busyText", { device }))
    : server ? t("offline.serverText") : t("offline.clientText");
  $("#offline-host").textContent = location.host;
  $("#offline-host").hidden = !server || !!block;
  $("#offline-retry").hidden = !server || !!block;
  const waiting = !!accessReq;
  $("#offline-hint").hidden = !block || (block.kind === "kicked" && !waiting);
  $("#offline-hint").textContent = waiting ? t("offline.requestWaiting") : block ? t("offline.takeoverHint", { device }) : "";
  $("#offline-code").hidden = !block || !waiting || !accessReq.code;
  $("#offline-code").textContent = waiting ? accessReq.code : "";
  $("#offline-request").hidden = !block || waiting;
  if (!block) stopAccessRequest();
  show("v-offline");
}

// Başka telefon bağlıyken / bağlantı kesilince bilgisayardan izin isteği (QR'sız eşleşmeyle aynı onay penceresi).
// Onaylanınca sunucu bu cihazı bağlı telefon yapar; bir sonraki sorgu normal ekrana döner.
let accessReq = null;
let accessTimer = null;
function stopAccessRequest() {
  clearTimeout(accessTimer);
  accessReq = null;
}
async function requestAccess() {
  try {
    const r = await fetch("/api/pair-request", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Key": KEY || "" },
      body: JSON.stringify({ device: browserDeviceName() }),
    });
    const res = await r.json();
    if (!r.ok || !res.id) { toast(errorText(res)); return; }
    accessReq = { id: res.id, code: res.code };
    poll();
    const check = async () => {
      if (!accessReq) return;
      try {
        const st = await (await fetch(`/api/pair-request?id=${encodeURIComponent(accessReq.id)}`)).json();
        if (st.status === "pending") { accessTimer = setTimeout(check, 1000); return; }
        if (st.status === "approved" && st.key) { KEY = st.key; storage.set("kumanda_key", KEY); }
        stopAccessRequest();
        poll();
      } catch { accessTimer = setTimeout(check, 2000); }
    };
    accessTimer = setTimeout(check, 1000);
  } catch { toast(t("profile.noConnection")); }
}
function browserDeviceName() {
  const ua = navigator.userAgent;
  for (const [needle, label] of [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android"]]) {
    if (ua.includes(needle)) return label;
  }
  return "Web";
}

// Sorgular arasında yerelde akan sayaçlar (maç bulundu, şampiyon seçimi, oyun saati).
// Sunucudan yeni değer gelince sıfırlanır; arada saniyede bir ilerler.
const clocks = {};
function syncClock(name, value) {
  const c = clocks[name];
  if (!c || c.value !== value) clocks[name] = { value, at: Date.now() };
}
function clockValue(name, dir, maxDrift = Infinity) {
  const c = clocks[name];
  if (!c) return 0;
  const ticks = Math.min(Math.floor((Date.now() - c.at) / 1000), maxDrift);
  return Math.max(0, c.value + dir * ticks);
}
function drawReadyClock() {
  const left = clockValue("ready", -1);
  $("#r-timer").textContent = String(left);
  $("#r-ring").setAttribute("stroke-dasharray", `${(578 * left) / 12} 578`);
}
function drawCsClock() {
  $("#cs-timer").textContent = String(clockValue("cs", -1));
  drawCsTimebar();
}
// Başlığın alt çizgisi: aşamanın kalan süresiyle ortaya doğru kısalır (CSS geçişi saniyeler arasını doldurur).
// Toplam süre sunucudan (`timeTotal`); eski sunucuda süre yukarı sıçradığında yeni toplam sayılır.
let csTotal = 0;
function syncCsTimebar(cs) {
  const left = Math.max(0, cs.timeLeft || 0);
  const prev = clocks.cs ? clockValue("cs", -1) : 0;
  if (cs.timeTotal > 0) csTotal = cs.timeTotal;
  else if (left > prev + 1 || !csTotal) csTotal = left;
}
function drawCsTimebar() {
  const c = clocks.cs;
  const remain = c ? Math.max(0, c.value - (Date.now() - c.at) / 1000) : 0;
  // Bir saniye sonraki boya doğru aksın; bir sonraki çizimde yeniden hedeflenir.
  const f = csTotal > 0 ? Math.min(1, Math.max(0, remain - 1) / csTotal) : 0;
  $("#cs-timebar").style.transform = `scaleX(${f})`;
}
function drawGameClock() {
  const g = clocks.gameMode;
  if (!g) return;
  $("#game-time").textContent = mmss(clockValue("game", 1, g.loaded ? 5 : 30));
}
setInterval(() => {
  if (!$("#v-ready").hidden) drawReadyClock();
  if (!$("#v-champ").hidden) drawCsClock();
  if (!$("#v-game").hidden) drawGameClock();
}, 1000);

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3000);
}

// Ceza süresi: saatten kısaysa m:ss, uzunsa s:dd:ss, günden uzunsa "1 g 3 sa"
function penaltyTime(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec >= 86400) return t("penalty.daysHours", { days: Math.floor(sec / 86400), hours: Math.floor((sec % 86400) / 3600) });
  if (sec >= 3600) return `${Math.floor(sec / 3600)}:${mmss(sec % 3600).padStart(5, "0")}`;
  return mmss(sec);
}

// Sıra cezaları (sunucunun penalty alanı) → satırlar, en önemlisi önce
function penaltyLines(p) {
  if (!p) return [];
  const out = [];
  if (p.ban) out.push(p.ban.permanent ? t("penalty.banPermanent") : t("penalty.ban", { time: penaltyTime(p.ban.seconds) }));
  const lo = p.queueLockout;
  if (lo && lo.seconds > 0) {
    out.push(lo.mine || !lo.name ? t("penalty.lockoutMine", { time: penaltyTime(lo.seconds) })
      : t("penalty.lockoutOther", { name: lo.name, time: penaltyTime(lo.seconds) }));
  }
  const lp = p.lowPriority;
  if (lp && lp.seconds > 0) {
    out.push(lp.mine || !(lp.names || []).length ? t("penalty.lowPriorityMine", { time: penaltyTime(lp.seconds) })
      : t("penalty.lowPriorityOther", { names: lp.names.join(", "), time: penaltyTime(lp.seconds) }));
  }
  const games = (p.rankedRestriction || {}).games || 0;
  if (games > 0) out.push(t("penalty.ranked", { n: games }));
  if ((p.warnings || []).length) out.push(t("penalty.warning"));
  return out;
}

function renderPenalty(p) {
  const lines = penaltyLines(p);
  for (const id of ["#home-penalty", "#lobby-penalty"]) {
    const box = $(id);
    box.hidden = !lines.length;
    box.replaceChildren(...lines.map((line) => el("span", {}, line)));
  }
}

// Sıra yasağı veya hesap yasağı varken sıraya girilemez
const penaltyBlocksQueue = (p) => !!p && (!!p.ban || ((p.queueLockout || {}).seconds || 0) > 0);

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

// İstek sürerken düğmeyi kilitle (çift dokunma iki istek göndermesin): devre dışı, aria-busy,
// yanında küçük döner gösterge. Birden çok düğme verilebilir (Kabul / Reddet birlikte).
const isBusy = (b) => !!b && b.classList.contains("busy");
function busy(btns, promise) {
  const list = (Array.isArray(btns) ? btns : [btns]).filter(Boolean);
  list.forEach((b) => { b.disabled = true; b.setAttribute("aria-busy", "true"); b.classList.add("busy"); });
  return Promise.resolve(promise).finally(() => list.forEach((b) => {
    b.classList.remove("busy");
    b.removeAttribute("aria-busy");
    b.disabled = false; // asıl durumu (ör. kısıtlama) bir sonraki çizim yeniden belirler
  }));
}

// Yükleniyor göstergesi ve "yüklenemedi + Tekrar dene" kutusu
const spinner = () => el("div", { class: "spinner", role: "status", "aria-label": t("common.loading") });
function failBox(text, retry) {
  return el("div", { class: "state-msg" }, el("p", { class: "muted" }, text),
    retry ? el("button", { class: "outline-btn", onclick: retry }, t("common.retry")) : "");
}

// Aramada aksan ve büyük/küçük harf farkı yok sayılır (uygulamadaki foldForSearch gibi)
const fold = (x) => lower(x).normalize("NFD").replace(/\p{M}/gu, "");

// Kendi çizimimiz küçük simgeler (sabit metin, kullanıcı verisi yok)
const ICON_SVG = {
  swap: '<path d="M7 4 3 8l4 4M3 8h14M17 20l4-4-4-4M21 16H7"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
  play: '<path d="m14.5 3 6.5 6.5-11 11L3.5 14z"/><path d="m5 19 4-4"/>',
  wifiOff: '<path d="M2 8.5a15 15 0 0 1 20 0M5 12a10 10 0 0 1 14 0M8.5 15.5a5 5 0 0 1 7 0"/><path d="M12 19.5h.01"/><path d="M3 3l18 18"/>',
  expand: '<path d="m6 9 6 6 6-6"/>',
  spark: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>',
  // Oyun modları (uygulamadaki KIcons ile aynı çizimler)
  trophy: '<path d="M8 4h8v5a4 4 0 0 1-8 0z"/><path d="M8 6H5a3 3 0 0 0 3 4M16 6h3a3 3 0 0 1-3 4"/><path d="M12 13v4M8.5 20h7M10 17h4"/>',
  group: '<circle cx="9" cy="8" r="3"/><path d="M3.5 19a5.5 5.5 0 0 1 11 0"/><circle cx="17" cy="9" r="2.5"/><path d="M15.5 14.2A4.5 4.5 0 0 1 21 18.5"/>',
  swords: '<path d="M14.5 17.5 3 6V3h3l11.5 11.5"/><path d="M13 19l6-6M16 16l4 4M19 21l2-2"/><path d="M9.5 17.5 21 6V3h-3L6.5 14.5"/><path d="M11 19l-6-6M8 16l-4 4M5 21l-2-2"/>',
  snowflake: '<path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9"/><path d="M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5"/>',
  flame: '<path d="M12 21a6 6 0 0 0 6-6c0-4-3-6-4-10-2 2-3 4-3 6-1-1-1.5-2-1.5-3C7 10 6 12.5 6 15a6 6 0 0 0 6 6z"/>',
  arena: '<ellipse cx="12" cy="9" rx="8" ry="3.5"/><path d="M4 9v6c0 1.9 3.6 3.5 8 3.5s8-1.6 8-3.5V9"/>',
  star: '<path d="M12 3l2.6 5.6 6 .7-4.5 4.1 1.2 6L12 16.4 6.7 19.4l1.2-6L3.4 9.3l6-.7z"/>',
  robot: '<rect x="5" y="8" width="14" height="11" rx="2"/><path d="M12 8V4M9 13h.01M15 13h.01M9.5 16.5h5"/>',
  map: '<path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2z"/><path d="M9 4v14M15 6v14"/>',
  target: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4"/><path d="M12 12h.01"/>',
  // Teamfight Tactics: altıgen tahta üzerinde taş
  hex: '<path d="M12 2.5 20.5 7.3v9.4L12 21.5 3.5 16.7V7.3z"/><path d="M12 8.2a2 2 0 1 1 0 .01M9.5 15.5h5l-1-4.5h-3z"/>',
};

// Mod kartının simgesi: bilinen kuyruklar kimliğe göre, diğerleri gruba göre (uygulamadaki KIcons.mode).
const MODE_ICON_BY_ID = { 420: "trophy", 440: "group", 480: "bolt", 490: "bolt", 450: "snowflake", 2400: "flame", 1700: "arena", 1710: "arena", 1750: "arena" };
const MODE_ICON_BY_GROUP = { ranked: "trophy", normal: "swords", aram: "snowflake", tft: "hex", bots: "robot", custom: "map" };
function modeIcon(q) {
  if (q.custom) return q.custom === "practice" ? "target" : "map";
  return MODE_ICON_BY_ID[q.id] || MODE_ICON_BY_GROUP[q.groupCode] || "star";
}
function svgIcon(name, size = 16) {
  const s = el("span", { style: "display:flex", "aria-hidden": "true" });
  s.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICON_SVG[name]}</svg>`;
  return s;
}

// Yalnız titreşim (değişim isteği, lobi daveti): ses maç bulundu ve oyun başladı anlarına kalır
function vibrateOnly() {
  if (navigator.vibrate) navigator.vibrate([120, 80, 120]);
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
    champList.sort((a, b) => a.name.localeCompare(b.name, LANG));
    champList.forEach((c) => (champName[c.id] = c.name));
    if (csActionId != null) drawGrid();
    if (lastState) render(lastState); // takım satırlarına şampiyon adlarını yaz
  } catch {}
}

let queuesLoading = false;
async function loadQueues() {
  if (queuesLoaded || queuesLoading) return;
  queuesLoading = true;
  try {
    const qs = await api("/api/queues");
    if (qs.length) renderQueues(qs);
  } catch {
    if (needKey) return;
    // Modlar yüklenemedi: her saniye yeniden denemek yerine kullanıcı "Tekrar dene"ye basar
    queuesLoaded = true;
    $("#queues").replaceChildren(failBox(t("home.modesLoadFailed"), () => {
      queuesLoaded = false;
      $("#queues").replaceChildren(spinner());
      loadQueues();
    }));
  } finally {
    queuesLoading = false;
  }
}

// Modları gruplar halinde çizer (Dereceli, Normal, ARAM, …, Özel oyun ve antrenman).
function renderQueues(qs) {
  const groups = new Map();
  for (const q of qs) {
    const g = groupName(q);
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(q);
  }
  $("#queues").replaceChildren(...[...groups].map(([name, items]) =>
    el("div", { class: "group" },
      el("h3", {}, name),
      el("div", { class: "mode-grid" }, ...items.map((q) =>
        el("button", { class: "mode-tile", onclick: (e) => chooseMode(q, e.currentTarget) },
          el("span", { class: "mode-ic" }, svgIcon(modeIcon(q), 20)), el("span", { class: "mode-name" }, queueTitle(q.name, q.nameCode)))
      )))
  ));
  queuesLoaded = true;
}

function chooseMode(q, btn) {
  // Seçim türü olan özel modda (Sihirdar Vadisi) önce tür sorulur
  if (q.custom && (q.pickTypes || []).length) {
    return openPickTypeSheet(q.pickTypes, null, "", (pick) => {
      pickingMode = false;
      busy(btn, act("create_custom", { preset: q.custom, pickType: pick }));
    });
  }
  pickingMode = false;
  busy(btn, q.custom ? act("create_custom", { preset: q.custom }) : act("create_lobby", { queueId: q.id }));
}

// Özel oyunda seçim türü: blind | draft | allRandom | tournament
const pickTypeName = (code) => t(`pick.${["draft", "allRandom", "tournament"].includes(code) ? code : "blind"}`);

function openPickTypeSheet(types, current, note, onPick) {
  openSheet("picktype", t("pick.title"), [
    note ? el("p", { class: "muted small" }, note) : "",
    el("div", { class: "opt-list" }, ...types.map((v) =>
      el("button", { class: "opt" + (v === current ? " sel" : ""), onclick: () => { closeSheet(); if (v !== current) onPick(v); } },
        el("span", {}, pickTypeName(v))))),
  ]);
}

// Lobide seçim türünü değiştir: istemci kurulu lobide değiştirmediği için sunucu lobiyi
// aynı mod ve botlarla yeniden açar; başka oyuncu varsa panel onların çıkacağını söyler
function changePickType(lb) {
  const others = (lb.members || []).some((m) => !m.bot && !m.isMe);
  openPickTypeSheet(lb.pickTypes, lb.pickType, t(others ? "pick.recreatePlayersNote" : "pick.recreateNote"), async (pick) => {
    const btn = $("#pick-type-btn");
    btn.disabled = true;
    const res = await act("change_pick_type", { pickType: pick });
    btn.disabled = false;
    if (res.ok && res.botsMissing > 0) toast(t("pick.botsMissing", { count: res.botsMissing }));
  });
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
  if (st.locale) I18N.noteClientLocale(st.locale);
  $("#dot").classList.toggle("on", !!st.connected);
  $("#conn-text").textContent = st.connected ? t("profile.connected") : t("profile.notFound");
  document.body.classList.toggle("focus", !!st.connected && st.phase === "ReadyCheck");
  renderProfileInfo(st);

  if (!st.connected) {
    showOffline(false);
    $("#who").textContent = "";
    lastPhase = null;
    return;
  }

  renderSocialSummary(st.social);
  renderAutoIndicator(st);
  renderPenalty(st.penalty);
  const s = st.summoner || {};
  $("#who").textContent = s.name ? `${s.name}${s.tag ? " #" + s.tag : ""}` : "";
  drawProfileAvatar(s);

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
    case "Matchmaking":
      // Ayrı sıra ekranı yok: lobi kalır, "Sıraya gir" düğmesi arama durumuna dönüşür.
      renderLobby(st.lobby, st.search || {});
      show("v-lobby");
      break;
    case "ReadyCheck": {
      const rc = st.readyCheck || {};
      syncClock("ready", Math.max(0, 12 - (rc.timer || 0)));
      drawReadyClock();
      $("#ready-mode").textContent = st.lobby ? lobbyTitle(st.lobby) : t("ready.matchFound");
      const answered = rc.response && rc.response !== "None";
      const status = $("#r-status");
      status.textContent =
        rc.response === "Accepted" ? t("ready.accepted") :
        rc.response === "Declined" ? t("ready.declined") : "";
      status.classList.toggle("accepted", rc.response === "Accepted");
      status.classList.toggle("declined", rc.response === "Declined");
      // Yanıt verildiyse veya istek sürüyorsa ikisi de kilitli
      const pending = isBusy($("#btn-accept")) || isBusy($("#btn-decline"));
      $("#btn-accept").disabled = answered || pending;
      $("#btn-decline").disabled = answered || pending;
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
      $("#other-phase").textContent = t("other.phase", { phase });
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
function roleIcon(pos, size) {
  const s = el("span", { style: "display:flex" });
  s.innerHTML = ROLE_SVG[pos] || ""; // sabit, kendi yazdığımız SVG
  const svg = s.firstElementChild;
  if (svg && size) { svg.setAttribute("width", size); svg.setAttribute("height", size); }
  return s;
}

// İstemcinin lobi kısıtlama kodları → anlaşılır metin (restriction.<kod>)
const restrictionText = (r) => (I18N.has(`restriction.${r.code}`) ? t(`restriction.${r.code}`) : t("restriction.unknown", { code: r.code }));

const diffLabel = (d) => (I18N.has(`difficulty.${d}`) ? t(`difficulty.${d}`) : t("common.bot"));
const BOT_DIFFICULTIES = ["RSINTRO", "RSBEGINNER", "RSINTERMEDIATE"];
const lobbyTitle = (lb) => queueTitle(lb.queueName, lb.queueNameCode, lb.queueNameParams);
const canManageBots = (lb) => lb && lb.isCustom && lb.isLeader;

// Lobi üye kartı: profil simgesi (botta şampiyon), isim, iki rol; boşsa kesik çerçeve
function memberCard(m, lb, team) {
  // Boş yer: davet paneli; özel oyunda lider isen "davet et / bot ekle" seçimi
  if (!m) {
    const bots = canManageBots(lb);
    return el("button", { class: "mcard empty", "aria-label": bots ? t("lobby.emptySlotBots") : t("lobby.emptySlot"),
      onclick: () => (bots ? openSlotPanel(team) : openInvitePanel()) },
      el("span", { class: "mav" }, "+"), el("span", { class: "mname" }, bots ? t("lobby.add") : t("lobby.invite")));
  }
  if (m.bot) {
    const manage = canManageBots(lb);
    return el(manage ? "button" : "div", { class: "mcard bot", title: `${botName(m)} · ${diffLabel(m.difficulty)}`,
      onclick: manage ? () => openBotPanel(m) : null },
      el("span", { class: "mav" }, m.champion ? el("img", { src: icon(m.champion), alt: "" }) : "B"),
      el("span", { class: "mname" }, botName(m)),
      el("span", { class: "mroles muted" },
        BOT_ROLES.includes(m.botPosition) ? el("span", { class: "r1", title: posLabel(m.botPosition) }, roleIcon(m.botPosition)) : "",
        el("span", { class: "mdiff" }, diffLabel(m.difficulty))));
  }
  const pic = m.bot
    ? (m.champion ? el("img", { src: icon(m.champion), alt: "" }) : "B")
    : (profileIcon(m.icon) ? img(profileIcon(m.icon)) : (m.name || "?").slice(0, 2));
  const roles = [m.pos1, m.pos2].filter((p) => p && p !== "UNSELECTED");
  const roleLine = m.bot
    ? el("span", { class: "mroles muted" }, t("common.bot"))
    : roles.length
      ? el("span", { class: "mroles" }, ...roles.map((p, i) => el("span", { class: i === 0 ? "r1" : "r2", title: posLabel(p) || p }, roleIcon(p))))
      : el("span", { class: "mroles muted" }, lb.showPositions ? t("lobby.noRole") : "");
  // Bu oyuncu bir kısıtlamadan etkileniyorsa kartı kırmızı işaretle
  const warn = (lb.restrictions || []).some((r) => (r.puuids || []).includes(m.puuid));
  return el("div", { class: "mcard" + (m.isMe ? " me" : "") + (warn ? " warn" : ""), title: `${m.name || ""}${roles.length ? " · " + roles.map((p) => posLabel(p) || p).join(" / ") : ""}` },
    el("span", { class: "mav" }, pic, m.isLeader ? el("i", { class: "crown", title: t("lobby.leader") }) : ""),
    el("span", { class: "mname" }, m.isMe ? t("common.you") : (m.name || t("common.player"))),
    roleLine);
}

function renderLobby(lb, search) {
  if (!lb) return;
  currentLobby = lb;
  $("#lobby-queue").textContent = lobbyTitle(lb);
  $("#btn-search").textContent = lb.isCustom ? t("lobby.startGame") : t("lobby.findMatch");
  // Sıra aranırken: arama düğmesi görünür, mod değiştirilemez
  $("#btn-search").hidden = !!search;
  $("#btn-searching").hidden = !search;
  if (search) {
    $("#q-time").textContent = mmss(Math.round(search.timeInQueue || 0));
    $("#q-est").textContent = search.estimate ? t("queue.estimate", { time: mmss(search.estimate) }) : "";
    $("#btn-searching").setAttribute("aria-label", `${t("queue.inQueue")} ${$("#q-time").textContent}. ${t("queue.leave")}`);
  }
  $("#btn-change-mode").hidden = !lb.isLeader || !!search;

  // Üyeler yan yana kartlarda: profil simgesi, isim, iki rol. Normal lobi 5'li tek satır,
  // özel oyun iki takım için 5'li iki satır.
  const members = lb.members.map((m) => (typeof m === "string" ? { name: m } : m));
  // TFT lobisi 8 kişiye kadar (Double Up / dereceli daha az): 4'lü satırlar
  const tftSize = lb.tft ? Math.max(1, Math.min(lb.maxSize || 8, 8)) : 0;
  const perRow = tftSize || Math.min(lb.maxTeam || 5, 5);
  const fill = (list) => [...list.slice(0, perRow), ...Array(Math.max(0, perRow - list.length)).fill(null)];
  if (lb.isCustom && members.some((m) => m.team)) {
    const blue = members.filter((m) => m.team === 100);
    const red = members.filter((m) => m.team === 200);
    $("#lobby-count").textContent = t("lobby.playersCount", { n: members.length, max: perRow * 2 });
    $("#lobby-members").replaceChildren(
      el("span", { class: "mrow-label blue" }, t("lobby.blueTeam", { n: blue.length, max: perRow })),
      el("div", { class: "mrow" }, ...fill(blue).map((m) => memberCard(m, lb, "100"))),
      el("span", { class: "mrow-label red" }, t("lobby.redTeam", { n: red.length, max: perRow })),
      el("div", { class: "mrow" }, ...fill(red).map((m) => memberCard(m, lb, "200"))));
  } else {
    $("#lobby-count").textContent = t("lobby.teamCount", { n: members.length, max: perRow });
    const cards = fill(members).map((m) => memberCard(m, lb));
    const rows = [];
    const width = tftSize > 5 ? 4 : perRow;
    for (let i = 0; i < cards.length; i += width) rows.push(el("div", { class: "mrow" + (tftSize > 5 ? " four" : "") }, ...cards.slice(i, i + width)));
    $("#lobby-members").replaceChildren(...rows);
  }

  const pt = $("#pick-type");
  pt.hidden = !(lb.isCustom && lb.pickType);
  if (!pt.hidden) {
    const can = lb.isLeader && (lb.pickTypes || []).length > 1 && !(lastState && lastState.search);
    $("#pick-type-name").textContent = pickTypeName(lb.pickType);
    $("#pick-type-chev").style.visibility = can ? "" : "hidden";
    $("#pick-type-btn").disabled = !can;
    $("#pick-type-btn").onclick = () => changePickType(lb);
  }

  renderSlots(lb);
  const box = $("#positions");
  box.hidden = !lb.showPositions;
  // Rol düğmeleri (açılır liste yerine simgeli panel açar)
  lobbyPos = { p1: lb.pos1 || "UNSELECTED", p2: lb.pos2 || "UNSELECTED" };
  $("#pos2-btn").disabled = lobbyPos.p1 === "FILL";
  [["1", lobbyPos.p1], ["2", lobbyPos.p2]].forEach(([n, v]) => {
    $(`#pos${n}-icon`).replaceChildren(roleIcon(v));
    $(`#pos${n}-name`).textContent = posLabel(v) || t("common.select");
  });
  loadLobbyChat();

  // Rol zorunluluğu sadece sıralı modlarda; özel oyunda rol seçilebilir ama başlatmak için şart değil
  const needsRoles = lb.showPositions && !lb.isCustom &&
    (lobbyPos.p1 === "UNSELECTED" || (lobbyPos.p1 !== "FILL" && lobbyPos.p2 === "UNSELECTED"));
  // Swiftplay: iki slotun da rolü ve şampiyonu seçilmeden istemci sıraya sokmaz
  const needsSlots = !!lb.quickPlay && !slotsComplete(lb);
  // İstemcinin kısıtlamaları (aynı birincil rol, ceza, takım boyutu…): varsa sıraya girilemez
  const restrictions = lb.restrictions || [];
  $("#btn-search").disabled = isBusy($("#btn-search")) || !lb.isLeader || needsRoles || needsSlots || restrictions.length > 0 ||
    penaltyBlocksQueue((lastState || {}).penalty);
  // Sıra aranırken alt not gizli (uygulamadaki gibi)
  $("#lobby-note").textContent = search ? "" :
    restrictions.length ? restrictions.map(restrictionText).join(" ") :
    !lb.isLeader ? (lb.isCustom ? t("lobby.onlyOwnerStart") : t("lobby.onlyLeaderQueue")) :
    needsRoles ? t("lobby.pickRolesFirst") : needsSlots ? t("lobby.slotsIncomplete") : "";
  $("#lobby-note").classList.toggle("warn", !search && restrictions.length > 0);
}

// --- Şampiyon seçimi ---
let csActionId = null;   // şu an sıramız olan eylemin numarası
let csType = null;       // "pick" veya "ban"
let csSelected = 0;      // seçili şampiyon
let csAllowedKey = "";   // seçilebilir listesi değişti mi?
let csAllowed = [];
let csBanned = new Set();

// Takım arkadaşı satırı (sol sütun): rol, şampiyon, ad ve durum; altında değişim düğmeleri
// Takım arkadaşının iki büyüsü: resmin yanında üst üste 16 px (rakipte hiç gösterilmez).
// Bu modda olmayan / bilinmeyen büyü boş kutu.
function spellPair(ids) {
  if (!ids || !ids.some((id) => id > 0)) return "";
  const pair = [0, 1].map((i) => spellById(ids[i]));
  return el("div", { class: "tspells", role: "img", "aria-label": pair.filter(Boolean).map((sp) => sp.name).join(", ") },
    ...pair.map((sp) => el("span", {}, ...(sp ? [img(sp.icon)] : []))));
}

// Rol etiketi: küçük rol simgesi + rol adı (rakip sütunda simge en dışta, CSS ile)
function roleLabel(pos) {
  const name = posShort(pos);
  return el("span", { class: "rl" }, ...(name ? [roleIcon(pos, 11), el("span", { class: "rl-n" }, name)] : []));
}

// Şampiyonsuz satırın resim kutusu: rol biliniyorsa soluk rol simgesi; rakipte rol yoksa "?"
function picPlaceholder(pos, enemy) {
  if (LANES.includes(pos)) return el("span", { class: "ph-role" }, roleIcon(pos, 18));
  return enemy ? "?" : "";
}

function teamRow(p) {
  const pic = el("div", { class: "pic" + (p.championId && !p.locked ? " hover" : "") },
    p.championId ? el("img", { src: icon(p.championId), alt: "" }) : picPlaceholder(p.position, false));
  const champ = p.championId ? (champName[p.championId] || "") : "-";
  const who = p.isMe ? t("common.you") : (p.name || (p.bot ? t("common.bot") : t("cs.teammate")));
  const status =
    p.acting === "ban" ? t("cs.banning") :
    p.acting === "pick" ? t("cs.picking") :
    p.championId && !p.locked ? t("cs.hovering") : "";
  return el("div", { class: "trow" + (p.isMe ? " me" : "") + (p.acting ? " acting" : "") + (p.locked ? " locked" : "") },
    pic,
    spellPair(p.spells),
    el("div", { class: "tinfo" },
      roleLabel(p.position),
      el("span", { class: "ch" }, champ),
      el("span", { class: "st" + (status && (p.isMe || p.acting) ? " act" : "") }, status ? `${who} · ${status}` : who)),
    swapButtons(p));
}

// ---------------------------------------------------------------------------
// Rol / seçim sırası / şampiyon değişimi
// ---------------------------------------------------------------------------
const SWAP_KINDS = ["position", "order", "trade"];
let seenRequests = new Set();

function swap(kind, id, op) {
  return act("swap", { kind, id, op }).then((r) => {
    if (r.ok) toast(t(`swap.done.${op}`));
    return r;
  });
}

// Takım arkadaşının adı gizliyse rolüyle anılır ("Orta oyuncusu")
const teammateName = (p) => p.name || (p.bot ? t("common.bot") : null) || (posShort(p.position) ? t("swap.rolePlayer", { role: posShort(p.position) }) : t("cs.yourTeammate"));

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
    "aria-label": sent ? t("swap.requested") : t("swap.request"),
    title: sent ? t("swap.requested") : t("swap.request"),
    onclick: () => openSwapMenu(p),
  }, svgIcon("swap", 15));
}

// Değişim menüsü: "Değişim · {ad}"; her seçenek tek satır (⇄, seçenek, sağda "İste" / "İstendi · İptal")
function openSwapMenu(p) {
  const items = swapOptions(p).map(({ kind, sw }) => {
    const sent = sw.state === "SENT";
    const name = t(`swap.${kind}.title`);
    return el("button", {
      class: "swap-opt" + (sent ? " sent" : ""),
      "aria-label": sent ? t("swap.sentLabel", { option: name }) : name,
      onclick: () => { closeSheet(); swap(kind, sw.id, sent ? "cancel" : "request"); },
    }, svgIcon("swap", 16), el("b", {}, name), el("span", { class: "ask" }, sent ? t("swap.sentCancel") : t("swap.ask")));
  });
  openSheet("swap", t("swap.sheetTitle", { name: teammateName(p) }), [el("div", { class: "swap-list" }, ...items)]);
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
  if (ids.some((id) => !seenRequests.has(id))) vibrateOnly();
  seenRequests = new Set(ids);

  $("#cs-requests").replaceChildren(...reqs.map(({ p, kind, sw }) => {
    const who = teammateName(p);
    const detail =
      kind === "position" ? t("swap.position.detail", { from: posShort(me.position) || "?", to: posShort(p.position) || "?" }) :
      kind === "trade" ? t("swap.trade.detail", { mine: champName[me.championId] || t("swap.yourChampion"), theirs: champName[p.championId] || t("swap.theirChampion") }) :
      t("swap.order.detail");
    return el("div", { class: "req compact" },
      el("div", { class: "req-text" },
        el("b", {}, t(`swap.${kind}.incoming`, { name: who })),
        el("span", { class: "muted small" }, detail)),
      el("div", { class: "req-btns" },
        el("button", { class: "ghost danger", onclick: () => swap(kind, sw.id, "decline") }, t("common.decline")),
        el("button", { class: "accept-sm", onclick: () => swap(kind, sw.id, "accept") }, t("common.acceptShort"))));
  }));
}

// Rakibin adı: istemci gösteriyorsa gerçek adı (gizli adlar hiç gelmez), bot ise "Bot",
// yoksa theirTeam sırasına göre "Rakip 1", "Rakip 2"…
const enemyName = (p, i) => p.name || (p.bot ? t("common.bot") : t("cs.enemyN", { n: i + 1 }));

// Rakip satırı (sağ sütun, aynalanmış): sadece kilitlenen şampiyonlar görünür
function enemySlot(p, i) {
  const pic = el("div", { class: "pic" + (p.championId && !p.locked ? " hover" : "") },
    p.championId ? el("img", { src: icon(p.championId), alt: "" }) : picPlaceholder(p.position, true));
  const status = p.acting === "ban" ? t("cs.banning") : p.acting === "pick" ? t("cs.picking") : p.championId ? (p.locked ? t("cs.lockedStatus") : t("cs.hovering")) : t("cs.waiting");
  return el("div", { class: "trow" + (p.acting ? " acting" : "") },
    pic,
    el("div", { class: "tinfo" },
      roleLabel(p.position),
      el("span", { class: "ch" }, p.championId ? (champName[p.championId] || "") : "-"),
      el("span", { class: "st" + (p.acting ? " act" : "") }, `${enemyName(p, i)} · ${status}`)));
}

// Yasaklar: her taraf için 5 slot, boşlar kesik çerçeve
function banRow(ids) {
  return Array.from({ length: 5 }, (_, i) => ids[i]
    ? el("span", { class: "ban", title: champName[ids[i]] || "" }, el("img", { src: icon(ids[i]), alt: champName[ids[i]] || "" }))
    : el("span", { class: "ban empty" }));
}

const SIDE_SVG = {
  blue: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" opacity="0.4"/><path d="M3 21h8v-8H3z" fill="currentColor"/></svg>',
  red: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" opacity="0.4"/><path d="M13 3h8v8h-8z" fill="currentColor"/></svg>',
};

// Başlıktaki aşama: yasak/seçim sürerken hangisi olduğu, sıra bendeyse açıkça "… sırası sende"
function csPhaseText(cs) {
  if (cs.timerPhase !== "BAN_PICK") return timerPhase(cs.timerPhase);
  const a = cs.myAction;
  if (a && !a.intent) return t(a.type === "ban" ? "phase.myBan" : "phase.myPick");
  if (cs.currentActionType === "ban") return t("phase.BAN");
  if (cs.currentActionType === "pick") return t("phase.PICK");
  return timerPhase(cs.timerPhase); // eski sunucu: alan yok
}

// Özel oyunda şampiyon seçiminden çık: onaydan sonra herkes lobiye döner
function openQuitConfirm() {
  openSheet("quit", t("cs.quitTitle"), [
    el("p", { class: "muted" }, t("cs.quitText")),
    el("div", { class: "quit-btns" },
      el("button", { class: "ghost", onclick: closeSheet }, t("common.cancel")),
      el("button", { class: "outline-btn copper", onclick: () => { closeSheet(); act("quit_champselect"); } }, t("cs.quit")))]);
}

let lastCs = null;
function renderChampSelect(cs) {
  if (!cs) return;
  lastCs = cs;
  loadChampions();

  // Sıkı başlık: taraf, mod, aşama, süre
  const side = cs.side === "red" ? "red" : "blue";
  const sideEl = $("#cs-side");
  if (sideEl.dataset.side !== side) {
    sideEl.dataset.side = side;
    sideEl.className = `side ${side}`;
    sideEl.innerHTML = SIDE_SVG[side]; // sabit SVG
    sideEl.append(t(`side.${side}`));
    sideEl.title = t(`side.${side}Title`);
  }
  $("#cs-mode").textContent = queueTitle(cs.queueName, cs.queueNameCode, cs.queueNameParams) || t("cs.champSelect");
  $("#cs-phase").textContent = csPhaseText(cs); // mavi/kırmızı rozeti yeterli, "sol alttan başlarsın" yok
  $("#cs-quit").hidden = !cs.canQuit;
  // Yasak sırası bende: vurgular altından kırmızıya döner (başlık çizgisi, süre, seçim, Yasakla düğmesi)
  const a0 = cs.myAction;
  $("#v-champ").classList.toggle("ban-turn", !!(a0 && a0.type === "ban" && !a0.intent));
  syncCsTimebar(cs);
  syncClock("cs", Math.max(0, cs.timeLeft || 0));
  drawCsClock();

  renderRequests(cs);
  renderBench(cs);
  $("#cs-bans-mine").replaceChildren(...banRow(cs.bansMine || []));
  $("#cs-bans-theirs").replaceChildren(...banRow(cs.bansTheirs || []));
  // Modda yasak yoksa (kör seçim, ARAM, özel oyun…) yasak satırı gösterilmez. Eski sunucularda alan yoksa göster.
  document.querySelector(".cs-bans").hidden = cs.hasBans === false;
  $("#cs-team").replaceChildren(...cs.myTeam.map(teamRow));
  $("#cs-enemy").replaceChildren(...(cs.theirTeam || []).map(enemySlot));
  renderLoadout(cs);

  const a = cs.myAction;
  const me = cs.myTeam.find((p) => p.isMe) || {};
  // Büyüler ve rünler ancak şampiyon kilitlendikten sonra gösterilir; öncesinde listeye yer kalsın.
  // Büyüler ve rün sadece kilitledikten sonra ve mod destekliyorsa (Arena, Swarm: yok)
  const hasSpells = cs.hasSpells !== false, hasRunes = cs.hasRunes !== false;
  $("#spell1").hidden = !hasSpells;
  $("#spell2").hidden = !hasSpells;
  $("#rune-btn").hidden = !hasRunes;
  document.querySelector(".loadout").hidden = !(me.locked && me.championId) || (!hasSpells && !hasRunes);
  const showSkins = !a && cs.skinSelectable;
  $("#cs-action").hidden = !a;
  $("#cs-skins").hidden = !showSkins;
  $("#cs-wait").hidden = !!a || showSkins;
  if (!a) {
    csActionId = null;
    $("#btn-lock").hidden = true;
    $("#btn-skip-ban").hidden = true;
    $("#cs-wait").textContent = cs.timerPhase === "FINALIZATION" ? t("cs.finalizing") : t("cs.waitTurn");
    return;
  }
  $("#btn-lock").hidden = false;

  // Yeni ARAM: sunulan 2–3 şampiyon ızgaranın yerine kart olarak; karta dokunmak seçer (istemcideki gibi)
  const subset = !a.intent && a.type === "pick" && Array.isArray(cs.subset) && cs.subset.length ? cs.subset : null;
  document.querySelector("#cs-action .search-row").hidden = !!subset;
  $("#cs-grid").hidden = !!subset;
  $("#cs-subset").hidden = !subset;
  const rerolls = subset ? cs.rerollsRemaining || 0 : 0;
  $("#cs-reroll").hidden = rerolls <= 0;
  if (rerolls > 0) {
    $("#cs-reroll").textContent = t("cs.reroll", { n: rerolls });
    if (!isBusy($("#cs-reroll"))) $("#cs-reroll").disabled = subsetBusy != null;
  }
  if (subset) {
    csActionId = null; // ızgara sonra gösterilirse baştan kurulsun
    $("#cs-action-title").textContent = t("cs.pickChampion");
    $("#btn-lock").hidden = true;
    $("#btn-skip-ban").hidden = true;
    drawSubset(subset, a.id);
    return;
  }
  subsetKey = "";

  if (a.id !== csActionId) {
    csActionId = a.id;
    csType = a.type;
    csSelected = a.championId || 0;
    $("#cs-search").value = "";
    csAllowedKey = "";
    // Seçimde ve gösterme aşamasında filtre atanan rolle hazır gelsin (yasakta tüm roller)
    setRoleFilter(a.type === "pick" && LANES.includes(cs.myPosition) ? cs.myPosition : "");
  }
  $("#cs-action-title").textContent =
    a.intent ? t("cs.pickToShow") :
    a.type === "ban" ? t("cs.pickToBan") : t("cs.pickChampion");
  // Gösterme aşamasında kilitleme yok; seçim sırası gelince kilitlenir.
  $("#btn-lock").hidden = !!a.intent;
  $("#btn-lock").textContent = a.type === "ban" ? t("cs.ban") : t("cs.lockIn");
  $("#btn-skip-ban").hidden = a.type !== "ban";

  // Yasaklananlar listede kalır ama işaretli ve seçilemez (istemcinin listesi onları geç çıkarabiliyor).
  const banned = [...(cs.bans || []), ...(cs.bansMine || []), ...(cs.bansTheirs || [])].filter((id) => id > 0);
  const key = (cs.allowed || []).join(",") + "|" + banned.join(",") + "|" + champList.length;
  if (key !== csAllowedKey) {
    csAllowedKey = key;
    csAllowed = cs.allowed || [];
    csBanned = new Set(banned);
    drawGrid();
  }
  updateLockButton();
}

// ARAM bankı: kimsenin seçmediği şampiyonlar. Dokununca kendi şampiyonumla takas (kilitledikten sonra).
const BENCH_SLOTS = 10;
let benchBusy = null; // takası süren şampiyon
function renderBench(cs) {
  const bench = Array.isArray(cs.bench) ? cs.bench : null;
  $("#cs-bench").hidden = !bench;
  if (!bench) return;
  const me = cs.myTeam.find((p) => p.isMe) || {};
  const canSwap = !!(me.locked && me.championId);
  const slots = Math.max(BENCH_SLOTS, bench.length);
  $("#cs-bench-row").replaceChildren(...Array.from({ length: slots }, (_, i) => {
    const b = bench[i];
    if (!b) return el("span", { class: "bench empty", "aria-hidden": "true" });
    const name = champName[b.championId] || "";
    const pending = benchBusy === b.championId;
    return el("button", {
      class: "bench" + (b.isPriority ? " prio" : "") + (pending ? " busy" : ""),
      title: name,
      "aria-label": t("cs.benchSwap", { name: name || t("common.champion") }),
      "aria-busy": pending ? "true" : null,
      disabled: !canSwap || benchBusy != null ? "" : null,
      onclick: () => benchSwap(b.championId),
    }, el("img", { src: icon(b.championId), alt: "" }));
  }));
}
async function benchSwap(id) {
  if (benchBusy != null) return;
  benchBusy = id;
  if (navigator.vibrate) navigator.vibrate(10);
  if (lastCs) renderBench(lastCs);
  try { await act("bench_swap", { championId: id }); } finally {
    benchBusy = null;
    if (lastCs) renderBench(lastCs);
  }
}

// Yeni ARAM: 2–3 şampiyon kartı
let subsetKey = "";
let subsetBusy = null;
function drawSubset(ids, actionId) {
  const key = ids.join(",") + "|" + actionId + "|" + champList.length + "|" + subsetBusy;
  if (key === subsetKey) return;
  subsetKey = key;
  $("#cs-subset").replaceChildren(...ids.map((id) => {
    const name = champName[id] || "";
    const pending = subsetBusy === id;
    return el("button", {
      class: "subset-card" + (pending ? " busy" : ""),
      "data-id": id,
      "aria-label": t("cs.choose", { name: name || t("common.champion") }),
      "aria-busy": pending ? "true" : null,
      disabled: subsetBusy != null ? "" : null,
      onclick: () => chooseSubset(actionId, id),
    }, el("img", { src: icon(id), alt: "" }), el("span", {}, name));
  }));
}
async function chooseSubset(actionId, id) {
  if (subsetBusy != null) return;
  subsetBusy = id;
  if (navigator.vibrate) navigator.vibrate(10);
  const ids = (lastCs && lastCs.subset) || [];
  const redraw = () => { drawSubset(ids, actionId); $("#cs-reroll").disabled = subsetBusy != null; };
  redraw();
  try { await act("lock", { actionId, championId: id }); } finally {
    subsetBusy = null;
    redraw();
  }
}

let csRole = ""; // rol filtresi: "", TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY

function drawGrid() {
  // Şampiyon listesi henüz yüklenmedi: döner gösterge
  if (!champList.length) return $("#cs-grid").replaceChildren(spinner());
  const allowed = new Set(csAllowed);
  const term = fold($("#cs-search").value.trim());
  const list = champList.filter((c) =>
    (allowed.has(c.id) || csBanned.has(c.id)) &&
    (!term || fold(c.name).includes(term)) &&
    (!csRole || (c.positions || []).includes(csRole)));
  if (!list.length) return $("#cs-grid").replaceChildren(el("p", { class: "state-msg muted" }, t("cs.noChampions")));
  $("#cs-grid").replaceChildren(...list.map((c) => {
    const banned = csBanned.has(c.id);
    return el("button", {
      class: "champ" + (banned ? " banned" : c.id === csSelected ? " sel" : ""),
      "data-id": c.id,
      disabled: banned ? "" : null,
      "aria-label": banned ? t("cs.bannedChampion", { name: c.name }) : null,
      onclick: banned ? null : () => selectChampion(c.id),
    }, el("span", { class: "pic" }, el("img", { src: icon(c.id), alt: "", loading: "lazy" })), el("span", { class: "nm" }, c.name));
  }));
}

function selectChampion(id) {
  if (id === csSelected) return; // seçili olana tekrar dokunmak bir şey yapmaz
  csSelected = id;
  document.querySelectorAll(".champ").forEach((b) => b.classList.toggle("sel", +b.dataset.id === id));
  updateLockButton();
  if (csActionId != null) act("hover", { actionId: csActionId, championId: id });
}

function updateLockButton() {
  $("#btn-lock").disabled = !csSelected || isBusy($("#btn-lock"));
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

let runesFailed = false;
async function loadRunes() {
  try {
    runes = await api("/api/runes");
    runesFailed = false;
    renderRuneButton();
    if (sheetKind === "runes") openRunes();
  } catch {
    runesFailed = !runes;
    if (sheetKind === "runes" && !runes) openRunes();
  }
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
  // İkincil ağaç ana rünün köşesinde (oyundaki oyuncu kartlarındaki gibi)
  $("#rune-sec").hidden = !(cur && cur.secondary);
  $("#rune-sec").replaceChildren(...(cur && cur.secondary ? [img(cur.secondary)] : []));
  $("#rune-name").textContent = cur ? cur.name : t("runes.selectPage");
}

function openSheet(kind, title, children) {
  sheetKind = kind;
  $("#sheet-title").textContent = title;
  $("#sheet-body").replaceChildren(...children);
  $("#sheet").hidden = false;
  $("#sheet-bg").hidden = false;
}

// Paneldeki bir istek sürüyor mu (ör. rün uygulanırken başka satıra dokunulmasın)
const sheetBusy = () => !!$("#sheet-body").querySelector(".busy");

function closeSheet() {
  sheetKind = null;
  $("#sheet").hidden = true;
  $("#sheet-bg").hidden = true;
}

function openSpellPicker(slot) {
  if (!spellList) { toast(t("spells.loading")); return; }
  const current = mySpells[slot];
  openSheet(`spell${slot + 1}`, t(`cs.spell${slot + 1}`), [
    el("div", { class: "spell-grid" }, ...spellList.map((s) =>
      el("button", { class: "spell-opt" + (s.id === current ? " sel" : ""), onclick: () => chooseSpell(slot, s.id) },
        img(s.icon, s.name), el("span", {}, s.name))
    )),
  ]);
}

function chooseSpell(slot, id) {
  if (mySpells[slot] === id) return closeSheet(); // zaten seçili: istemciye boşuna istek gönderme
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
  // Rünler henüz gelmediyse panel yine açılır: döner gösterge; yüklenince içerik çizilir
  if (!runes) {
    openSheet("runes", t("runes.title"), [runesFailed
      ? failBox(t("runes.loadFailed"), () => { runesFailed = false; openRunes(); loadRunes(); })
      : spinner()]);
    return;
  }
  const recs = runes.recommended;
  const champ = champName[runesKey.split("|")[0]] || "";
  const recSection = recs.length
    ? [
        el("h4", {}, champ ? t("runes.recommendedFor", { champion: champ }) : t("runes.recommended")),
        (() => {
          const box = el("input", { type: "checkbox" });
          box.checked = withSpells;
          box.onchange = () => (withSpells = box.checked);
          return el("label", { class: "check" }, box, t("runes.withSpells"));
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
              el("button", { class: "ghost", onclick: () => openEditor({ name: `Kumanda: ${champ}`.trim(), ...r }) }, t("common.edit")),
              el("button", { class: "primary", onclick: (e) => applyRunes(r.index, undefined, e.currentTarget) }, t("common.apply"))))
        ),
      ]
    : [el("p", { class: "muted" }, t("runes.hoverFirst"))];

  const pageSection = [
    el("h4", {}, t("runes.myPages")),
    ...runes.pages.map((p) =>
      el("div", { class: "page-wrap" },
        el("button", { class: "page-row" + (p.current ? " cur" : ""), onclick: () => choosePage(p.id) },
          img(p.keystone), el("span", { class: "name" }, p.name), p.current ? el("span", { class: "now" }, t("runes.active")) : ""),
        p.isEditable ? el("button", { class: "ghost small-btn", onclick: () => openEditor({ pageId: p.id, ...p }) }, t("common.edit")) : "")
    ),
    el("button", { class: "ghost", onclick: () => openEditor({ name: "Kumanda" }) }, t("runes.startBlank")),
  ];
  openSheet("runes", t("runes.title"), [...recSection, ...pageSection]);
}

// Önerinin büyüleri: köşede sadece iki küçük simge (seçim yok; "Önerilen büyüleri de uygula" ile gelir)
function recSpells(ids) {
  if (!ids || ids.length !== 2 || !spellList) return "";
  const names = ids.map((id) => (spellById(id) || {}).name || t("runes.notInMode"));
  const label = t("runes.recSpells", { names: names.join(" + ") });
  return el("div", { class: "rec-spells", title: label, "aria-label": label },
    ...ids.map((id) => { const sp = spellById(id); return sp ? img(sp.icon, sp.name) : el("span", { class: "rec-spell-missing" }, "?"); }));
}

async function choosePage(id) {
  if (sheetBusy()) return;
  const res = await act("rune_page", { pageId: id });
  if (res.ok) { closeSheet(); loadRunes(); }
}

async function applyRunes(index, overwritePageId, btn) {
  if (sheetBusy()) return;
  const extra = { index, withSpells };
  if (overwritePageId != null) extra.overwritePageId = overwritePageId;
  const res = await busy(btn, act("apply_runes", extra, { silent: true }));
  if (res.code === "NEED_OVERWRITE" || res.message === "need_overwrite") return openOverwrite(index);
  if (!res.ok) return toast((res.message || res.code) ? errorText(res) : t("runes.failed"));
  toast(!withSpells ? t("runes.applied")
    : res.spells ? t("runes.appliedSpellsFailed", { reason: codeText("spellsNote.", res.spellsCode, res.spellsParams, res.spells) })
    : t("runes.appliedWithSpells"));
  closeSheet();
  loadRunes();
}

// Boş sayfa yoksa hangi sayfanın üzerine yazılacağını kullanıcıya soruyoruz.
function openOverwrite(index) {
  const editable = runes.pages.filter((p) => p.isEditable);
  openSheet("overwrite", t("runes.noEmptyTitle"), [
    el("p", { class: "muted" }, t("runes.noEmptyText")),
    ...editable.map((p) =>
      el("button", { class: "page-row", onclick: (e) => applyRunes(index, p.id, e.currentTarget) },
        img(p.keystone), el("span", { class: "name" }, p.name), el("span", { class: "tag" }, t("runes.overwrite")))
    ),
    el("button", { class: "ghost", onclick: openRunes }, t("common.cancel")),
  ]);
}

// ---------------------------------------------------------------------------
// Otomatik mod paneli (otomasyonun kendisi bilgisayardaki sunucuda çalışır)
// ---------------------------------------------------------------------------
const auto = { open: false, data: null, s: null, spells: null, role: null };

async function openAuto(role) {
  if (typeof role === "string") auto.role = role;
  if (social.open) closeSocial();
  $("#profile").hidden = true;
  setTab("auto-btn");
  auto.open = true;
  $("#auto").hidden = false;
  $("#auto-body").replaceChildren(spinner());
  try {
    const [data, spells] = await Promise.all([api("/api/autopilot"), auto.spells ? auto.spells : api("/api/spells?mode=CLASSIC")]);
    auto.data = data;
    auto.s = JSON.parse(JSON.stringify(data.settings));
    auto.spells = spells;
    await loadChampions();
    drawAuto();
  } catch {
    if (auto.open) $("#auto-body").replaceChildren(failBox(t("auto.loadFailed"), openAuto));
  }
}

function closeAuto() {
  setTab("tab-play");
  auto.open = false;
  $("#auto").hidden = true;
}

// Ayar değişikliği: önce ekranda görünür, kaydedilemezse önceki ayarlara dönülür
async function changeAuto(fn) {
  const prev = JSON.parse(JSON.stringify(auto.s));
  fn(auto.s);
  drawAuto();
  const res = await act("autopilot_save", { settings: { ...auto.s, version: 3 } });
  if (!res.ok) {
    auto.s = prev;
    drawAuto();
    return;
  }
  try { auto.data = await api("/api/autopilot"); } catch {}
  drawAuto();
}

// Ayarlar 2. sürüm: her rolün kendi seçim/yasak listesi, her seçimin büyü ve rünleri.
// Eski sunucu tek liste gönderir (roles yok); o zaman düzenleme kapalı, güncelleme notu gösterilir.
const SMITE = 11;
const autoRole = (r) => auto.s.roles[r] || (auto.s.roles[r] = { picks: [], bans: [] });

// Şampiyon seçici: kind "picks" | "bans"; index verilirse o sıradakini değiştirir ve "Listeden çıkar" gösterir
function openAutoChampPicker(r, kind, index) {
  const cur = autoRole(r);
  const ids = (k) => (k === "picks" ? cur.picks.map((p) => p.id) : cur.bans);
  const mine = ids(kind);
  const other = ids(kind === "picks" ? "bans" : "picks");
  let role = "";
  const search = el("input", { type: "search", placeholder: t("cs.search"), autocomplete: "off" });
  const searchBox = el("label", { class: "search" }, svgIcon("search", 15), el("span", { class: "sr" }, t("auto.searchChampion")), search);
  const grid = el("div", { class: "grid", style: "padding-bottom:0" });
  // Şampiyon seçimiyle aynı düzen: solda rol simgeleri (aynı düğmeler), sağda arama.
  const roles = $("#cs-roles").cloneNode(true);
  roles.removeAttribute("id");
  roles.querySelectorAll("button").forEach((b) => {
    b.classList.toggle("sel", b.dataset.role === "");
    b.onclick = () => {
      role = b.dataset.role;
      roles.querySelectorAll("button").forEach((x) => x.classList.toggle("sel", x === b));
      draw();
    };
  });
  const choose = (cid) => {
    closeSheet();
    changeAuto((s) => {
      const rr = s.roles[r];
      if (kind === "picks") {
        if (cid === null) rr.picks.splice(index, 1);
        else if (rr.picks.some((p) => p.id === cid)) return;
        else if (index != null && rr.picks[index]) rr.picks[index] = { ...rr.picks[index], id: cid }; // büyü/rün kalır
        else if (rr.picks.length < 3) rr.picks.push({ id: cid, spells: [], runes: "none" });
      } else {
        if (cid === null) rr.bans.splice(index, 1);
        else if (rr.bans.includes(cid)) return;
        else if (index != null && rr.bans[index] != null) rr.bans[index] = cid;
        else if (rr.bans.length < 3) rr.bans.push(cid);
      }
    });
  };
  const draw = () => {
    const term = fold(search.value.trim());
    const list = champList
      .filter((c) => !mine.includes(c.id) && (!term || fold(c.name).includes(term)) && (!role || (c.positions || []).includes(role)));
    if (!list.length) return grid.replaceChildren(el("p", { class: "state-msg muted" }, t("auto.noChampionFound")));
    grid.replaceChildren(...list.map((c) => el("button", { class: "champ" + (other.includes(c.id) ? " sel" : ""), onclick: () => choose(c.id) },
      el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))));
  };
  search.oninput = draw;
  const note = other.length ? el("p", { class: "muted small" }, t(kind === "bans" ? "auto.framedInPicks" : "auto.framedInBans")) : "";
  openSheet("autochamp", kind === "picks" ? t("auto.pickTitle") : t("auto.banTitle"), [
    el("div", { class: "search-row" }, roles, searchBox), note, grid,
    index != null ? el("button", { class: "ghost danger", onclick: () => choose(null) }, t("auto.removeFromList")) : "",
  ]);
  draw();
}

function openAutoSpellPicker(r, i, slot) {
  const pick = autoRole(r).picks[i];
  if (!pick) return;
  const set = (fn) => { closeSheet(); changeAuto((s) => { const p = s.roles[r].picks.find((x) => x.id === pick.id); if (p) fn(p); }); };
  const jungle = r === "JUNGLE";
  openSheet("autospell", t(`cs.spell${slot + 1}`), [
    jungle ? el("p", { class: "muted small" }, t("auto.jungleSmiteNote")) : "",
    el("div", { class: "spell-grid" }, ...auto.spells.map((s) =>
      el("button", { class: "spell-opt" + (s.id === pick.spells[slot] ? " sel" : ""), onclick: () => set((p) => {
        // İlk seçimde Flash + Ignite'tan (ormanda Flash + Çarp'tan) başlar; aynı büyü iki yuvaya
        // gelirse yer değiştirir; ormanda Çarp hep yuvalardan birinde kalır
        const next = p.spells.length === 2 ? [...p.spells] : [4, jungle ? SMITE : 14];
        const other = 1 - slot;
        if (next[other] === s.id) next[other] = next[slot];
        next[slot] = s.id;
        if (jungle && !next.includes(SMITE)) next[other] = SMITE;
        p.spells = next;
      }) }, img(s.icon, s.name), el("span", {}, s.name)))),
    el("button", { class: "ghost", onclick: () => set((p) => { p.spells = []; }) }, t("auto.dontTouchSpells")),
  ]);
}

const autoPage = (v) => auto.data.pages.find((p) => String(p.id) === String(v));

// Rün seçeneğinin görünen adı: "none", "recommended" ya da sayfa numarası
function autoRuneLabel(v) {
  if (v === "none") return t("auto.dontTouchRunes");
  if (v === "recommended") return t("auto.recommendedRunes");
  const pg = autoPage(v);
  return pg ? t("auto.pageOption", { name: pg.name }) : t("auto.dontTouchRunes");
}

// Rün şeridindeki kısa ad
function autoRuneShort(v) {
  if (v === "none") return t("auto.runesNoneShort");
  if (v === "recommended") return t("auto.runesRecommendedShort");
  return (autoPage(v) || {}).name || t("cs.runePage");
}

function openAutoRunePicker(r, i) {
  const pick = autoRole(r).picks[i];
  if (!pick) return;
  const opts = ["none", "recommended", ...auto.data.pages.map((p) => String(p.id))];
  openSheet("autorunes", t("runes.title"), [el("div", { class: "opt-list" }, ...opts.map((v) =>
    el("button", { class: "opt" + (String(pick.runes) === v ? " sel" : ""), onclick: () => {
      closeSheet();
      if (String(pick.runes) !== v) changeAuto((s) => { const p = s.roles[r].picks.find((x) => x.id === pick.id); if (p) p.runes = v; });
    } }, el("span", {}, autoRuneLabel(v)))))]);
}

// Seçim satırı: şampiyon → rün şeridi (şampiyon seçimindeki gibi) → iki büyü
function autoPickRow(r, p, i) {
  const name = champName[p.id] || String(p.id);
  const pg = autoPage(p.runes);
  const label = autoRuneShort(String(p.runes));
  const key = el("span", { class: "rune-key" + (p.runes === "none" ? " off" : "") });
  if (pg && pg.keystone) key.append(img(pg.keystone));
  else if (p.runes === "recommended") key.append(svgIcon("spark", 14));
  const spellBy = (id) => auto.spells.find((x) => x.id === id);
  return el("div", { class: "auto-pick" },
    el("button", { class: "ap-champ", "aria-label": `${i + 1}. ${name}`, onclick: () => openAutoChampPicker(r, "picks", i) },
      el("img", { src: icon(p.id), alt: "" }), el("span", { class: "ap-n", "aria-hidden": "true" }, String(i + 1))),
    el("button", { class: "rune-btn", "aria-label": t("auto.runeSelect", { value: label }), onclick: () => openAutoRunePicker(r, i) },
      el("span", { class: "rune-icons" }, key, pg && pg.secondary ? el("span", { class: "rune-sec" }, img(pg.secondary)) : ""),
      el("span", { class: "rune-text" }, el("small", {}, t("cs.runePage")), el("b", { class: p.runes === "none" ? "muted" : "" }, label))),
    ...[0, 1].map((slot) => {
      const sp = spellBy(p.spells[slot]);
      return el("button", { class: "spell-slot", "aria-label": sp ? `${t(`cs.spell${slot + 1}`)}: ${sp.name}` : t(`cs.spell${slot + 1}`),
        onclick: () => openAutoSpellPicker(r, i, slot) }, ...(sp ? [img(sp.icon, sp.name)] : []));
    }));
}

// Rol satırı: kapalıyken özet simgeler, açıkken seçim satırları ve yasak kareleri
function autoRoleCard(r, editable) {
  const cur = autoRole(r);
  const open = auto.role === r;
  const empty = !cur.picks.length && !cur.bans.length;
  const sum = el("span", { class: "ar-sum" },
    ...(empty ? [el("span", { class: "muted" }, t("auto.roleEmpty"))] : [
      ...cur.picks.map((p) => el("img", { src: icon(p.id), alt: "" })),
      cur.picks.length && cur.bans.length ? el("i") : "",
      ...cur.bans.map((id) => el("img", { class: "ban", src: icon(id), alt: "" })),
    ]));
  const head = el("button", { class: "ar-head", "aria-expanded": String(open), onclick: () => { auto.role = open ? null : r; drawAuto(); } },
    roleIcon(r, 20), el("b", {}, posShort(r)), sum, svgIcon("expand", 18));
  if (!open) return el("div", { class: "auto-role" }, head);
  return el("div", { class: "auto-role open" + (editable ? "" : " locked") }, head,
    el("div", { class: "ar-body" },
      el("h4", {}, t("auto.rolePicks")),
      ...cur.picks.map((p, i) => autoPickRow(r, p, i)),
      cur.picks.length < 3 ? el("button", { class: "ar-add", onclick: () => openAutoChampPicker(r, "picks", null) }, svgIcon("plus", 16), t("auto.addChampion")) : "",
      el("h4", { class: "copper" }, t("auto.roleBans")),
      el("div", { class: "ar-bans" },
        ...cur.bans.map((id, i) => el("button", { class: "ar-ban", "aria-label": champName[id] || String(id), onclick: () => openAutoChampPicker(r, "bans", i) },
          el("img", { src: icon(id), alt: "" }))),
        cur.bans.length < 3 ? el("button", { class: "ar-ban add", "aria-label": t("auto.banTitle"), onclick: () => openAutoChampPicker(r, "bans", null) }, svgIcon("plus", 18)) : "")));
}

function drawAuto() {
  const s = auto.s;
  const editable = !!(auto.data.settings || {}).roles;
  if (!s.roles) s.roles = {};
  const toggle = el("input", { type: "checkbox" });
  toggle.checked = s.enabled;
  toggle.onchange = () => changeAuto((st) => { st.enabled = toggle.checked; });
  const accept = el("input", { type: "checkbox" });
  accept.checked = s.autoAccept;
  accept.onchange = () => changeAuto((st) => { st.autoAccept = accept.checked; });

  const bolt = el("span", { class: "auto-diamond", "aria-hidden": "true" }, svgIcon("bolt", 16));
  const scroll = $("#auto-body").scrollTop;
  $("#auto-body").replaceChildren(
    editable ? "" : el("p", { class: "auto-outdated" }, t("auto.serverOutdated")),
    el("label", { class: "switch-row" + (s.enabled ? " on" : "") },
      bolt,
      el("div", {}, el("b", {}, t("auto.title")),
        el("span", { class: "muted small" }, s.enabled ? t("auto.on") : t("auto.off"))),
      el("span", { class: "switch" }, toggle, el("span"))),
    el("label", { class: "check" }, accept, t("auto.autoAccept")),
    el("p", { class: "muted small" }, t("auto.rolesHint")),
    ...LANES.map((r) => autoRoleCard(r, editable)));
  $("#auto-body").scrollTop = scroll;
}

// Otomatik mod kaydı: sunucunun kodu (autoEvent.<kod>) → metin; şampiyon adı kendi listemizden
function autoEventText(e) {
  if (!e || !e.code) return (e && e.text) || "";
  const p = { ...(e.params || {}) };
  if (p.championId) p.champion = champName[p.championId] || p.champion || "";
  if (p.reason) p.reason = codeText("spellsNote.", p.reason, p, e.text);
  const key = e.code === "no_champion_left" ? `no_champion_left_${p.kind === "ban" ? "ban" : "pick"}` : e.code;
  return codeText("autoEvent.", key, p, e.text);
}

function renderAutoIndicator(st) {
  const a = st.autopilot || {};
  $("#auto-btn").classList.toggle("auto-on", !!a.enabled);
  // Şerit yalnız mod seçimi ve lobide görünür (body[data-view], style.css)
  const show = a.enabled && ["None", "Lobby", "Matchmaking"].includes(st.phase);
  const banner = $("#auto-banner");
  banner.hidden = !show;
  if (!show) return;
  // Lobide seçtiğin rollerin ilk şampiyonları ("Orta [simge] Ahri"); rol yoksa son işlem
  const lb = st.lobby;
  const first = a.firstPicks || {};
  const roles = lb && lb.showPositions ? [...new Set([lb.pos1, lb.pos2])].filter((p) => LANES.includes(p) && first[p]) : [];
  banner.dataset.role = roles[0] || "";
  banner.replaceChildren(el("b", {}, `⚡ ${t("tab.auto")}`),
    ...(roles.length
      ? roles.map((p) => el("span", { class: "ab-role" }, `· ${posShort(p)}`, el("img", { src: icon(first[p]), alt: "" }), el("b", {}, champName[first[p]] || "")))
      : a.last ? [el("span", {}, `· ${autoEventText(a.last)}`)] : []));
}

$("#auto-btn").onclick = () => { if (!auto.open) openAuto(); };
$("#auto-banner").onclick = (e) => openAuto(e.currentTarget.dataset.role || null);

// ---------------------------------------------------------------------------
// Arkadaşlar, davetler ve sohbet
// ---------------------------------------------------------------------------
// Arkadaş durumunda kısa mod adı (queueShort.<sıra no>); bilinmeyen sıra gösterilmez
const queueShort = (id) => (id != null && I18N.has(`queueShort.${id}`) ? t(`queueShort.${id}`) : "");
const social = { open: false, tab: "friends", conv: null, friends: null, convs: null, busy: false, timer: null };
let prevUnread = null;
let seenInvites = new Set();

// Çevrimdışı arkadaşlarda simge -1 geliyor; o zaman baş harf gösterilir
const profileIcon = (id) => (id > 0 ? `/lol-game-data/assets/v1/profile-icons/${id}.jpg` : "");

// Profil kartı: durum her saniye geliyor, sadece değişince yeniden çiz
let profileAvKey = "";
function drawProfileAvatar(s) {
  const key = `${s.icon || 0}|${s.name || ""}`;
  if (key === profileAvKey) return;
  profileAvKey = key;
  const av = $("#profile-av");
  av.replaceChildren(profileIcon(s.icon) ? img(profileIcon(s.icon)) : (s.name || "?").slice(0, 2));
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const now = new Date();
  const hm = d.toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString() ? hm : `${d.toLocaleDateString(LANG, { day: "2-digit", month: "2-digit" })} ${hm}`;
}

// "5 dk önce": tarayıcının kendi yerelleştirilmiş göreli zaman biçimi
let relFmt = null;
try { relFmt = new Intl.RelativeTimeFormat(LANG, { numeric: "always", style: "short" }); } catch {}
function ago(ms) {
  if (!ms) return "";
  const min = Math.floor((Date.now() - ms) / 60000);
  const [n, unit] = min < 60 ? [Math.max(1, min), "minute"] : min < 1440 ? [Math.floor(min / 60), "hour"] : [Math.floor(min / 1440), "day"];
  return relFmt ? relFmt.format(-n, unit) : `-${n} ${unit}`;
}

function friendStatus(f) {
  if (f.availability === "offline") return { text: `${t("friend.offline")}${f.lastSeen ? " · " + ago(f.lastSeen) : ""}` };
  if (f.availability === "mobile") return { text: t("friend.mobile") };
  if (f.product && f.product !== "league_of_legends") {
    const key = { riot_client: "friend.riotClient", valorant: "friend.valorant", bacon: "friend.lor", tft: "friend.tft" }[f.product];
    return { text: t(key || "friend.otherGame") };
  }
  if (f.status === "inGame") {
    const parts = [t("friend.inGame"), queueShort(f.queueId), champName[f.championId] || "", f.since ? t("friend.minutes", { n: Math.max(1, Math.floor((Date.now() - f.since) / 60000)) }) : ""];
    return { text: parts.filter(Boolean).join(" · "), cls: "ingame" };
  }
  if (f.status === "championSelect") return { text: t("friend.champSelect"), cls: "ingame" };
  if (f.status === "inQueue") return { text: [t("friend.inQueue"), queueShort(f.queueId)].filter(Boolean).join(" · "), cls: "ingame" };
  if (f.statusMessage) return { text: f.statusMessage };
  return { text: f.availability === "away" ? t("friend.away") : t("friend.online") };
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
    toast(t("social.newMessage"));
  }
  prevUnread = s.unread;
  if (social.open && social.tab === "chats" && !social.conv && s.unread !== social.lastUnread) loadSocial();
  social.lastUnread = s.unread;

  const ids = s.invites.map((i) => String(i.id));
  if (ids.some((id) => !seenInvites.has(id))) vibrateOnly();
  seenInvites = new Set(ids);
  $("#invites").replaceChildren(...s.invites.map((inv) =>
    el("div", { class: "req" },
      el("div", { class: "req-head" },
        avatar(inv.fromIcon, (inv.fromCode ? "" : inv.from) || "?", null),
        el("b", {}, t("social.invitesYou", { name: (inv.fromCode ? "" : inv.from) || t("social.aFriend") }))),
      inv.queue ? el("span", { class: "muted small" }, queueTitle(inv.queue, inv.queueNameCode, inv.queueNameParams)) : "",
      el("div", { class: "req-actions" },
        el("button", { class: "ghost danger", onclick: () => act("invite_answer", { invitationId: inv.id, op: "decline" }) }, t("common.decline")),
        el("button", { class: "accept-sm", onclick: () => act("invite_answer", { invitationId: inv.id, op: "accept" }).then((r) => r.ok && toast(t("social.joinedLobby"))) }, t("common.accept"))))));
}

// Sohbet paneli. Argümansız açılırsa en son açık sohbet (varsa) korunur; sekmeler arası
// geçişte durum kaybolmaz. conv verilirse o sohbet açılır (alt sekme değişmez: geri dönünce
// açıldığı listeye dönülür).
function openSocial(conv) {
  if (auto.open) closeAuto();
  $("#profile").hidden = true;
  setTab("social-btn");
  social.open = true;
  if (conv !== undefined) social.conv = conv;
  lastMsgKey = "";
  delete $("#social-body").dataset.scrolled;
  $("#social-body").replaceChildren(spinner());
  $("#social").hidden = false;
  drawSocialFrame();
  loadSocial();
  clearInterval(social.timer);
  social.timer = setInterval(loadSocial, 2500);
}

function closeSocial() {
  setTab("tab-play");
  social.open = false; // açık sohbet (social.conv) korunur
  clearInterval(social.timer);
  $("#social").hidden = true;
}

function drawSocialFrame() {
  const inConv = !!social.conv;
  $("#social-tabs").hidden = inConv;
  $("#chat-form").hidden = !inConv;
  $("#social-back").hidden = !inConv;
  $("#social-title").textContent = inConv ? social.conv.name : social.tab === "friends" ? t("social.friends") : t("social.chats");
  // Birebir sohbette başlığın solunda profil resmi
  const showAv = inConv && !social.conv.group;
  $("#social-av").hidden = !showAv;
  $("#social-av").replaceChildren(...(showAv ? [avatar(social.conv.icon, social.conv.name, null)] : []));
  document.querySelectorAll("#social-tabs .tab").forEach((b) => b.classList.toggle("sel", b.dataset.tab === social.tab));
}

async function loadSocial() {
  if (!social.open || DEMO || document.hidden) return; // gizli sekmede sorgu yok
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
  } catch {
    // İlk yükleme başarısızsa (hâlâ döner gösterge varsa) hata ve "Tekrar dene"; sonraki
    // yenilemelerdeki hatalar ekrandakini bozmaz.
    const body = $("#social-body");
    if (social.open && body.querySelector(".spinner")) {
      body.replaceChildren(failBox(t("social.loadFailed"), () => { body.replaceChildren(spinner()); loadSocial(); }));
    }
  }
  social.busy = false;
  if (social.again) loadSocial();
}

function avatar(iconId, name, availability) {
  return el("div", { class: "favatar" },
    profileIcon(iconId) ? img(profileIcon(iconId)) : el("span", { class: "ph" }, (name || "?").slice(0, 1).toUpperCase()),
    availability ? el("i", { class: availability }) : "");
}

// Arkadaş satırı: satırın tamamına dokunmak sohbeti açar; sağda Davet (lobideyken) ve sohbet simgesi
function friendRow(f) {
  const st = friendStatus(f);
  const open = () => openSocial({ id: f.id, name: f.name, group: false, icon: f.icon });
  return el("div", { class: "frow tap" + (f.availability === "offline" ? " off" : ""), onclick: open },
    avatar(f.icon, f.name, f.availability),
    el("div", { class: "finfo" },
      el("b", {}, f.name, f.tag ? el("span", { class: "muted" }, ` #${f.tag}`) : ""),
      el("span", { class: st.cls || "" }, st.text)),
    el("div", { class: "factions" },
      canInvite(f) ? el("button", { class: "primary", onclick: (e) => {
        e.stopPropagation();
        busy(e.currentTarget, act("invite", { summonerId: f.summonerId }).then((r) => r.ok && toast(t("social.invited", { name: f.name }))));
      } }, t("social.invite")) : "",
      el("button", { class: "msg-btn", "aria-label": t("social.messageWith", { name: f.name }), title: t("social.messageWith", { name: f.name }),
        onclick: (e) => { e.stopPropagation(); open(); } }, svgIcon("chat", 16))));
}

function drawFriends() {
  const list = social.friends || [];
  const online = list.filter((f) => f.availability !== "offline");
  const offline = list.filter((f) => f.availability === "offline");
  const body = $("#social-body");
  const scroll = body.scrollTop;
  body.replaceChildren(
    el("p", { class: "sgroup" }, t("social.onlineCount", { n: online.length })),
    ...online.map(friendRow),
    el("p", { class: "sgroup" }, t("social.offlineCount", { n: offline.length })),
    ...offline.map(friendRow));
  body.scrollTop = scroll;
}

function drawConversations() {
  const list = social.convs || [];
  const body = $("#social-body");
  if (!list.length) return body.replaceChildren(el("p", { class: "muted center" }, t("social.noChats")));
  body.replaceChildren(...list.map((c) => {
    const last = c.last;
    const preview = !last ? "" : last.system ? "" : last.mine ? t("social.youPrefix", { text: last.body }) : last.body;
    const name = c.group ? codeText("chatName.", c.nameCode, null, c.name) : c.name;
    return el("button", { class: "crow", onclick: () => openSocial({ id: c.id, name, group: c.group, icon: c.group ? null : c.icon }) },
      avatar(c.group ? null : c.icon, c.group ? "#" : c.name, null),
      el("div", { class: "finfo" },
        el("b", {}, name, c.tag ? el("span", { class: "muted" }, ` #${c.tag}`) : ""),
        el("span", {}, preview)),
      el("div", { class: "ctime" }, last ? fmtTime(last.time) : "", c.unread ? el("div", { class: "cunread" }, String(c.unread)) : ""));
  }));
}

// Sohbet bildirimi: sunucunun tanıdığı bildirimler (notice.code) etkin dilde, diğerleri olduğu gibi
function noticeText(m) {
  const n = m.notice;
  if (!n || !n.code) return m.body;
  return codeText("notice.", n.code, { name: n.name || t("notice.somePlayer") }, m.body);
}

// Mesaj balonu; grup sohbetinde başkalarının mesajlarında gönderenin küçük profil resmi
function msgBubble(m, group) {
  const bubble = el("div", { class: "msg" + (m.mine ? " mine" : ""), dir: "auto" },
    group && !m.mine && m.from ? el("span", { class: "mfrom" }, m.from) : "",
    m.body,
    el("span", { class: "mtime" }, fmtTime(m.time)));
  if (!group || m.mine) return bubble;
  return el("div", { class: "msg-row" },
    el("span", { class: "msav" }, profileIcon(m.fromIcon) ? img(profileIcon(m.fromIcon)) : (m.from || "?").slice(0, 1).toUpperCase()),
    bubble);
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
      ? el("div", { class: "msg sys" }, noticeText(m))
      : msgBubble(m, !!(social.conv && social.conv.group))),
    msgs.length ? "" : el("p", { class: "muted center" }, t("social.noMessagesYet"))));
  if (atBottom || !body.dataset.scrolled) { body.scrollTop = body.scrollHeight; body.dataset.scrolled = "1"; }
}

// Etkin sekmeye tekrar dokunmak bir şey yapmaz; sekmeler yalnız geçiş yapar
$("#social-btn").onclick = () => { if (!social.open) openSocial(); };
$("#social-back").onclick = () => { social.conv = null; lastMsgKey = ""; delete $("#social-body").dataset.scrolled; drawSocialFrame(); $("#social-body").replaceChildren(spinner()); loadSocial(); };
document.querySelectorAll("#social-tabs .tab").forEach((b) => {
  b.onclick = () => {
    if (social.tab === b.dataset.tab) return;
    social.tab = b.dataset.tab; drawSocialFrame(); $("#social-body").replaceChildren(spinner()); loadSocial();
  };
});
$("#chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const input = $("#chat-input");
  const body = input.value.trim();
  const btn = e.currentTarget.querySelector("button[type=submit]");
  if (!body || !social.conv || isBusy(btn)) return;
  input.value = "";
  const res = await busy(btn, act("send_message", { conversationId: social.conv.id, body, group: social.conv.group }));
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
          { id: 103001, name: t("demo.skin"), tile, chromas: [
            { id: 103101, name: `${t("demo.skin")} (Ruby)`, color: "#e5534b" }, { id: 103102, name: `${t("demo.skin")} (Sapphire)`, color: "#5b9cf0" }] },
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
  // Şampiyon adı da anahtarda: kostümler şampiyon listesinden önce gelirse başlık ad gelince yeniden çizilsin
  const key = `${mySkinId}|${skinsData ? skinsData.skins.length : -1}|${champName[skinsKey] || ""}`;
  if (key === skinViewKey) return; // her saniye yeniden çizip görselleri titretme
  skinViewKey = key;
  if (!skinsData) return box.replaceChildren(el("h3", {}, t("skins.title")), el("p", { class: "muted small" }, t("skins.loading")));
  const { skin: cur, chroma: curChroma } = findSkin(mySkinId);
  const champ = champName[skinsKey] || "";
  const children = [
    el("div", { style: "display:flex;align-items:baseline;justify-content:space-between;gap:8px" },
      el("h3", {}, t("skins.title")), el("span", { class: "muted small" }, t("skins.count", { champion: champ, n: skinsData.skins.length }))),
    el("div", { class: "skin-grid" }, ...skinsData.skins.map((s) =>
      el("button", { class: "skin-opt" + (cur && cur.id === s.id ? " sel" : ""), onclick: () => chooseSkin(s.id) },
        s.tile ? img(s.tile, s.name) : el("span", { class: "skin-ph" }), el("span", {}, s.name)))),
  ];
  if (cur && cur.chromas.length) {
    children.push(el("span", { class: "label" }, t("skins.chromas", { name: cur.name })),
      el("div", { class: "chroma-row" },
        el("button", { class: "chroma" + (!curChroma ? " sel" : ""), title: t("skins.default"), onclick: () => chooseSkin(cur.id) },
          el("span", { class: "chroma-dot base" })),
        ...cur.chromas.map((c) =>
          el("button", { class: "chroma" + (curChroma && curChroma.id === c.id ? " sel" : ""), title: c.name, onclick: () => chooseSkin(c.id) },
            el("span", { class: "chroma-dot", style: `background:${c.color}` })))),
      el("p", { class: "muted small" }, curChroma ? curChroma.name : t("skins.defaultChroma")));
  }
  const scroll = box.querySelector(".skin-grid") ? box.querySelector(".skin-grid").scrollTop : 0;
  box.replaceChildren(...children);
  if (box.querySelector(".skin-grid")) box.querySelector(".skin-grid").scrollTop = scroll;
}

// İyimser seçim: dokununca hemen seçili görünür, istek başarısızsa geri alınır
async function chooseSkin(id) {
  const prev = mySkinId;
  if (id === prev) return;
  mySkinId = id;
  skinViewKey = "";
  drawSkins();
  const res = await act("skin", { skinId: id });
  if (!res.ok && mySkinId === id) {
    mySkinId = prev;
    skinViewKey = "";
    drawSkins();
  }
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
    else $("#lobby-msgs").replaceChildren(el("p", { class: "muted small center" }, t("lobby.chatNotOpen")));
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
    ? el("div", { class: "msg sys" }, noticeText(m))
    : msgBubble(m, true))
    : [el("p", { class: "muted small center" }, t("lobby.noMessages"))]));
  if (atBottom || !box.dataset.scrolled) { box.scrollTop = box.scrollHeight; box.dataset.scrolled = "1"; }
}

const DEMO_LOBBY_MSGS = [
  { id: 1, system: true, body: "Gölge katıldı", notice: { code: "joined_room", name: "Gölge" } },
  { id: 2, from: "Gölge", fromIcon: 4568, body: "selam, destek oynarım", time: new Date().toISOString() },
  { id: 3, mine: true, body: "süper, ben ortadayım", time: new Date().toISOString() },
];

$("#lobby-chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const input = $("#lobby-chat-input");
  const body = input.value.trim();
  const btn = e.currentTarget.querySelector("button[type=submit]");
  if (!body || isBusy(btn)) return;
  if (!lobbyChat.id) { lobbyChat.next = 0; await loadLobbyChat(true); }
  if (!lobbyChat.id) return toast(t("lobby.chatNotFound"));
  input.value = "";
  const res = await busy(btn, act("send_message", { conversationId: lobbyChat.id, body, group: true }));
  if (!res.ok) { input.value = body; return; }
  lobbyChat.key = "";
  loadLobbyChat(true);
};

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
// Sekmeler yalnız geçiş yapar; etkin sekmeye tekrar dokunmak bir şey yapmaz
$("#tab-play").onclick = closeOverlays;
$("#tab-profile").onclick = () => {
  if (!$("#profile").hidden) return;
  closeOverlays();
  $("#profile").hidden = false;
  setTab("tab-profile");
};

// ---------------------------------------------------------------------------
// Profil: Ayarlar (dil), Uygulama (sürüm, lisanslar)
// ---------------------------------------------------------------------------
function renderProfileInfo(st) {
  $("#profile-version").textContent = st.serverVersion || "–";
}

// Dil seçme paneli (uygulamadaki gibi): "Telefonun dili", "İstemci dili", sonra diller; seçili altın
function languageLabel() {
  if (I18N.followClient) return t("profile.languageClient");
  return I18N.saved ? I18N.LOCALES[I18N.saved] : t("profile.languageAuto");
}
function openLanguagePicker() {
  const cur = I18N.followClient ? I18N.CLIENT : I18N.saved || "";
  const opts = [["", t("profile.languageAuto")], [I18N.CLIENT, t("profile.languageClient")], ...Object.entries(I18N.LOCALES)];
  openSheet("language", t("profile.language"), [el("div", { class: "opt-list" }, ...opts.map(([code, name]) =>
    el("button", { class: "opt lang" + (code === cur ? " sel" : ""), lang: I18N.LOCALES[code] ? code.replace("_", "-") : null,
      "aria-current": code === cur ? "true" : null,
      onclick: () => { closeSheet(); if (code !== cur) I18N.setLocale(code || null); } },
      el("span", {}, name))))]);
}

// Lisanslar: kullanılan yazı tiplerinin (ve varsa diğer bileşenlerin) lisans metinleri (web/licenses.json)
async function openLicenses() {
  openSheet("licenses", t("profile.licenses"), [spinner()]);
  let list;
  try {
    const r = await fetch("licenses.json", { cache: "no-store" });
    list = await r.json();
  } catch {
    if (sheetKind === "licenses") openSheet("licenses", t("profile.licenses"), [failBox(t("invite.loadFailed"), openLicenses)]);
    return;
  }
  if (sheetKind !== "licenses") return;
  openSheet("licenses", t("profile.licenses"), list.map((x) =>
    el("div", { class: "lic", dir: "ltr" },
      el("b", {}, x.name),
      el("span", { class: "muted small" }, `${x.license} · ${x.copyright}`),
      el("details", {}, el("summary", {}, x.license), el("pre", {}, x.text)))));
}

$("#prow-lang").onclick = openLanguagePicker;
$("#prow-licenses").onclick = openLicenses;

// ---------------------------------------------------------------------------
// Maç öncesi analiz
// ---------------------------------------------------------------------------
const tierName = (tier) => (I18N.has(`tier.${tier}`) ? t(`tier.${tier}`) : tier);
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
  if (gameWasLoaded === false && loaded) { alertMatchFound(); toast(t("game.startedToast")); }
  gameWasLoaded = loaded;
  $("#game-status").classList.toggle("loaded", loaded);
  $("#game-status-text").textContent = loaded ? t("game.started") : t("game.loading");
  // Yükleme yüzdesi Riot tarafından paylaşılmıyor: belirsiz çubuk ve yükleme ekranında geçen süre.
  $("#game-progress").hidden = loaded;
  $("#game-time").classList.toggle("loading", !loaded);
  if (!clocks.gameMode || clocks.gameMode.loaded !== loaded) delete clocks.game;
  clocks.gameMode = { loaded };
  syncClock("game", Math.floor(loaded ? (g.gameTime || 0) : (g.loadingSeconds || 0)));
  drawGameClock();
}

function rankText(r) {
  if (!r) return el("span", { class: "muted" }, t("game.unranked"));
  return el("span", { class: `tier ${r.tier}` }, `${tierName(r.tier)} ${r.division || ""}`.trim() + (r.lp != null ? ` · ${r.lp} LP` : ""));
}

const pct = (w, n) => Math.round((w / n) * 100);
const wrClass = (w, n) => (n >= 5 ? (w / n >= 0.55 ? "wr-good" : w / n <= 0.45 ? "wr-bad" : "") : "");

// Ustalık puanı: dile göre kısa biçim (TR "215 B", EN "215K")
let compactFmt = null;
try { compactFmt = new Intl.NumberFormat(LANG, { notation: "compact" }); } catch {}
const compactNumber = (n) => (compactFmt ? compactFmt.format(n) : String(n));

function playerCard(p) {
  const name = p.bot ? (p.name ? t("game.botName", { name: p.name }) : t("common.bot")) : (p.name || t("common.player"));
  const loadout = [];
  if (p.spellIcons && p.spellIcons.some(Boolean)) loadout.push(el("div", { class: "pc-mini" }, ...p.spellIcons.map((s) => img(s))));
  if (p.runes && p.runes.keystone) loadout.push(el("div", { class: "pc-mini round", title: p.runes.keystoneName || "" }, img(p.runes.keystone), img(p.runes.secondary)));
  const top = el("div", { class: "pc-top" },
    p.championId ? el("img", { src: icon(p.championId), alt: "" }) : el("span", { class: "ph" }),
    ...loadout,
    el("div", { class: "pc-id" },
      el("b", {}, !p.bot && profileIcon(p.icon) ? el("span", { class: "pc-pi" }, img(profileIcon(p.icon))) : "",
        p.isMe ? t("common.you") : name, p.tag && !p.isMe ? el("span", { class: "tag" }, ` #${p.tag}`) : ""),
      el("span", { class: "small" }, p.bot ? el("span", { class: "muted" }, t("game.ai")) : p.pending ? el("span", { class: "skel" }) : rankText(p.rank))),
    p.form
      ? el("div", { class: "pc-form" },
          el("b", { class: wrClass(p.form.wins, p.form.games) }, t("game.pct", { n: pct(p.form.wins, p.form.games) })),
          el("span", { class: "muted small" }, t("game.winLoss", { w: p.form.wins, l: p.form.games - p.form.wins })),
          el("div", { class: "dots", title: t("game.last10") }, ...p.form.last.map((w) => el("i", { class: w ? "w" : "" }))))
      : "");

  // Analizi süren oyuncu: yalnız şampiyon ve ad; lig yerinde yanıp sönen boş çubuk.
  if (p.pending) return el("div", { class: "pcard pending" + (p.isMe ? " me" : "") }, top);

  const champName_ = champName[p.championId] || t("common.champion");
  const parts = [];
  if (p.champ) {
    parts.push(el("b", {}, champName_), ` ${t("game.games", { n: p.champ.games })} `,
      el("span", { class: wrClass(p.champ.wins, p.champ.games) }, t("game.pct", { n: pct(p.champ.wins, p.champ.games) })),
      ` · KDA ${p.champ.kda}`);
  } else if (!p.bot) {
    parts.push(el("b", {}, champName_), ` ${t("game.notInRecent")}`);
  }
  if (p.mastery) parts.push(` · ${t("game.mastery", { level: p.mastery.level, points: compactNumber(p.mastery.points) })}`);

  return el("div", { class: "pcard" + (p.isMe ? " me" : "") },
    top,
    parts.length ? el("div", { class: "pc-champ" }, ...parts) : "",
    p.tags && p.tags.length ? el("div", { class: "chips2" }, ...p.tags.map((tg) => el("span", { class: `chip2 ${tg.kind}` }, codeText("tag.", tg.code, tg.params, tg.text)))) : "");
}

function renderAnalysis(res) {
  // Teamfight Tactics: oyuncu analizi yok, yalnız kısa not
  const tft = res.status === "unsupported";
  $("#an-bar").parentElement.hidden = tft;
  $("#an-footer").hidden = tft;
  if (tft) {
    $("#an-loading").hidden = false;
    $("#an-status").textContent = t("game.tftNoAnalysis");
    $("#an-teams").replaceChildren();
    return;
  }
  const loading = res.status === "loading";
  $("#an-loading").hidden = !loading && res.status !== "nodata";
  $("#an-status").textContent =
    res.status === "nodata" ? t("game.noData") : t("game.analyzingProgress", { done: res.done || 0, total: res.total || 10 });
  $("#an-bar").style.width = res.total ? `${(100 * (res.done || 0)) / res.total}%` : "0";
  // Oyuncular hazır oldukça satırlar dolar (sunucu bekleyenleri `pending` ile gönderir; eski sunucu yalnız hazırken).
  if (!res.data || !["ready", "loading"].includes(res.status)) return;
  loadChampions();
  $("#an-teams").replaceChildren(...res.data.teams.map((team, i) => {
    // "Ort. " soluk, lig adı lig renginde ve kalın
    const avg = team.avgRank && !loading
      ? I18N.nodes("game.avg", { rank: el("span", { class: `tier ${team.avgRank.tier}` }, `${tierName(team.avgRank.tier)} ${team.avgRank.division || ""}`.trim()) })
      : [];
    const bans = team.bans && team.bans.length
      ? el("div", { class: "an-bans" }, el("span", { class: "muted small" }, t("cs.bans")), ...team.bans.map((id) => el("img", { src: icon(id), alt: champName[id] || "" })))
      : "";
    return el("div", { class: "an-team " + (i === 0 ? "mine" : "theirs") },
      el("div", { class: "an-team-head" }, el("h3", {}, i === 0 ? t("cs.yourTeam") : t("cs.enemyTeam")), el("span", { class: "muted small" }, ...avg)),
      bans,
      ...team.players.map(playerCard));
  }));
}

async function loadAnalysis() {
  if (analysisBusy || Date.now() < analysisNext) return;
  if (DEMO === "tft-game") { renderAnalysis({ status: "unsupported" }); analysisReady = true; return; }
  analysisBusy = true;
  try {
    const res = await api("/api/analysis" + (TEST_GAME ? `?test=${encodeURIComponent(TEST_GAME)}` : ""));
    renderAnalysis(res);
    analysisReady = res.status === "ready" || res.status === "unsupported";
    if (res.status === "ready") await loadChampions().then(() => renderAnalysis(res)); // şampiyon adları için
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
  if (!runes) return toast(t("runes.loading"));
  try { if (!tree) tree = await api("/api/rune-tree"); } catch { return toast(t("editor.treeFailed")); }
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
  const nameInput = el("input", { value: ed.name, maxlength: "40", placeholder: t("editor.pageName"), dir: "auto" });
  nameInput.oninput = () => (ed.name = nameInput.value);
  const target = el("select");
  if (ed.target == null) target.append(el("option", { value: "" }, t("editor.chooseTarget")));
  if (runes.canAdd) target.append(el("option", { value: "new" }, t("editor.newPage")));
  runes.pages.filter((pg) => pg.isEditable).forEach((pg) => target.append(el("option", { value: pg.id }, pg.name)));
  target.value = ed.target == null ? "" : String(ed.target);
  target.onchange = () => { ed.target = target.value === "new" ? "new" : target.value ? +target.value : null; drawEditor(); };
  const targetName = (runes.pages.find((pg) => pg.id === ed.target) || {}).name || "";
  // Uyarı sadece kullanıcının kendi sayfasının üzerine yazılacaksa (Kumanda sayfası hariç)
  const overwriting = ed.target != null && ed.target !== "new" && ed.target !== ed.source && !targetName.startsWith("Kumanda");

  const children = [
    nameInput,
    el("label", { class: "check" }, t("editor.saveTo"), target),
    overwriting ? el("p", { class: "ed-warn" }, t("editor.overwriteWarn", { name: targetName })) : "",

    el("h4", {}, t("editor.primary", { name: p.name })),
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

    el("h4", {}, t("editor.secondary", { name: s.name })),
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

    el("h4", {}, t("editor.shards")),
    el("div", {},
      ...rowsOf(p, "kStatMod").map((row, i) => el("div", { class: "ed-row" },
        ...row.perks.map((pk) => perkButton(pk, ed.shards[i] === pk.id, "shard", () => (ed.shards[i] = pk.id)))))),

    el("div", { class: "ed-info" }, ...(ed.info
      ? [el("b", {}, ed.info.name), ed.info.desc]
      : [t("editor.hint")])),
    el("div", { class: "ed-save" },
      el("button", { class: "primary big", disabled: "", id: "ed-save-btn", onclick: saveEditor },
        ed.target == null ? t("editor.chooseTargetFirst") : t("editor.save"))),
  ];
  openSheet("editor", t("editor.title"), children);
  $("#ed-save-btn").disabled = !(edValid() && ed.target != null);
  $("#sheet-body").scrollTop = scroll;
}

async function saveEditor() {
  const btn = $("#ed-save-btn");
  if (!edValid() || ed.target == null || isBusy(btn)) return;
  const res = await busy(btn, act("save_page", {
    pageId: ed.target, name: ed.name.trim() || "Kumanda",
    primaryStyleId: ed.primary, subStyleId: ed.sub, selectedPerkIds: edPerkIds(),
  }));
  if (!res.ok) return;
  toast(t("editor.saved"));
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
$("#btn-search").onclick = (e) => busy(e.currentTarget, act(currentLobby && currentLobby.isCustom ? "start_custom" : "search_start"));
$("#btn-change-mode").onclick = () => { pickingMode = true; poll(); };
$("#btn-back-lobby").onclick = () => { pickingMode = false; poll(); };
$("#btn-leave").onclick = () => act("leave_lobby");
$("#btn-searching").onclick = (e) => busy(e.currentTarget, act("search_cancel"));
// Kabul / Reddet: yanıt gelene kadar ikisi birden kilitli
$("#btn-accept").onclick = () => busy([$("#btn-accept"), $("#btn-decline")], act("accept"));
$("#btn-decline").onclick = () => busy([$("#btn-accept"), $("#btn-decline")], act("decline"));
$("#btn-again").onclick = (e) => busy(e.currentTarget, act("play_again"));
$("#cs-quit").onclick = openQuitConfirm;
$("#btn-lock").onclick = (e) => {
  if (csActionId != null && csSelected) busy([e.currentTarget, $("#btn-skip-ban")], act("lock", { actionId: csActionId, championId: csSelected }));
};
$("#cs-search").oninput = drawGrid;
$("#cs-reroll").onclick = (e) => busy(e.currentTarget, act("reroll"));
function setRoleFilter(role) {
  csRole = role;
  document.querySelectorAll("#cs-roles button").forEach((x) => x.classList.toggle("sel", x.dataset.role === role));
}
document.querySelectorAll("#cs-roles button").forEach((b) => {
  b.onclick = () => { setRoleFilter(b.dataset.role); drawGrid(); };
});
// İstemcideki gibi yasak hakkını boş geçmek (-1 = yasak yok)
$("#btn-skip-ban").onclick = () => {
  if (csActionId != null && csType === "ban") busy([$("#btn-skip-ban"), $("#btn-lock")], act("lock", { actionId: csActionId, championId: -1 }));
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
  openSheet("role", t(`lobby.rolePick${slot}`), [
    el("div", { class: "role-list" }, ...roles.map((r) =>
      el("button", { class: "role-opt" + (r === cur ? " sel" : ""), onclick: () => chooseRole(slot, r) },
        el("span", { class: "ri" }, roleIcon(r)),
        el("span", { class: "rn" }, posLabel(r)),
        r === other ? el("span", { class: "tag" }, slot === 1 ? t("lobby.isRole2") : t("lobby.isRole1")) : ""))),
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
// Swiftplay: rol tercihi yerine iki slot (rol + o rolde oynanacak şampiyon)
// ---------------------------------------------------------------------------
let lobbySlots = [];
let lobbySlotChampions = [];

function slotsComplete(lb) {
  const sl = lb.slots || [];
  return sl.length >= 2 && sl.every((x) => LANES.includes(x.position) && x.championId > 0);
}

function renderSlots(lb) {
  const box = $("#slots");
  box.hidden = !lb.quickPlay;
  if (!lb.quickPlay) return;
  lobbySlots = (lb.slots || []).slice(0, 2);
  lobbySlotChampions = lb.slotChampions || [];
  $("#slot-rows").replaceChildren(...lobbySlots.map((sl, i) => {
    const pos = LANES.includes(sl.position) ? sl.position : "UNSELECTED";
    const chosen = sl.championId > 0;
    const name = chosen ? champName[sl.championId] || "" : "";
    return el("div", { class: "slot-row" },
      el("button", { class: "pos-select", id: `slot-role-${i}`, onclick: () => openSlotRolePicker(i) },
        el("span", { class: "ic" }, roleIcon(pos)),
        el("span", { class: "tx" }, el("small", {}, t(`lobby.role${i + 1}`)), el("b", {}, posLabel(pos) || t("common.select"))),
        chevron()),
      el("button", { class: "pos-select slot-champ" + (chosen ? "" : " empty"), id: `slot-champ-${i}`, onclick: () => openSlotChampPicker(i) },
        chosen ? el("img", { src: icon(sl.championId), alt: "" }) : el("span", { class: "ph" }),
        el("span", { class: "tx" }, el("small", {}, t("common.champion")), el("b", {}, chosen ? name : t("common.select"))),
        chevron()));
  }));
}

function chevron() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of Object.entries({ width: 14, height: 14, viewBox: "0 0 24 24", fill: "none", stroke: "#A99C80", "stroke-width": 2, "stroke-linecap": "round", "aria-hidden": "true" })) svg.setAttribute(k, v);
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "m6 9 6 6 6-6");
  svg.append(path);
  return svg;
}

function openSlotRolePicker(i) {
  const cur = (lobbySlots[i] || {}).position;
  const other = (lobbySlots[1 - i] || {}).position;
  openSheet("role", t(`lobby.rolePick${i + 1}`), [
    el("div", { class: "role-list" }, ...LANES.map((r) =>
      el("button", { class: "role-opt" + (r === cur ? " sel" : ""), onclick: () => {
        closeSheet();
        if (r !== cur) act("set_slot", { index: i, position: r });
      } },
        el("span", { class: "ri" }, roleIcon(r)),
        el("span", { class: "rn" }, posLabel(r)),
        r === other ? el("span", { class: "tag" }, i === 0 ? t("lobby.isRole2") : t("lobby.isRole1")) : ""))),
  ]);
}

// Şampiyon: yalnız sahip olunanlar (ücretsiz/kiralık dahil), slotun rolüne göre süzülmüş başlar
function openSlotChampPicker(i) {
  const slot = lobbySlots[i] || {};
  const taken = (lobbySlots[1 - i] || {}).championId;
  const owned = new Set(lobbySlotChampions);
  let role = LANES.includes(slot.position) ? slot.position : "";
  const search = el("input", { type: "search", placeholder: t("cs.search"), autocomplete: "off" });
  const searchBox = el("label", { class: "search" }, svgIcon("search", 15), el("span", { class: "sr" }, t("auto.searchChampion")), search);
  const grid = el("div", { class: "grid", style: "padding-bottom:0" });
  const roles = $("#cs-roles").cloneNode(true);
  roles.removeAttribute("id");
  const mark = () => roles.querySelectorAll("button").forEach((b) => b.classList.toggle("sel", b.dataset.role === role));
  roles.querySelectorAll("button").forEach((b) => { b.onclick = () => { role = b.dataset.role; mark(); draw(); }; });
  mark();
  const draw = () => {
    const term = fold(search.value.trim());
    const list = champList.filter((c) => c.id !== taken && (!owned.size || owned.has(c.id)) &&
      (!term || fold(c.name).includes(term)) && (!role || (c.positions || []).includes(role)));
    if (!list.length) return grid.replaceChildren(el("p", { class: "state-msg muted" }, t("auto.noChampionFound")));
    grid.replaceChildren(...list.map((c) => el("button", { class: "champ" + (c.id === slot.championId ? " sel" : ""), onclick: () => {
      closeSheet();
      if (c.id !== slot.championId) act("set_slot", { index: i, championId: c.id });
    } }, el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))));
  };
  search.oninput = draw;
  openSheet("autochamp", role ? t("lobby.slotPickTitle", { role: posLabel(role) }) : t("lobby.slotChoose"),
    [el("div", { class: "search-row" }, roles, searchBox), grid]);
  draw();
}

// ---------------------------------------------------------------------------
// Davet paneli: önce çevrimiçi arkadaşlar, sonra son oynananlar
// ---------------------------------------------------------------------------
const invited = new Set(); // bu lobide davet edilenler (düğmeyi "Davet edildi" yap)

async function openInvitePanel() {
  openSheet("invite", t("lobby.invite"), [el("p", { class: "muted" }, t("common.loading"))]);
  let friends = [], recent = [];
  try {
    [friends, recent] = await Promise.all([api("/api/friends"), api("/api/recent-players"), loadChampions()]);
  } catch { if (sheetKind === "invite") openSheet("invite", t("lobby.invite"), [el("p", { class: "muted" }, t("invite.loadFailed"))]); return; }
  if (sheetKind !== "invite") return; // panel bu arada kapatıldı
  const inLobby = new Set(((currentLobby && currentLobby.members) || []).map((m) => m.name));
  const online = friends.filter((f) => f.availability !== "offline" && !inLobby.has(f.name));

  const inviteBtn = (id, name, enabled) => {
    const done = invited.has(String(id));
    const b = el("button", { class: done ? "" : "primary", disabled: done || !enabled ? "" : null }, done ? t("invite.invited") : t("social.invite"));
    b.onclick = async () => {
      b.disabled = true;
      const res = await act("invite", { summonerId: id });
      if (res.ok) { invited.add(String(id)); b.textContent = t("invite.invited"); b.className = ""; toast(t("social.invited", { name })); }
      else b.disabled = false;
    };
    return b;
  };

  openSheet("invite", t("lobby.invite"), [
    el("h4", {}, t("invite.onlineFriends", { n: online.length })),
    ...(online.length ? online.map((f) => {
      const st = friendStatus(f);
      return el("div", { class: "frow" },
        avatar(f.icon, f.name, f.availability),
        el("div", { class: "finfo" }, el("b", {}, f.name, f.tag ? el("span", { class: "muted" }, ` #${f.tag}`) : ""), el("span", { class: st.cls || "" }, st.text)),
        el("div", { class: "factions" }, inviteBtn(f.summonerId, f.name, canInviteStatus(f))));
    }) : [el("p", { class: "muted small" }, t("invite.noOnline"))]),
    el("h4", {}, t("invite.recent")),
    ...(recent.length ? recent.map((r) =>
      el("div", { class: "frow" },
        profileIcon(r.icon) || !r.championId ? avatar(r.icon, r.name, null)
          : el("div", { class: "favatar" }, el("img", { src: icon(r.championId), alt: "" })),
        el("div", { class: "finfo" },
          el("b", {}, r.name, r.tag ? el("span", { class: "muted" }, ` #${r.tag}`) : ""),
          el("span", {}, `${champName[r.championId] ? champName[r.championId] + " · " : ""}${r.time ? ago(new Date(r.time).getTime()) : ""}`)),
        el("div", { class: "factions" }, inviteBtn(r.summonerId, r.name, true)))
    ) : [el("p", { class: "muted small" }, t("invite.noRecent"))]),
  ]);
}

// ---------------------------------------------------------------------------
// Özel oyun botları: ekle, zorluk/şampiyon değiştir, çıkar (sadece lobi lideri)
// ---------------------------------------------------------------------------
let botList = null; // eklenebilir bot şampiyonları
let botDifficulty = "RSINTERMEDIATE";

// Bot şampiyonları; yüklenemezse null
async function loadBots() {
  if (!botList) {
    try { botList = await api("/api/bots"); } catch { botList = null; }
  }
  await loadChampions();
  return botList;
}

// Bot rolü: 5 koridor (botlarda "Farketmez" yok); "" = istemci seçsin
const BOT_ROLES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"];
let botRole = "";
function botRoleRow(current, onPick) {
  return el("div", { class: "botrole-row" }, ...BOT_ROLES.map((r) =>
    el("button", { class: "botrole-opt" + (r === current ? " sel" : ""), "aria-label": posLabel(r), title: posLabel(r), onclick: () => onPick(r) },
      roleIcon(r), el("span", {}, posShort(r)))));
}

function difficultyRow(current, onPick) {
  return el("div", { class: "diff-row" }, ...BOT_DIFFICULTIES.map((k) =>
    el("button", { class: "diff-opt" + (k === current ? " sel" : ""), onclick: () => onPick(k) }, diffLabel(k))));
}

const botName = (m) => m.name || t("common.bot");

// Boş yere dokununca: oyuncu mu bot mu?
function openSlotPanel(team) {
  openSheet("slot", team === "200" ? t("bot.addToRed") : t("bot.addToBlue"), [
    el("div", { class: "role-list" },
      el("button", { class: "role-opt", onclick: openInvitePanel }, el("span", { class: "rn" }, t("bot.invitePlayer")), el("span", { class: "tag chev-fwd", "aria-hidden": "true" })),
      el("button", { class: "role-opt", onclick: () => openBotPicker({ team }) }, el("span", { class: "rn" }, t("bot.add")), el("span", { class: "tag chev-fwd", "aria-hidden": "true" }))),
  ]);
}

// Bot şampiyonu seçici: yeni bot ekler ya da var olan botun şampiyonunu değiştirir
async function openBotPicker({ team, bot }) {
  openSheet("botpick", bot ? t("bot.champion") : t("bot.add"), [el("p", { class: "muted" }, t("common.loading"))]);
  const bots = await loadBots();
  if (sheetKind !== "botpick") return;
  if (!bots) {
    return openSheet("botpick", bot ? t("bot.champion") : t("bot.add"),
      [failBox(t("invite.loadFailed"), () => openBotPicker({ team, bot }))]);
  }
  if (!bot) botDifficulty = botDifficulty || "RSINTERMEDIATE";
  const ids = new Set(bots.map((b) => b.id));
  const search = el("input", { type: "search", placeholder: t("auto.searchChampion"), autocomplete: "off" });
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
    const term = fold(search.value.trim());
    const list = champList.filter((c) => ids.has(c.id) && (!term || fold(c.name).includes(term)));
    if (!list.length) return grid.replaceChildren(el("p", { class: "state-msg muted" }, t("lobby.noChampionFound")));
    grid.replaceChildren(...list
      .map((c) => el("button", { class: "champ" + (bot && bot.champion === c.id ? " sel" : ""), onclick: async () => {
        closeSheet();
        await (bot
          ? act("bot_update", { botUuid: bot.botUuid, internalName: bot.internalName, team: bot.team, championId: c.id, difficulty: bot.difficulty, position: bot.botPosition })
          : act("bot_add", { team, championId: c.id, difficulty: botDifficulty, position: botRole }));
      } }, el("img", { src: icon(c.id), alt: "", loading: "lazy" }), el("span", {}, c.name))));
  };
  search.oninput = draw;
  drawDiff();
  drawRole();
  openSheet("botpick", bot ? t("bot.champion") : t("bot.add"), [
    el("h4", {}, t("bot.difficulty")), diffBox,
    ...(bot ? [] : [el("h4", {}, t("bot.roleOptional")), roleBox]),
    search, grid]);
  draw();
}

// Var olan bot: zorluk, şampiyon, çıkar
function openBotPanel(m) {
  const b = { ...m, team: String(m.team || "100") };
  openSheet("bot", t("bot.panelTitle", { name: botName(m) }), [
    el("h4", {}, t("bot.difficulty")),
    difficultyRow(m.difficulty, async (d) => {
      if (d === m.difficulty) return;
      closeSheet();
      await act("bot_update", { botUuid: b.botUuid, internalName: b.internalName, team: b.team, championId: b.champion, difficulty: d, position: b.botPosition });
    }),
    el("h4", {}, t("bot.role")),
    botRoleRow(m.botPosition, async (r) => {
      if (r === m.botPosition) return;
      closeSheet();
      await act("bot_update", { botUuid: b.botUuid, internalName: b.internalName, team: b.team, championId: b.champion, difficulty: b.difficulty, position: r });
    }),
    el("button", { class: "outline-btn", style: "height:46px", onclick: () => openBotPicker({ bot: b }) }, t("bot.changeChampion")),
    el("button", { class: "outline-btn copper", style: "height:46px", onclick: async () => {
      closeSheet();
      await act("bot_remove", { botUuid: b.botUuid, internalName: b.internalName, team: b.team });
    } }, t("bot.remove")),
  ]);
}

// Arkadaş lobiye davet edilebilir mi (oyunda/sırada değilse)
function canInviteStatus(f) {
  return ["chat", "away"].includes(f.availability) && (!f.product || f.product === "league_of_legends") &&
    !["inGame", "championSelect", "inQueue"].includes(f.status) && !!f.summonerId;
}
$("#btn-invite").onclick = openInvitePanel;


$("#offline-retry").onclick = () => poll();
$("#offline-request").onclick = requestAccess;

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
let pollAgain = false;
let pollTimer;
// Bu kodla en az bir kez bağlanıldı mı? Bağlıyken bilgisayardan kesilirse (ör. başka telefon bağlandı)
// uygulamadaki gibi kod silinir, başlangıç ekranına dönülür ve alttan bildirim çıkar.
let connectedOnce = false;
let kickedNotice = false;

function onKicked() {
  connectedOnce = false;
  KEY = null;
  storage.remove("kumanda_key");
  needKey = true;
  kickedNotice = true;
  stopAccessRequest();
}

async function poll() {
  clearTimeout(pollTimer);
  if (DEMO) { render(demoState(DEMO)); return; }
  if (!KEY) needKey = true;
  if (needKey) {
    $("#key-error").textContent = KEY ? t("key.wrong") : "";
    $("#dot").classList.remove("on");
    show("v-key");
    if (kickedNotice) {
      kickedNotice = false;
      toast(t("serverError.PHONE_KICKED"));
    }
    return;
  }
  if (!polling) {
    polling = true;
    try {
      const st = await api("/api/state");
      if (st && st.code === "PHONE_KICKED" && connectedOnce) {
        onKicked();
        polling = false;
        return poll();
      }
      if (st && (st.code === "PHONE_BUSY" || st.code === "PHONE_KICKED")) {
        $("#dot").classList.remove("on");
        showOffline(true, { kind: st.code === "PHONE_KICKED" ? "kicked" : "busy", device: st.params && st.params.device });
      } else {
        stopAccessRequest();
        connectedOnce = true;
        render(st);
      }
    } catch (e) {
      if (needKey) { polling = false; return poll(); }
      $("#dot").classList.remove("on");
      $("#conn-text").textContent = t("profile.noConnection");
      showOffline(true);
    }
    polling = false;
    // Sorgu sürerken yenileme istendi (çoğunlukla bir komuttan sonra): süren sorgu komuttan önceki durumu
    // getirmiş olabilir, beklemeden bir daha sor.
    if (pollAgain) { pollAgain = false; return poll(); }
  } else {
    pollAgain = true;
    return;
  }
  // Gizli sekmede sorgu durur; sekme geri gelince aşağıdaki dinleyici hemen tazeler.
  if (!document.hidden) pollTimer = setTimeout(poll, 1000);
}

// Sayfa arka plandan dönünce hemen güncelle.
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

// ---------------------------------------------------------------------------
// Tasarım önizlemesi (?demo=home|lobby|queue|ready|champ|ban|plan|skin|aram|aram-bench|game|end|tft|tft-game)
// Gerçek istemciye hiçbir komut göndermez.
// ---------------------------------------------------------------------------
function demoState(kind) {
  const base = { connected: true, summoner: { name: t("demo.you"), tag: "EUW", icon: 29 } };
  const lobby = { queueId: 420, queueName: "Ranked Solo/Duo", showPositions: true, pos1: "MIDDLE", pos2: "TOP", isLeader: true, maxTeam: 5, members: [
    { name: "Önizleme", isLeader: true, isMe: true, icon: 29, pos1: "MIDDLE", pos2: "TOP" },
    { name: "Arkadaş", isLeader: false, icon: 4568, pos1: "UTILITY", pos2: "BOTTOM" },
    { name: "Yeni gelen", isLeader: false, pos1: "", pos2: "" },
    { name: "Esnek", isLeader: false, icon: 1, pos1: "FILL", pos2: "UNSELECTED" }] };
  if (kind === "custom") return { ...base, phase: "Lobby", lobby: {
    queueId: 3100, queueName: "Sihirdar Vadisi, özel oyun", queueNameCode: "custom_sr", isCustom: true, showPositions: false, isLeader: true, maxTeam: 5,
    members: [
      { name: "Önizleme", isLeader: true, isMe: true, icon: 29, team: 100 },
      { name: "Lux", bot: true, champion: 99, team: 100, difficulty: "RSINTERMEDIATE", botUuid: "a", botPosition: "UTILITY" },
      { name: "Udyr", bot: true, champion: 77, team: 100, difficulty: "RSBEGINNER", botUuid: "b" },
      { name: "Arkadaş", icon: 4568, team: 200 }, { name: "Karthus", bot: true, champion: 30, team: 200, difficulty: "RSINTRO", botUuid: "c" },
    ] } };
  if (kind === "home") {
    renderQueues([
      { id: 420, name: "Ranked Solo/Duo", group: "Dereceli", groupCode: "ranked" }, { id: 440, name: "Ranked Flex", group: "Dereceli", groupCode: "ranked" },
      { id: 400, name: "Draft Pick", group: "Normal", groupCode: "normal" }, { id: 450, name: "ARAM", group: "ARAM", groupCode: "aram" },
      { id: 1090, name: "Normal (TFT)", group: "Teamfight Tactics", groupCode: "tft" }, { id: 1100, name: "Ranked (TFT)", group: "Teamfight Tactics", groupCode: "tft" },
      { custom: "sr", name: "Sihirdar Vadisi, özel oyun", nameCode: "custom_sr", group: "Özel oyun ve antrenman", groupCode: "custom" },
      { custom: "practice", name: "Antrenman aracı", nameCode: "practice", group: "Özel oyun ve antrenman", groupCode: "custom" },
    ]);
    return { ...base, phase: "None" };
  }
  if (kind === "lobby") return { ...base, phase: "Lobby", lobby };
  if (kind === "penalty") return { ...base, phase: "Lobby", lobby, penalty: {
    queueLockout: { seconds: 272, reason: "QUEUE_DODGER", mine: false, name: lobby.members[1] ? lobby.members[1].name : "" },
    rankedRestriction: { games: 2 }, warnings: [{ type: "PunishmentIncurred", games: 0 }] } };
  if (kind === "queue") return { ...base, phase: "Matchmaking", lobby, search: { timeInQueue: 83, estimate: 140 } };
  if (kind === "ready") return { ...base, phase: "ReadyCheck", lobby, readyCheck: { response: "None", timer: 3 } };
  if (kind === "skin") return {
    ...base, phase: "ChampSelect", champSelect: {
      myAction: null, allowed: null, side: "red", queueName: "Sihirdar Vadisi, özel oyun (seçmeli)", queueNameCode: "custom_draft",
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
        { championId: 86 }, { championId: 0, acting: "pick" }, { championId: 134, bot: true }, { championId: 0 }, { championId: 0 },
      ],
      bans: [157, 238, 555], timerPhase: "BAN_PICK", currentActionType: "pick", timeLeft: 24, timeTotal: 30,
      myChampionId: 103, myPosition: "MIDDLE", spells: [4, 14], skinSelectable: true, skinId: 103101,
    },
  };
  // Yasak sırası (kırmızı vurgular), botlar ve adı gizli rakipler; özel oyun olduğu için "Çık" düğmesi var
  if (kind === "ban") return {
    ...base, phase: "ChampSelect", champSelect: {
      myAction: { id: 2, type: "ban", championId: 157 },
      allowed: [1, 103, 266, 84, 12, 32, 34, 22, 136, 268, 432, 53, 63, 201, 51, 164, 69, 31, 42, 122, 131, 119, 36, 245, 60, 28, 81, 9, 114, 105, 157, 238],
      queueName: "Sihirdar Vadisi, özel oyun (seçmeli)", queueNameCode: "custom_draft", canQuit: true, hasBans: true,
      myTeam: [
        { championId: 0, position: "TOP", name: "Oyuncu1", spells: [4, 12] },
        { championId: 0, position: "MIDDLE", isMe: true, acting: "ban", spells: [4, 14] },
        { championId: 0, position: "BOTTOM", bot: true, spells: [4, 7] },
      ],
      theirTeam: [{ championId: 0, name: "Oyuncu7" }, { championId: 0, bot: true }, { championId: 0, acting: "ban" }],
      bans: [], bansMine: [64], bansTheirs: [], timerPhase: "BAN_PICK", currentActionType: "ban", timeLeft: 27, timeTotal: 30,
      myChampionId: 0, myPosition: "MIDDLE", spells: [4, 14],
    },
  };
  // ARAM: üstte bank ("Kullanılabilir şampiyonlar"), seçimde 2–3 şampiyon kartı ve yeniden zar atma.
  // aram-bench: şampiyon kilitli, bank takasa açık.
  if (kind === "aram" || kind === "aram-bench") {
    const locked = kind === "aram-bench";
    return {
      ...base, phase: "ChampSelect", champSelect: {
        myAction: locked ? null : { id: 7, type: "pick", championId: 0, intent: false },
        allowed: locked ? null : [22, 51, 103, 1, 12, 32], subset: locked ? null : [22, 51, 103], rerollsRemaining: locked ? 0 : 1,
        bench: [{ championId: 72, isPriority: false }, { championId: 254, isPriority: true }, { championId: 14, isPriority: false },
          { championId: 142, isPriority: false }, { championId: 245, isPriority: false }, { championId: 150, isPriority: false }],
        queueName: "ARAM", hasBans: false, side: "red",
        myTeam: [
          { championId: 0, position: "", name: "Arkadaş", acting: locked ? null : "pick", spells: [4, 32] },
          { championId: locked ? 429 : 0, locked, position: "", isMe: true, acting: locked ? null : "pick", spells: [4, 32] },
          { championId: 236, locked: true, position: "", name: "Arkadaş", spells: [4, 32] },
        ],
        theirTeam: [{ championId: 0, acting: locked ? null : "pick" }, { championId: 86, locked: true }, { championId: 0 }],
        bans: [], bansMine: [], bansTheirs: [], timerPhase: locked ? "FINALIZATION" : "BAN_PICK", currentActionType: locked ? null : "pick",
        timeLeft: locked ? 41 : 14, myChampionId: locked ? 429 : 0, myPosition: "", spells: [4, 32],
        skinSelectable: locked, skinId: 0,
      },
    };
  }
  if (kind === "game") return { ...base, phase: "InProgress", game: { loaded: false } };
  // Teamfight Tactics: 8 kişilik lobi (rol yok), oyunda analiz yerine kısa not
  if (kind === "tft") return {
    ...base, phase: "Lobby", lobby: { ...lobby, queueId: 1090, queueName: "Normal (TFT)", tft: true, showPositions: false,
      pos1: "", pos2: "", maxSize: 8, maxTeam: 8, restrictions: [],
      members: lobby.members.slice(0, 2).map((m) => ({ ...m, pos1: "", pos2: "" })) },
  };
  // Swiftplay: rol tercihi yerine iki slot (rol + şampiyon)
  if (kind === "swiftplay") return {
    ...base, phase: "Lobby", lobby: { ...lobby, queueId: 480, queueName: "Swiftplay", showPositions: false, quickPlay: true,
      pos1: "", pos2: "", restrictions: [], slotChampions: [],
      slots: [{ position: "UTILITY", championId: 145, skinId: 145000, spell1: 14, spell2: 4 },
              { position: "JUNGLE", championId: 0, skinId: 0, spell1: 11, spell2: 4 }],
      members: lobby.members.map((m) => ({ ...m, pos1: "", pos2: "" })) },
  };
  if (kind === "tft-game") return { ...base, phase: "InProgress", game: { loaded: true, gameTime: 754, tft: true } };
  if (kind === "end") return { ...base, phase: "EndOfGame" };
  return { connected: false };
}

// Profil > Ayarlar > Dil satırında seçili dilin adı ("Otomatik" = telefonun dili)
function buildLangPicker() {
  $("#profile-lang").textContent = languageLabel();
}

// Dil dosyası yüklenince metinleri yerleştir ve başla
I18N.ready.then(() => {
  I18N.apply();
  $("#key-help").replaceChildren(...I18N.nodes("key.help", { code: el("code", { dir: "ltr" }, "?k=") }));
  buildLangPicker();
  poll();
});
