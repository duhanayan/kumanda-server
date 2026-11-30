// LoL Kumanda — masaüstü penceresi: eşleştirme QR'ı, durum, yeni kod.
// Sunucunun /api/desktop/* uçlarını kullanır (kod istemez, sadece 127.0.0.1'den çalışır).

(function () {
  const $ = (s) => document.querySelector(s);
  const HEADERS = { "X-Kumanda-Desktop": "1" };
  const POLL_MS = 2000;
  let lastUrl = null;
  let busy = false;

  async function api(method, path) {
    const r = await fetch(path, { method, headers: HEADERS, cache: "no-store" });
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  }

  function phaseName(phase) {
    const key = `gamePhase.${phase}`;
    return I18N.has(key) ? t(key) : phase;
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

    $("#manual-addr").textContent = d.hosts && d.hosts.length ? d.hosts.map((h) => `${h}:${d.port}`).join("  ·  ") : "—";
    $("#manual-key").textContent = d.key || "—";

    $("#st-client").textContent = t(d.connected ? "desktop.clientConnected" : "desktop.clientClosed");
    $("#st-client-dot").className = "dot " + (d.connected ? "on" : "off");
    $("#st-phones").textContent = d.phones > 0 ? t("desktop.phones", { n: d.phones }) : t("desktop.noPhones");
    $("#st-phones-dot").className = "dot " + (d.phones > 0 ? "on" : "dim");
    $("#st-phase").textContent = d.connected ? phaseName(d.phase || "None") : "—";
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
    const opts = [new Option(t("desktop.languageAuto"), "")];
    for (const [code, name] of Object.entries(I18N.LOCALES)) {
      const o = new Option(name, code);
      o.lang = code.replace("_", "-");
      opts.push(o);
    }
    sel.replaceChildren(...opts);
    sel.value = I18N.saved || "";
    sel.onchange = () => I18N.setLocale(sel.value || null);
  }

  I18N.ready.then(() => {
    I18N.apply();
    buildLangPicker();
    $("#btn-new-key").onclick = () => confirmBox(true);
    $("#confirm-no").onclick = () => confirmBox(false);
    $("#confirm-yes").onclick = rotate;
    $("#confirm").onclick = (e) => { if (e.target.id === "confirm") confirmBox(false); };
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") confirmBox(false); });
    $("#btn-open-web").onclick = () => api("POST", "/api/desktop/open-web").catch(() => {
      $("#desk-error").textContent = t("desktop.serverError");
    });
    poll();
  });
})();
