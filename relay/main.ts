// Kumanda push relay: forwards match-found / your-turn notifications and Live Activity updates from the
// Kumanda desktop app to Apple Push Notification service (APNs), so the developer's APNs key never ships
// to users' computers.
//
// Privacy: stateless. Nothing is stored or logged; each request is turned into an APNs request and forgotten.
// The relay builds every payload itself from a small fixed vocabulary (localization keys, phase names), so it
// cannot be used to send arbitrary text to a device.
//
// Runs on Cloudflare Workers (relay/worker.ts, free plan) or any Deno host:
// `deno run --allow-net --allow-env relay/main.ts`.
// Environment: APNS_KEY_P8 (contents of the .p8 file), APNS_KEY_ID, APNS_TEAM_ID, APNS_BUNDLE_ID
// (default com.duhanayan.kumanda), PORT (Deno only, default 8000). Android (FCM, relay/fcm.ts): FCM_SERVICE_ACCOUNT.
import { buildFcmActivity, buildFcmNotify, FcmBadRequest, sendFcm } from "./fcm.ts";

const HOSTS = { production: "https://api.push.apple.com", sandbox: "https://api.sandbox.push.apple.com" } as const;
type Env = keyof typeof HOSTS;

// Configuration source: Deno.env on Deno, the Worker's `env` bindings on Cloudflare (see worker.ts).
let readEnv: (name: string) => string | undefined = (name) =>
  typeof Deno !== "undefined" ? Deno.env.get(name) : undefined;
export function configure(source: Record<string, unknown>) {
  readEnv = (name) => (typeof source[name] === "string" ? (source[name] as string) : undefined);
}
const bundle = () => readEnv("APNS_BUNDLE_ID") ?? "com.duhanayan.kumanda";

// Same localization keys as kumanda_apns.py and the iOS app's Localizable.strings.
const LOC: Record<string, [string, string, string]> = {
  ready_check: ["PUSH_READY_CHECK_TITLE", "PUSH_READY_CHECK_BODY", "PUSH_READY_CHECK_BODY_AUTO"],
  ban_turn: ["PUSH_BAN_TURN_TITLE", "PUSH_BAN_TURN_BODY", "PUSH_BAN_TURN_BODY_AUTO"],
  pick_turn: ["PUSH_PICK_TURN_TITLE", "PUSH_PICK_TURN_BODY", "PUSH_PICK_TURN_BODY_AUTO"],
  push_test: ["PUSH_TEST_TITLE", "PUSH_TEST_BODY", "PUSH_TEST_BODY"],
  game_start: ["PUSH_GAME_START_TITLE", "PUSH_GAME_START_BODY", "PUSH_GAME_START_BODY"],
};
const CATEGORIES: Record<string, string> = { ready_check: "READY_CHECK", ban_turn: "TURN", pick_turn: "TURN" };
// Live Activity phases (KumandaActivityAttributes.ContentState.phase in the iOS widget extension).
const PHASES = new Set(["queue", "found", "accepted", "ban", "pick", "waiting", "locked", "finalizing", "loading", "started"]);
// Live Activity alerts per phase: [title, body, body in auto mode]. "started" (game started) and "loading" (loading
// screen, apps from 1.7.3) have no auto text.
const ACTIVITY_LOC: Record<string, [string, string, string]> = {
  found: LOC.ready_check,
  ban: LOC.ban_turn,
  pick: LOC.pick_turn,
  started: LOC.game_start,
  loading: ["PUSH_GAME_LOADING_TITLE", "PUSH_GAME_LOADING_BODY", "PUSH_GAME_LOADING_BODY"],
};

export class BadRequest extends Error {}

const isToken = (v: unknown): v is string => typeof v === "string" && /^[0-9a-fA-F]{32,512}$/.test(v);
const isEnv = (v: unknown): v is Env => v === "production" || v === "sandbox";
const shortText = (v: unknown, max: number) =>
  typeof v === "string" && v.length <= max && !/[\u0000-\u001f]/.test(v) ? v : undefined;
const intIn = (v: unknown, lo: number, hi: number) =>
  typeof v === "number" && Number.isInteger(v) && v >= lo && v <= hi ? v : undefined;

export type ApnsRequest = { env: Env; token: string; headers: Record<string, string>; body: string };

/** POST /v1/notify → an alert push. */
export function buildNotify(b: Record<string, unknown>, now = Date.now() / 1000): ApnsRequest {
  if (!isToken(b.token) || !isEnv(b.env)) throw new BadRequest("token/env");
  const event = String(b.event);
  const loc = LOC[event];
  if (!loc) throw new BadRequest("event");
  const auto = b.auto === true;
  const seconds = intIn(b.seconds, 0, 600);
  const host = shortText(b.host ?? "", 64);
  const dedupe = shortText(b.dedupe ?? "", 40);
  if (host === undefined || dedupe === undefined) throw new BadRequest("host/dedupe");
  const args = seconds !== undefined && !auto && (event === "ban_turn" || event === "pick_turn") ? [String(seconds)] : [];
  const aps: Record<string, unknown> = {
    alert: { "title-loc-key": loc[0], "loc-key": auto ? loc[2] : loc[1], "loc-args": args },
    sound: shortText(b.sound, 40) && /^[\w.-]+$/.test(String(b.sound)) ? b.sound : "default",
    // Game started is informational: it doesn't break through Focus.
    "interruption-level": event === "push_test" || event === "game_start" ? "active" : "time-sensitive",
    "thread-id": "kumanda",
  };
  if (CATEGORIES[event]) aps.category = CATEGORIES[event];
  const ttl = event === "push_test" ? 300 : 60;
  return {
    env: b.env,
    token: b.token,
    headers: {
      "apns-push-type": "alert",
      "apns-priority": "10",
      "apns-topic": bundle(),
      "apns-collapse-id": `${event}-${dedupe}`.slice(0, 64),
      "apns-expiration": String(Math.floor(now) + ttl),
    },
    body: JSON.stringify({ aps, kumanda: { event, host } }),
  };
}

/** Validated Live Activity content state (must match the Swift ContentState). */
function contentState(s: unknown, now: number) {
  if (typeof s !== "object" || s === null) throw new BadRequest("state");
  const o = s as Record<string, unknown>;
  const phase = String(o.phase);
  if (!PHASES.has(phase)) throw new BadRequest("phase");
  const since = intIn(o.since, now - 86400, now + 60);
  const deadline = o.deadline === undefined || o.deadline === null ? undefined : intIn(o.deadline, now - 600, now + 3600);
  const queue = shortText(o.queue ?? "", 48);
  const champion = shortText(o.champion ?? "", 32);
  const auto = o.auto === true;
  if (since === undefined || queue === undefined || champion === undefined || (o.deadline != null && deadline === undefined)) {
    throw new BadRequest("state fields");
  }
  const out: Record<string, unknown> = { phase, since, queue, champion, auto };
  if (deadline !== undefined) out.deadline = deadline;
  return out;
}

/** Until when the content is current (then iOS shows "not updating" and the timer stops): 30 s after the
 *  countdown ends, 1 min for "accepted", 30 min otherwise. Same rule as kumanda_apns.activity_stale_date and
 *  the app's LiveActivityBridge.staleDate. */
export function staleDate(cs: Record<string, unknown>, t: number): number {
  if (typeof cs.deadline === "number") return Math.max(cs.deadline, t) + 30;
  return t + (cs.phase === "accepted" ? 60 : 30 * 60);
}

/** When an ended activity leaves the screen: the desktop's time, or now if that time has just passed (its clock is
 *  behind ours, or the request took a second: "dismiss now" must not fall back to the 30 s default). */
export function dismissAt(v: unknown, t: number): number | undefined {
  if (typeof v === "number" && Number.isFinite(v) && v < t && v >= t - 3600) return t;
  return intIn(v, t, t + 4 * 3600);
}

/** POST /v1/activity → a Live Activity push: event update | end, or start (push-to-start token). */
export function buildActivity(b: Record<string, unknown>, now = Date.now() / 1000): ApnsRequest {
  if (!isToken(b.token) || !isEnv(b.env)) throw new BadRequest("token/env");
  const event = String(b.event);
  if (!["update", "end", "start"].includes(event)) throw new BadRequest("event");
  const t = Math.floor(now);
  const aps: Record<string, unknown> = { timestamp: t, event, "content-state": contentState(b.state, now) };
  const endPhase = String((b.state as Record<string, unknown> | undefined)?.phase);
  if (event === "end") aps["dismissal-date"] = dismissAt(b.dismiss, t) ?? t + (endPhase === "started" ? 60 : 30);
  else aps["stale-date"] = staleDate(aps["content-state"] as Record<string, unknown>, t);
  if (event === "start") {
    aps["attributes-type"] = "KumandaActivityAttributes";
    aps.attributes = { host: shortText(b.host ?? "", 64) ?? "" };
  }
  // Optional alert when the phase changes to something that needs the player (match found, your turn): it
  // expands the Dynamic Island / lights the Lock Screen. Silent, because the separate alert push already rings.
  const cs = aps["content-state"] as Record<string, unknown>;
  const loc = b.alert === true ? ACTIVITY_LOC[String(cs.phase)] : undefined;
  if (loc) {
    const left = typeof cs.deadline === "number" ? Math.max(0, cs.deadline - t) : 0;
    const body = cs.auto === true ? loc[2] : loc[1];
    const alert: Record<string, unknown> = { title: { "loc-key": loc[0] }, body: { "loc-key": body, "loc-args": [String(left)] } };
    // Game started has no separate alert push, so the activity itself plays the sound.
    if (cs.phase === "started") alert.sound = "default";
    aps.alert = alert;
  }
  // Push-to-start carries an alert (Apple's examples always do; an iPhone 11 on iOS 18 ignored a start without
  // one). Silent, title only: a key every app version has. Same as kumanda_apns.START_ALERT.
  if (event === "start" && !aps.alert) aps.alert = { title: { "loc-key": "PUSH_TEST_TITLE" }, body: "" };
  return {
    env: b.env,
    token: b.token,
    headers: {
      "apns-push-type": "liveactivity",
      // A new phase (`urgent`, sent by desktops from 1.7.5) or an alert must not wait: APNs delivers priority 5
      // "when it suits the phone", and a locked phone kept showing the previous phase.
      "apns-priority": b.alert === true || b.urgent === true || event !== "update" ? "10" : "5",
      "apns-topic": `${bundle()}.push-type.liveactivity`,
      "apns-expiration": String(t + 120),
    },
    body: JSON.stringify({ aps }),
  };
}

// ---------------------------------------------------------------------------------------------------------
// APNs provider token (ES256 JWT), cached for 40 minutes as Apple asks (refresh between 20 and 60 minutes).
// ---------------------------------------------------------------------------------------------------------
const b64url = (data: ArrayBuffer | Uint8Array | string) => {
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : new Uint8Array(data);
  let s = "";
  for (const x of bytes) s += String.fromCharCode(x);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
};

let signingKey: CryptoKey | undefined;
let cached: { jwt: string; at: number } | undefined;

async function providerToken(now = Date.now() / 1000): Promise<string> {
  if (cached && now - cached.at < 40 * 60) return cached.jwt;
  const pem = readEnv("APNS_KEY_P8"), kid = readEnv("APNS_KEY_ID"), iss = readEnv("APNS_TEAM_ID");
  if (!pem || !kid || !iss) throw new Error("relay not configured");
  if (!signingKey) {
    const der = Uint8Array.from(atob(pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "")), (c) => c.charCodeAt(0));
    signingKey = await crypto.subtle.importKey("pkcs8", der, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  }
  const iat = Math.floor(now);
  const head = b64url(JSON.stringify({ alg: "ES256", kid })), claims = b64url(JSON.stringify({ iss, iat }));
  const sig = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, signingKey, new TextEncoder().encode(`${head}.${claims}`));
  cached = { jwt: `${head}.${claims}.${b64url(sig)}`, at: iat };
  return cached.jwt;
}

// ---------------------------------------------------------------------------------------------------------
// Best-effort abuse limits (per isolate): 40 requests per minute per device token, 300 per IP.
// ---------------------------------------------------------------------------------------------------------
const windows = new Map<string, { start: number; n: number }>();
export function allow(key: string, limit: number, now = Date.now()): boolean {
  const w = windows.get(key);
  if (!w || now - w.start > 60_000) {
    if (windows.size > 50_000) windows.clear();
    windows.set(key, { start: now, n: 1 });
    return true;
  }
  w.n += 1;
  return w.n <= limit;
}

async function send(req: ApnsRequest): Promise<Response> {
  const jwt = await providerToken();
  const r = await fetch(`${HOSTS[req.env]}/3/device/${req.token}`, {
    method: "POST",
    headers: { ...req.headers, authorization: `bearer ${jwt}`, "content-type": "application/json" },
    body: req.body,
  });
  let reason = "";
  if (r.status !== 200) {
    try {
      reason = (await r.json()).reason ?? "";
    } catch { /* empty body */ }
    if (r.status === 403 && (reason === "ExpiredProviderToken" || reason === "InvalidProviderToken")) cached = undefined;
  } else {
    await r.body?.cancel();
  }
  // 410 / BadDeviceToken tell the desktop app to forget this token.
  return Response.json({ status: r.status, reason }, { status: r.status === 200 ? 200 : 502 });
}

export async function handle(request: Request, ip = "?"): Promise<Response> {
  const url = new URL(request.url);
  if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/health")) {
    return new Response("kumanda push relay\n");
  }
  if (request.method !== "POST" || !["/v1/notify", "/v1/activity"].includes(url.pathname)) {
    return new Response("not found\n", { status: 404 });
  }
  if (!allow(`ip:${ip}`, 300)) return Response.json({ error: "rate" }, { status: 429 });
  const text = await request.text();
  if (text.length > 4096) return Response.json({ error: "size" }, { status: 413 });
  let body: Record<string, unknown>;
  try {
    body = JSON.parse(text);
    if (typeof body !== "object" || body === null) throw new Error();
  } catch {
    return Response.json({ error: "json" }, { status: 400 });
  }
  try {
    // Android phones: same requests with platform "android", sent through Firebase Cloud Messaging.
    if (body.platform === "android") {
      const msg = url.pathname === "/v1/notify" ? buildFcmNotify(body) : buildFcmActivity(body);
      if (!allow(`tok:${msg.token}`, 40)) return Response.json({ error: "rate" }, { status: 429 });
      return await sendFcm(msg, readEnv("FCM_SERVICE_ACCOUNT"));
    }
    const req = url.pathname === "/v1/notify" ? buildNotify(body) : buildActivity(body);
    if (!allow(`tok:${req.token}`, 40)) return Response.json({ error: "rate" }, { status: 429 });
    return await send(req);
  } catch (e) {
    if (e instanceof BadRequest || e instanceof FcmBadRequest) return Response.json({ error: "bad request", field: e.message }, { status: 400 });
    return Response.json({ error: "relay" }, { status: 503 });
  }
}

if (typeof Deno !== "undefined" && import.meta.main) {
  Deno.serve({ port: Number(Deno.env.get("PORT") ?? 8000) }, (req, info) =>
    handle(req, (info.remoteAddr as Deno.NetAddr).hostname));
}
