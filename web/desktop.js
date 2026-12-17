// LoL Kumanda — masaüstü penceresi: eşleştirme QR'ı, durum, yeni kod.
// Sunucunun /api/desktop/* uçlarını kullanır (kod istemez, sadece 127.0.0.1'den çalışır).

(function () {
  const $ = (s) => document.querySelector(s);
  const HEADERS = { "X-Kumanda-Desktop": "1" };
  const POLL_MS = 2000;
  let lastUrl = null;
  let busy = false;

  async function api(method, path, body) {
    const opts = { method, headers: { ...HEADERS }, cache: "no-store" };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(path, opts);
    if (!r.ok) {
      const e = new Error(String(r.status));
      try { e.code = (await r.json()).code; } catch {}
      throw e;
    }
    return r.json();
  }

  let lastWebUrl;

  async function copyWebUrl() {
    const url = $("#web-url").textContent;
    if (!url || url === "—") return;
    try {
      await navigator.clipboard.writeText(url);
    } catch (e) {
      const r = document.createRange();
      r.selectNodeContents($("#web-url"));
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      document.execCommand("copy");
      sel.removeAllRanges();
    }
    toast(t("desktop.web.copied"));
  }

  function render(d) {
    $("#desk-error").textContent = "";
    $("#computer-name").textContent = d.name || "—";

    // QR (sadece içerik değişince yeniden çiz)
    if (d.pairUrl !== lastUrl) {
      const qr = $("#qr");
      if (d.qrSvg) {
        qr.innerHTML = d.qrSvg; // sunucunun segno ile ürettiği SVG
        qr.classList.remove("empty");
      } else {
        qr.textContent = t("desktop.qrUnavailable");
        qr.classList.add("empty");
      }
      if (lastUrl !== null) {
        qr.classList.remove("fresh");
        void qr.offsetWidth;
        qr.classList.add("fresh");
      }
      lastUrl = d.pairUrl;
    }
    $("#no-lan").hidden = !!(d.hosts && d.hosts.length);

    // Tarayıcıdan bağlan: web arayüzünün QR'ı
    if (d.webUrl !== lastWebUrl) {
      const wq = $("#web-qr");
      if (d.webQrSvg) {
        wq.innerHTML = d.webQrSvg; // sunucunun segno ile ürettiği SVG
        wq.classList.remove("empty");
      } else {
        wq.textContent = t("desktop.qrUnavailable");
        wq.classList.add("empty");
      }
      $("#web-url").textContent = d.webUrl || "—";
      $("#btn-copy-web").disabled = !d.webUrl;
      lastWebUrl = d.webUrl;
    }

    const s = d.connected ? d.summoner : null;
    statusLine($("#st-client"), d.connected ? (s ? "desktop.clientConnectedAs" : "desktop.clientConnected") : "desktop.clientClosed",
      s && s.name, s && s.tag ? `#${s.tag}` : "");
    $("#st-client-dot").className = "dot " + (d.connected ? "on" : "off");
    const ph = d.phone;
    statusLine($("#st-phones"), ph ? "desktop.phoneConnected" : "desktop.noPhones",
      ph && ph.name, ph && ph.web ? `(${t("desktop.browser")})` : "");
    $("#st-phones-dot").className = "dot " + (ph ? "on" : "dim");
    $("#btn-disconnect").hidden = !ph;
    renderPairRequest(d.pairRequests || []);
    renderAutostart(d.autostart);
    $("#push").hidden = !d.pushUi;
    renderVersion(d);
  }

  // "Bilgisayar açılınca başlat": bu kopya kendini kaydedemiyorsa (kaynaktan çalışıyor, eski sunucu) gizli.
  let autostartBusy = false;
  function renderAutostart(a) {
    $("#autostart").hidden = !(a && a.available);
    if (a && !autostartBusy) $("#autostart-box").checked = !!a.enabled;
  }

  async function setAutostart(enabled) {
    autostartBusy = true;
    try {
      const a = await api("POST", "/api/desktop/autostart", { enabled });
      $("#autostart-box").checked = !!a.enabled;
    } catch {
      $("#autostart-box").checked = !enabled;
      $("#desk-error").textContent = t("desktop.serverError");
    } finally {
      autostartBusy = false;
    }
  }

  // Küçük sürüm satırı; güncelleme indirildiyse / kuruluyorsa kısa durum.
  function renderVersion(d) {
    const u = d.update;
    const note = !u || !u.version ? ""
      : u.state === "ready" ? t("desktop.updateReady", { version: u.version })
        : u.state === "installing" ? t("desktop.updating", { version: u.version })
          : u.state === "available" ? t("desktop.updateAvailable", { version: u.version })
            : "";
    $("#app-version").textContent = d.version ? `v${d.version}` + (note ? ` · ${note}` : "") : "";
    renderUpdateBanner(u);
  }

  // İndirme ve kurulum sırasında üstte görünen şerit. "available" (kendini güncelleyemiyor) ve "idle" şerit açmaz.
  function renderUpdateBanner(u) {
    const banner = $("#update-banner");
    const state = u && u.state;
    const busy = state === "downloading" || state === "ready" || state === "installing"
      || (state === "checking" && u.requested);
    banner.hidden = !busy;
    if (!busy) return;
    const known = state === "downloading" && typeof u.progress === "number";
    const text = state === "checking" ? t("desktop.updateChecking")
      : state === "downloading" ? t("desktop.updateDownloading", { version: u.version || "" })
        : state === "ready" ? t("desktop.updateReady", { version: u.version || "" })
          : t("desktop.updateInstalling", { version: u.version || "" });
    $("#update-text").textContent = text + (known ? ` ${u.progress}%` : "");
    $("#update-track").className = "update-track" + (known || state === "ready" ? "" : " flow");
    $("#update-bar").style.width = known ? `${u.progress}%` : state === "ready" ? "100%" : "";
  }

  // "Etiket: <b>ad</b> ek" (ad yoksa yalnız etiket); metinler textContent ile, HTML olarak değil.
  function statusLine(el, key, name, extra) {
    el.textContent = t(key);
    el.title = "";
    if (!name) return;
    el.append(": ");
    const b = document.createElement("b");
    b.textContent = name;
    el.append(b);
    if (extra) {
      const m = document.createElement("span");
      m.className = "muted-2";
      m.textContent = ` ${extra}`;
      el.append(m);
    }
    el.title = el.textContent; // "…" ile kısalırsa tamamı üzerine gelince görünür
  }

  // Telefondan eşleşme isteği: en eski bekleyen istek gösterilir; karar verilince sıradaki gelir.
  let pairReqId = null;

  function renderPairRequest(list) {
    const r = list[0];
    const box = $("#pair-req");
    if (!r) {
      box.hidden = true;
      pairReqId = null;
      return;
    }
    if (r.id === pairReqId && $("#pair-req-replaces").textContent === (r.replaces ? t("desktop.pairReq.replaces", { device: r.replaces }) : "")) return;
    pairReqId = r.id;
    const text = $("#pair-req-text");
    text.textContent = "";
    const name = document.createElement("b");
    name.textContent = r.device;
    const [before, after] = t("desktop.pairReq.text", { device: "\u0000" }).split("\u0000");
    text.append(before || "", name, after || "");
    // Kod karşılaştırması yok: istek yalnız bağlı bir telefon varken gelir; tek soruluk onay.
    const rep = $("#pair-req-replaces");
    rep.hidden = !r.replaces;
    rep.textContent = r.replaces ? t("desktop.pairReq.replaces", { device: r.replaces }) : "";
    box.hidden = false;
    $("#pair-req-yes").focus();
  }

  async function disconnectPhone() {
    busy = true;
    try {
      render(await api("POST", "/api/desktop/phone-disconnect", {}));
      toast(t("desktop.disconnected"));
    } catch { /* bir sonraki yoklamada güncellenir */ }
    busy = false;
  }

  async function decidePair(allow) {
    if (!pairReqId) return;
    const id = pairReqId;
    $("#pair-req").hidden = true;
    busy = true;
    try {
      render(await api("POST", "/api/desktop/pair-decide", { id, allow }));
      toast(t(allow ? "desktop.pairReq.allowed" : "desktop.pairReq.denied"));
    } catch {
      toast(t("desktop.pairReq.expired"));
    } finally {
      busy = false;
    }
  }

  async function poll() {
    try {
      if (!busy) render(await api("GET", "/api/desktop/info"));
    } catch {
      $("#desk-error").textContent = t("desktop.serverError");
    }
    setTimeout(poll, POLL_MS);
  }

  function toast(text) {
    const el = $("#toast");
    el.textContent = text;
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.hidden = true; }, 4000);
  }

  function confirmBox(open) {
    $("#confirm").hidden = !open;
    if (open) $("#confirm-no").focus();
  }

  async function rotate() {
    confirmBox(false);
    busy = true;
    try {
      render(await api("POST", "/api/desktop/rotate-key"));
      toast(t("desktop.newKeyDone"));
    } catch {
      $("#desk-error").textContent = t("desktop.serverError");
    } finally {
      busy = false;
    }
  }

  function buildLangPicker() {
    const sel = $("#lang-select");
    // "Otomatik (Türkçe)": sistem dilinin kendi adıyla
    const opts = [new Option(t("desktop.languageAuto", { lang: I18N.LOCALES[I18N.auto] || I18N.auto }), "")];
    for (const [code, name] of Object.entries(I18N.LOCALES)) {
      const o = new Option(name, code);
      o.lang = code.replace("_", "-");
      opts.push(o);
    }
    sel.replaceChildren(...opts);
    sel.value = I18N.saved || "";
    sel.onchange = () => I18N.setLocale(sel.value || null);
  }

  // ---------- Bildirimler (iPhone, APNs anahtarı) ----------
  // .p8 dosyasının metni sadece "Kaydet"te sunucuya (127.0.0.1) gider; ekranda gösterilmez.
  const PUSH_POLL_MS = 5000;
  const PUSH_ERRORS = {
    PUSH_BAD_IDS: "desktop.push.badIds",
    PUSH_BAD_KEY_FILE: "desktop.push.badKey",
    PUSH_NEED_KEY_FILE: "desktop.push.needFile",
    PUSH_DEPS_MISSING: "desktop.push.statusDeps",
    PUSH_NOT_CONFIGURED: "desktop.push.notConfigured",
    PUSH_NO_DEVICES: "desktop.push.noDevicesShort",
  };
  let pushKeyText = null; // seçilen dosyanın içeriği (kaydedilene kadar bellekte)
  let pushIdsTouched = false;
  let pushBusy = false;

  function pushMsg(text, kind) {
    const el = $("#push-msg");
    el.textContent = text || "";
    el.className = "small push-msg" + (kind ? " " + kind : "");
  }

  function pushErrorText(e) {
    const key = e && PUSH_ERRORS[e.code];
    return key ? t(key) : t("desktop.serverError");
  }

  function timeOf(epoch) {
    try {
      return new Date(epoch * 1000).toLocaleTimeString(document.documentElement.lang, { hour: "2-digit", minute: "2-digit" });
    } catch { return ""; }
  }

  function renderPush(d) {
    const deps = d.depsMissing && d.depsMissing.length;
    let state, dot;
    if (deps) { state = t("desktop.push.statusDeps"); dot = "off"; }
    else if (!d.configured) { state = t("desktop.push.statusOff"); dot = "dim"; }
    else if (d.lastError) { state = t("desktop.push.statusError"); dot = "off"; }
    else { state = t("desktop.push.statusOn"); dot = "on"; }
    $("#push-state").textContent = state;
    $("#push-dot").className = "dot " + dot;

    if (!pushIdsTouched) {
      $("#push-key-id").value = d.keyId || "";
      $("#push-team-id").value = d.teamId || "";
    }
    if (pushKeyText === null) {
      $("#push-file").textContent = d.hasKey ? t("desktop.push.keyStored", { keyId: d.keyId || "" }) : t("desktop.push.noFile");
    }
    $("#push-clear").hidden = !d.hasKey;

    const list = $("#push-devices");
    const items = (d.devices || []).map((dev) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "dev-name";
      name.textContent = dev.name || "iPhone";
      const meta = document.createElement("span");
      meta.className = "dev-meta";
      const on = ["ready_check", "ban_turn", "pick_turn", "game_start"].filter((e) => dev.events && dev.events[e]);
      meta.textContent = [t(`desktop.push.env.${dev.env}`),
        on.length ? on.map((e) => t(`desktop.push.ev.${e}`)).join(", ") : t("desktop.push.allOff")].join(" · ");
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "dev-remove";
      rm.textContent = "×";
      rm.title = t("desktop.push.removeDevice");
      rm.setAttribute("aria-label", t("desktop.push.removeDevice"));
      rm.onclick = () => pushCall("/api/desktop/push/remove-device", { id: dev.id });
      li.append(name, meta, rm);
      return li;
    });
    if (!items.length) {
      const li = document.createElement("li");
      li.className = "empty";
      li.textContent = t("desktop.push.noDevices");
      items.push(li);
    }
    list.replaceChildren(...items);
    $("#push-test").disabled = !d.configured || !(d.devices || []).length;

    // Kalıcı hata (ör. 403 InvalidProviderToken) ayrı satırda; anahtarın içeriği asla değil
    if (d.lastError && !$("#push-msg").textContent) {
      const reason = [d.lastError.status, d.lastError.reason].filter(Boolean).join(" ");
      pushMsg(t("desktop.push.lastError", { reason, time: timeOf(d.lastError.time) }), "bad");
    }
  }

  // Tanılama: sunucu telemetri adresi biliyorsa (yayına alındıysa) bölüm görünür.
  async function diagRefresh() {
    try {
      const d = await api("GET", "/api/desktop/telemetry");
      $("#diag").hidden = !d.active;
      $("#diag-errors").checked = !!d.errors;
      $("#diag-perf").checked = !!d.perf;
    } catch { /* eski sunucu: bölüm gizli kalır */ }
  }

  async function diagSet(key, value) {
    try {
      const d = await api("POST", "/api/desktop/telemetry", { [key]: value });
      $("#diag-errors").checked = !!d.errors;
      $("#diag-perf").checked = !!d.perf;
    } catch { diagRefresh(); }
  }

  async function pushRefresh() {
    try {
      if (!pushBusy) renderPush(await api("GET", "/api/desktop/push"));
    } catch { /* ana durum satırı sunucu hatasını zaten gösteriyor */ }
  }

  function pushLoop() {
    if (!$("#push").hidden) pushRefresh(); // gizliyken (normal kullanıcı) sorgulama yok
    // Kapalıyken sadece başlıktaki durum için seyrek; açıkken cihaz listesi için daha sık
    setTimeout(pushLoop, $("#push").open ? PUSH_POLL_MS : PUSH_POLL_MS * 3);
  }

  async function pushCall(path, body, okText) {
    pushBusy = true;
    try {
      const d = await api("POST", path, body || {});
      renderPush(d.status || d);
      if (okText) pushMsg(okText, "good");
      return d;
    } catch (e) {
      pushMsg(pushErrorText(e), "bad");
      return null;
    } finally {
      pushBusy = false;
    }
  }

  async function pushSave() {
    const body = { keyId: $("#push-key-id").value.trim(), teamId: $("#push-team-id").value.trim() };
    if (pushKeyText !== null) body.p8 = pushKeyText;
    const d = await pushCall("/api/desktop/push/config", body, t("desktop.push.saved"));
    if (d) {
      pushKeyText = null;
      pushIdsTouched = false;
      $("#push-file-input").value = "";
      renderPush(d);
    }
  }

  async function pushTest() {
    pushMsg(t("desktop.push.testSending"));
    $("#push-test").disabled = true;
    const d = await pushCall("/api/desktop/push/test", {});
    if (!d) return;
    const results = d.results || [];
    const ok = results.filter((r) => r.ok).length;
    const bad = results.filter((r) => !r.ok);
    if (!bad.length) pushMsg(t("desktop.push.testSent", { n: ok }), "good");
    else {
      const reason = bad.map((r) => `${r.name || "iPhone"}: ${[r.status, r.reason].filter(Boolean).join(" ")}`).join("; ");
      pushMsg(t("desktop.push.testFailed", { reason }), "bad");
    }
  }

  function pushInit() {
    const input = $("#push-file-input");
    $("#push-pick").onclick = () => input.click();
    input.onchange = () => {
      const f = input.files && input.files[0];
      if (!f) return;
      if (f.size > 16 * 1024) { pushMsg(t("desktop.push.badKey"), "bad"); return; }
      const reader = new FileReader();
      reader.onload = () => {
        pushKeyText = String(reader.result || "");
        $("#push-file").textContent = f.name;
        pushMsg("");
        // AuthKey_<KEYID>.p8: Key ID'yi dosya adından doldur
        const m = /^AuthKey_([A-Z0-9]{10})\.p8$/i.exec(f.name);
        if (m && !$("#push-key-id").value) {
          $("#push-key-id").value = m[1].toUpperCase();
          pushIdsTouched = true;
        }
      };
      reader.onerror = () => pushMsg(t("desktop.push.badKey"), "bad");
      reader.readAsText(f);
    };
    for (const id of ["#push-key-id", "#push-team-id"]) {
      $(id).addEventListener("input", () => { pushIdsTouched = true; });
    }
    $("#push-save").onclick = pushSave;
    $("#push-clear").onclick = () => {
      pushKeyText = null;
      pushIdsTouched = false;
      pushCall("/api/desktop/push/clear", {}, t("desktop.push.removed"));
    };
    $("#push-test").onclick = pushTest;
    $("#push").addEventListener("toggle", () => { if ($("#push").open) pushRefresh(); });
    pushLoop();
    $("#diag-errors").onchange = (e) => diagSet("errors", e.target.checked);
    $("#diag-perf").onchange = (e) => diagSet("perf", e.target.checked);
    diagRefresh();
  }

  // Masaüstü penceresi içeriğe göre boyutlanır (pywebview); tarayıcıda hiçbir şey yapmaz.
  let fitQueued = false;
  let lastFit = 0;
  function fitWindow() {
    if (fitQueued) return;
    fitQueued = true;
    requestAnimationFrame(() => {
      fitQueued = false;
      const api = window.pywebview && window.pywebview.api;
      if (!api || !api.fit) return;
      // Doğal yükseklik: gövdenin "en az ekran boyu" kuralı geçici olarak kaldırılıp ölçülür.
      const body = document.body;
      body.style.minHeight = "0";
      const content = Math.ceil(body.getBoundingClientRect().height);
      body.style.minHeight = "";
      if (Math.abs(content - lastFit) < 2 && Math.abs(content - window.innerHeight) < 2) return;
      lastFit = content;
      api.fit(content, window.innerHeight);
    });
  }
  window.addEventListener("pywebviewready", fitWindow);
  window.addEventListener("resize", fitWindow);
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(fitWindow);
    document.addEventListener("DOMContentLoaded", () => {
      for (const el of document.querySelectorAll(".desk-head, .desk-main > *")) ro.observe(el);
    });
  }
  document.addEventListener("toggle", fitWindow, true);

  I18N.ready.then(() => {
    I18N.apply();
    buildLangPicker();
    pushInit();
    $("#btn-new-key").onclick = () => confirmBox(true);
    $("#confirm-no").onclick = () => confirmBox(false);
    $("#confirm-yes").onclick = rotate;
    $("#confirm").onclick = (e) => { if (e.target.id === "confirm") confirmBox(false); };
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") confirmBox(false); });
    $("#btn-copy-web").onclick = copyWebUrl;
    $("#autostart-box").onchange = (e) => setAutostart(e.target.checked);
    $("#pair-req-yes").onclick = () => decidePair(true);
    $("#btn-disconnect").onclick = disconnectPhone;
    $("#pair-req-no").onclick = () => decidePair(false);
    // "Tarayıcıdan bağlan" açık/kapalı durumu hatırlanır
    const web = $("#web");
    try { web.open = localStorage.getItem("kumanda.webOpen") === "1"; } catch (e) { /* depolama yok */ }
    web.addEventListener("toggle", () => {
      try { localStorage.setItem("kumanda.webOpen", web.open ? "1" : "0"); } catch (e) { /* depolama yok */ }
    });
    poll();
    fitWindow();
  });
})();
