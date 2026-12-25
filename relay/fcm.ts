// Android path of the push relay: the same /v1/notify and /v1/activity requests with `platform: "android"` are
// sent through Firebase Cloud Messaging (HTTP v1) instead of APNs.
//
// Messages are data-only and high priority (normal for silent Live Activity-style updates). The Android app builds
// the notification text itself from its own localized resources (kumanda-app PushPayload.kt), so the relay still
// only forwards a fixed vocabulary: event names, phase names, numbers, and the short host/queue/champion strings
// the APNs path already carries.
//
// Configuration (Worker secret): FCM_SERVICE_ACCOUNT = the service account JSON key of the Firebase project
// (needs the "Firebase Cloud Messaging API Admin" role). Without it the Android path answers 503
// {"error": "fcm-unconfigured"} and nothing else changes.

export class FcmBadRequest extends Error {}

const EVENTS = new Set(["ready_check", "ban_turn", "pick_turn", "push_test", "game_start"]);
const PHASES = new Set(["queue", "found", "accepted", "ban", "pick", "waiting", "locked", "finalizing", "loading", "started"]);

/** FCM registration tokens: URL-safe text, ~150-200 characters today; no fixed format is documented. */
export const isFcmToken = (v: unknown): v is string => typeof v === "string" && /^[A-Za-z0-9_:\-]{100,4096}$/.test(v);

const shortText = (v: unknown, max: number) =>
  typeof v === "string" && v.length <= max && !/[\u0000-\u001f]/.test(v) ? v : undefined;
const intIn = (v: unknown, lo: number, hi: number) =>
  typeof v === "number" && Number.isInteger(v) && v >= lo && v <= hi ? v : undefined;

export type FcmMessage = { token: string; data: Record<string, string>; android: Record<string, unknown> };

/** POST /v1/notify with platform "android" → an alert, shown by the app on the event's sound channel. */
export function buildFcmNotify(b: Record<string, unknown>): FcmMessage {
  if (!isFcmToken(b.token)) throw new FcmBadRequest("token");
  const event = String(b.event);
  if (!EVENTS.has(event)) throw new FcmBadRequest("event");
  const host = shortText(b.host ?? "", 64);
  const dedupe = shortText(b.dedupe ?? "", 40);
  if (host === undefined || dedupe === undefined) throw new FcmBadRequest("host/dedupe");
  const data: Record<string, string> = { k: "1", type: "notify", event, host, dedupe, auto: b.auto === true ? "1" : "0" };
  const seconds = intIn(b.seconds, 0, 600);
  if (seconds !== undefined) data.seconds = String(seconds);
  return {
    token: b.token,
    data,
    // No collapse key: FCM lets only 20 collapsible messages through per app and device in a burst and then one
    // every 3 minutes (firebase.google.com/docs/cloud-messaging/throttling-and-quotas). A second match in a row
    // ran into that: "your pick" and everything after it never reached the phone (seen 2026-12-25).
    android: { priority: "HIGH", ttl: event === "push_test" ? "300s" : "60s" },
  };
}

/** POST /v1/activity with platform "android" → an update / end of the app's ongoing notification. */
export function buildFcmActivity(b: Record<string, unknown>, now = Date.now() / 1000): FcmMessage {
  if (!isFcmToken(b.token)) throw new FcmBadRequest("token");
  const event = String(b.event);
  if (!["update", "end", "start"].includes(event)) throw new FcmBadRequest("event");
  const s = b.state;
  if (typeof s !== "object" || s === null) throw new FcmBadRequest("state");
  const o = s as Record<string, unknown>;
  const phase = String(o.phase);
  if (!PHASES.has(phase)) throw new FcmBadRequest("phase");
  const since = intIn(o.since, now - 86400, now + 60);
  const deadline = o.deadline == null ? undefined : intIn(o.deadline, now - 600, now + 3600);
  const queue = shortText(o.queue ?? "", 48);
  const champion = shortText(o.champion ?? "", 32);
  if (since === undefined || queue === undefined || champion === undefined || (o.deadline != null && deadline === undefined)) {
    throw new FcmBadRequest("state fields");
  }
  const alert = b.alert === true;
  // Android has no push-to-start limit: "start" is an update.
  const data: Record<string, string> = {
    k: "1",
    type: "activity",
    event: event === "start" ? "update" : event,
    phase,
    since: String(since),
    queue,
    champion,
    auto: o.auto === true ? "1" : "0",
    alert: alert ? "1" : "0",
  };
  if (deadline !== undefined) data.deadline = String(deadline);
  const t = Math.floor(now);
  // A time that has just passed means "now" (same rule as main.ts dismissAt).
  const dismiss = typeof b.dismiss === "number" && b.dismiss < t && b.dismiss >= t - 3600 ? t : intIn(b.dismiss, t, t + 4 * 3600);
  if (dismiss !== undefined) data.dismiss = String(dismiss);
  const atOnce = alert || b.urgent === true || event !== "update";
  return {
    token: b.token,
    data,
    // A timer that moved inside the same phase may wait for the phone to wake up; alerts, a new phase (`urgent`) and
    // the end go out at once (same rule as APNs priority).
    // Only a moved timer inside the same phase is collapsible (and may be held back by FCM's limit of 20 collapsible
    // messages per burst, see buildFcmNotify): a new phase, an alert and the end must always get through.
    android: atOnce ? { priority: "HIGH", ttl: "120s" } : { priority: "NORMAL", ttl: "120s", collapse_key: "activity" },
  };
}

// ---------------------------------------------------------------------------------------------------------
// OAuth 2.0 access token from the service account (RS256 JWT → oauth2.googleapis.com), cached for 50 minutes.
// ---------------------------------------------------------------------------------------------------------
type ServiceAccount = { project_id: string; client_email: string; private_key: string; token_uri?: string };

const b64url = (data: ArrayBuffer | Uint8Array | string) => {
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : new Uint8Array(data);
  let s = "";
  for (const x of bytes) s += String.fromCharCode(x);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
};

export function parseServiceAccount(raw: string | undefined): ServiceAccount | undefined {
  if (!raw) return undefined;
  try {
    const j = JSON.parse(raw);
    if (typeof j.project_id === "string" && typeof j.client_email === "string" && typeof j.private_key === "string") {
      return j;
    }
  } catch { /* fall through */ }
  return undefined;
}

let cachedAccess: { token: string; at: number; email: string } | undefined;

/** The signed JWT assertion for the token request (exported for tests). */
export async function assertion(sa: ServiceAccount, now = Date.now() / 1000): Promise<string> {
  const der = Uint8Array.from(
    atob(sa.private_key.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "")),
    (c) => c.charCodeAt(0),
  );
  const key = await crypto.subtle.importKey("pkcs8", der, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
  const iat = Math.floor(now);
  const head = b64url(JSON.stringify({ alg: "RS256", typ: "JWT" }));
  const claims = b64url(JSON.stringify({
    iss: sa.client_email,
    scope: "https://www.googleapis.com/auth/firebase.messaging",
    aud: sa.token_uri ?? "https://oauth2.googleapis.com/token",
    iat,
    exp: iat + 3600,
  }));
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(`${head}.${claims}`));
  return `${head}.${claims}.${b64url(sig)}`;
}

async function accessToken(sa: ServiceAccount, now = Date.now() / 1000): Promise<string> {
  if (cachedAccess && cachedAccess.email === sa.client_email && now - cachedAccess.at < 50 * 60) return cachedAccess.token;
  const r = await fetch(sa.token_uri ?? "https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
      assertion: await assertion(sa, now),
    }),
  });
  if (!r.ok) {
    await r.body?.cancel();
    throw new Error(`fcm auth ${r.status}`);
  }
  const j = await r.json();
  cachedAccess = { token: String(j.access_token), at: now, email: sa.client_email };
  return cachedAccess.token;
}

/**
 * FCM error → the `{status, reason}` the desktop already understands (kumanda_apns.is_dead_token):
 * UNREGISTERED / a bad token → 410 / 400 BadDeviceToken (the desktop forgets the device), auth → 403.
 */
export function mapFcmError(status: number, body: unknown): { status: number; reason: string } {
  const err = (body as { error?: { status?: string; message?: string; details?: { errorCode?: string }[] } })?.error;
  const code = err?.details?.find((d) => d?.errorCode)?.errorCode ?? err?.status ?? "";
  if (code === "UNREGISTERED" || status === 404) return { status: 410, reason: "Unregistered" };
  if (code === "INVALID_ARGUMENT" && /registration token/i.test(err?.message ?? "")) {
    return { status: 400, reason: "BadDeviceToken" };
  }
  if (code === "SENDER_ID_MISMATCH") return { status: 400, reason: "BadDeviceToken" };
  if (status === 401 || status === 403 || code === "THIRD_PARTY_AUTH_ERROR") {
    cachedAccess = undefined;
    return { status: 403, reason: code || "FcmAuth" };
  }
  return { status, reason: code || "Fcm" };
}

export async function sendFcm(msg: FcmMessage, rawAccount: string | undefined): Promise<Response> {
  const sa = parseServiceAccount(rawAccount);
  if (!sa) return Response.json({ error: "fcm-unconfigured" }, { status: 503 });
  const token = await accessToken(sa);
  const r = await fetch(`https://fcm.googleapis.com/v1/projects/${sa.project_id}/messages:send`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify({ message: msg }),
  });
  if (r.status === 200) {
    await r.body?.cancel();
    return Response.json({ status: 200, reason: "" });
  }
  let body: unknown = undefined;
  try {
    body = await r.json();
  } catch { /* empty body */ }
  const mapped = mapFcmError(r.status, body);
  return Response.json(mapped, { status: 502 });
}
