// LoL Kumanda - language support
// Language files live in web/i18n/<locale>.js; only the active language's file is loaded.
// The default language is the device language; a language picked in the Profile tab is saved on the device.

(function () {
  // Languages League of Legends supports (with their native names)
  const LOCALES = {
    tr_TR: "Türkçe",
    en_US: "English",
    de_DE: "Deutsch",
    fr_FR: "Français",
    es_ES: "Español (España)",
    es_MX: "Español (Latinoamérica)",
    it_IT: "Italiano",
    pt_BR: "Português (Brasil)",
    pl_PL: "Polski",
    ro_RO: "Română",
    hu_HU: "Magyar",
    cs_CZ: "Čeština",
    el_GR: "Ελληνικά",
    ru_RU: "Русский",
    ja_JP: "日本語",
    ko_KR: "한국어",
    zh_CN: "简体中文",
    zh_TW: "繁體中文",
    th_TH: "ไทย",
    vi_VN: "Tiếng Việt",
    id_ID: "Bahasa Indonesia",
    ar_AE: "العربية",
  };
  const RTL = new Set(["ar_AE"]);
  const STORE_KEY = "kumanda_lang";
  // With "Client language" selected: the League client's last known language (so it does not flip while the client is closed)
  const CLIENT = "client";
  const CLIENT_KEY = "kumanda_client_lang";
  const FALLBACK = "en_US";

  const store = {
    get() { try { return localStorage.getItem(STORE_KEY); } catch { return null; } },
    set(v) { try { v ? localStorage.setItem(STORE_KEY, v) : localStorage.removeItem(STORE_KEY); } catch {} },
  };

  // Browser language tag (e.g. "pt-PT", "es-419", "zh-Hant-HK") → closest supported language
  function matchTag(tag) {
    const parts = String(tag || "").replace(/_/g, "-").split("-");
    const lang = (parts[0] || "").toLowerCase();
    const rest = parts.slice(1).map((p) => p.toUpperCase());
    if (!lang) return null;
    if (lang === "zh") {
      if (rest.includes("HANT") || rest.some((r) => ["TW", "HK", "MO"].includes(r))) return "zh_TW";
      return "zh_CN";
    }
    if (lang === "es") {
      if (!rest.length || rest.includes("ES")) return "es_ES";
      return "es_MX"; // Latin Amerika (es-419, es-MX, es-AR…)
    }
    const exact = rest.length && Object.keys(LOCALES).find((l) => l.toLowerCase() === `${lang}_${rest[rest.length - 1]}`.toLowerCase());
    if (exact) return exact;
    return Object.keys(LOCALES).find((l) => l.split("_")[0] === lang) || null;
  }

  function phoneLocale() {
    const tags = (navigator.languages && navigator.languages.length) ? navigator.languages : [navigator.language];
    for (const tag of tags) {
      const m = matchTag(tag);
      if (m) return m;
    }
    return FALLBACK;
  }

  const saved = store.get();
  const auto = phoneLocale(); // language used when "Device language" is selected
  const clientSaved = (() => { try { return localStorage.getItem(CLIENT_KEY); } catch { return null; } })();
  const followClient = saved === CLIENT;
  const locale = saved && LOCALES[saved] ? saved
    : followClient && clientSaved && LOCALES[clientSaved] ? clientSaved : auto;
  const lang = locale.replace("_", "-"); // BCP 47 (date/number format, sorting)
  const rtl = RTL.has(locale);
  const strings = {};
  let plural = null;
  try { plural = new Intl.PluralRules(lang); } catch {}

  document.documentElement.lang = lang;
  document.documentElement.dir = rtl ? "rtl" : "ltr";

  function lookup(key) {
    return Object.prototype.hasOwnProperty.call(strings, key) ? strings[key] : undefined;
  }

  // t("lobby.teamCount", {n: 3, max: 5}). Plural forms: {one: "…", other: "…"} (by params.n)
  function t(key, params) {
    let v = lookup(key);
    if (v == null) return key;
    if (typeof v === "object") {
      const n = params && params.n != null ? Number(params.n) : 0;
      const cat = plural ? plural.select(n) : (n === 1 ? "one" : "other");
      v = v[cat] != null ? v[cat] : v.other;
    }
    if (!params) return v;
    return String(v).replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m));
  }

  const has = (key) => lookup(key) != null;

  // Puts DOM nodes into the text's {placeholder} slots: nodes("key.help", {code: el("code", {}, "?k=")})
  function nodes(key, parts) {
    const text = t(key);
    const out = [];
    let last = 0;
    text.replace(/\{(\w+)\}/g, (m, k, i) => {
      out.push(text.slice(last, i));
      out.push(parts && parts[k] != null ? parts[k] : m);
      last = i + m.length;
      return m;
    });
    out.push(text.slice(last));
    return out.filter((x) => x !== "");
  }

  // Static texts in index.html: data-i18n="key", data-i18n-attr="aria-label:key;placeholder:key"
  function apply(root) {
    (root || document).querySelectorAll("[data-i18n]").forEach((e) => { e.textContent = t(e.dataset.i18n); });
    (root || document).querySelectorAll("[data-i18n-attr]").forEach((e) => {
      e.dataset.i18nAttr.split(";").forEach((pair) => {
        const [attr, key] = pair.split(":").map((x) => x.trim());
        if (attr && key) e.setAttribute(attr, t(key));
      });
    });
    document.title = t("app.title");
  }

  function register(loc, dict) {
    if (loc === locale || !Object.keys(strings).length) Object.assign(strings, dict);
  }

  function load(loc) {
    return new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = `i18n/${loc}.js`;
      s.onload = resolve;
      s.onerror = reject;
      document.head.append(s);
    });
  }

  // Load the active language file; fall back to English if missing
  const ready = load(locale)
    .catch(() => (locale !== FALLBACK ? load(FALLBACK) : null))
    .catch(() => null)
    .then(() => { document.documentElement.classList.remove("i18n-loading"); });

  // Save the chosen language (null = device language, "client" = client language) and reload the page
  function setLocale(loc) {
    store.set(loc === CLIENT || (loc && LOCALES[loc]) ? loc : null);
    location.reload();
  }

  // Client language reported by the server (e.g. "tr_TR"): remembered; applied if "Client language" is selected and it changed.
  function noteClientLocale(tag) {
    const m = tag ? matchTag(tag) : null;
    if (!m || m === clientSaved) return;
    try { localStorage.setItem(CLIENT_KEY, m); } catch {}
    if (followClient && m !== locale) location.reload();
  }

  window.I18N = { LOCALES, CLIENT, locale, auto, lang, rtl, followClient, saved: saved && LOCALES[saved] ? saved : null,
    t, has, nodes, apply, register, ready, setLocale, noteClientLocale };
  window.t = t;
})();
