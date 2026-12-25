import { assert, assertEquals, assertThrows } from "jsr:@std/assert@1";
import { assertion, buildFcmActivity, buildFcmNotify, FcmBadRequest, isFcmToken, mapFcmError, parseServiceAccount } from "./fcm.ts";
import { handle } from "./main.ts";

// Shape of a real FCM registration token (not a real one).
const token = "cXyZ12AbCd_-:" + "A1b2C3d4E5".repeat(14);
const now = 1_800_000_000;

Deno.test("fcm: token format", () => {
  assert(isFcmToken(token));
  assert(!isFcmToken("ab".repeat(32).slice(0, 60)));
  assert(!isFcmToken(token + " "));
  assert(!isFcmToken(token + "/"));
});

Deno.test("fcm notify: data-only, high priority, fixed vocabulary", () => {
  const m = buildFcmNotify({ platform: "android", token, event: "pick_turn", host: "192.168.1.4:8765", seconds: 27, dedupe: "12" });
  assertEquals(m.data, {
    k: "1", type: "notify", event: "pick_turn", host: "192.168.1.4:8765", dedupe: "12", auto: "0", seconds: "27",
  });
  assertEquals(m.android, { priority: "HIGH", ttl: "60s" });
  for (const v of Object.values(m.data)) assertEquals(typeof v, "string");
  assertEquals(buildFcmNotify({ token, event: "push_test" }).android.ttl, "300s");
});

Deno.test("fcm notify: rejects unknown events, free text and bad tokens", () => {
  assertThrows(() => buildFcmNotify({ token, event: "hello" }), FcmBadRequest);
  assertThrows(() => buildFcmNotify({ token: "abc", event: "ready_check" }), FcmBadRequest);
  assertThrows(() => buildFcmNotify({ token, event: "ready_check", host: "x".repeat(65) }), FcmBadRequest);
  assertThrows(() => buildFcmNotify({ token, event: "ready_check", dedupe: "a\nb" }), FcmBadRequest);
});

Deno.test("fcm activity: state as strings, start becomes update, priority follows alert", () => {
  const state = { phase: "found", since: now - 100, deadline: now + 10, queue: "Ranked Solo/Duo", champion: "", auto: false };
  const m = buildFcmActivity({ token, event: "update", state, alert: true }, now);
  assertEquals(m.data, {
    k: "1", type: "activity", event: "update", phase: "found", since: String(now - 100), queue: "Ranked Solo/Duo",
    champion: "", auto: "0", alert: "1", deadline: String(now + 10),
  });
  assertEquals(m.android.priority, "HIGH");
  assertEquals(buildFcmActivity({ token, event: "update", state: { ...state, phase: "queue" } }, now).android.priority, "NORMAL");
  const urgent = buildFcmActivity({ token, event: "update", urgent: true, state: { ...state, phase: "locked" } }, now);
  assertEquals([urgent.android.priority, urgent.data.alert], ["HIGH", "0"]);
  // FCM lets 20 collapsible messages per burst through: only a moved timer may carry a collapse key.
  assertEquals([m.android.collapse_key, urgent.android.collapse_key], [undefined, undefined]);
  assertEquals(buildFcmActivity({ token, event: "update", state: { ...state, phase: "queue" } }, now).android.collapse_key, "activity");
  assertEquals(buildFcmActivity({ token, event: "update", alert: true, state: { ...state, phase: "loading" } }, now).data.phase, "loading");
  assertEquals(buildFcmActivity({ token, event: "start", state }, now).data.event, "update");
  const end = buildFcmActivity({ token, event: "end", state: { ...state, phase: "started" }, dismiss: now }, now);
  assertEquals([end.data.event, end.data.dismiss, end.android.priority], ["end", String(now), "HIGH"]);
});

Deno.test("fcm activity: rejects unknown phases and out-of-range times", () => {
  const ok = { phase: "queue", since: now, queue: "", champion: "" };
  assertThrows(() => buildFcmActivity({ token, event: "update", state: { ...ok, phase: "x" } }, now), FcmBadRequest);
  assertThrows(() => buildFcmActivity({ token, event: "update", state: { ...ok, since: now - 90000 } }, now), FcmBadRequest);
  assertThrows(() => buildFcmActivity({ token, event: "update", state: { ...ok, deadline: now + 7200 } }, now), FcmBadRequest);
  assertThrows(() => buildFcmActivity({ token, event: "pause", state: ok }, now), FcmBadRequest);
});

Deno.test("fcm errors map to what the desktop understands", () => {
  const e = (status: string, errorCode?: string, message = "") => ({
    error: { status, message, details: errorCode ? [{ "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", errorCode }] : [] },
  });
  assertEquals(mapFcmError(404, e("NOT_FOUND", "UNREGISTERED")), { status: 410, reason: "Unregistered" });
  assertEquals(
    mapFcmError(400, e("INVALID_ARGUMENT", "INVALID_ARGUMENT", "The registration token is not a valid FCM registration token")),
    { status: 400, reason: "BadDeviceToken" },
  );
  // A bad payload must not delete the device.
  assertEquals(mapFcmError(400, e("INVALID_ARGUMENT", "INVALID_ARGUMENT", "Invalid value at 'message.data'")).reason, "INVALID_ARGUMENT");
  assertEquals(mapFcmError(401, e("UNAUTHENTICATED")).status, 403);
  assertEquals(mapFcmError(429, e("RESOURCE_EXHAUSTED", "QUOTA_EXCEEDED")), { status: 429, reason: "QUOTA_EXCEEDED" });
});

Deno.test("fcm: service account parsing and RS256 assertion", async () => {
  assertEquals(parseServiceAccount(undefined), undefined);
  assertEquals(parseServiceAccount("{"), undefined);
  assertEquals(parseServiceAccount('{"project_id":"p"}'), undefined);
  const pair = await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  );
  const pkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", pair.privateKey));
  const pem = `-----BEGIN PRIVATE KEY-----\n${btoa(String.fromCharCode(...pkcs8))}\n-----END PRIVATE KEY-----\n`;
  const sa = parseServiceAccount(JSON.stringify({ project_id: "p", client_email: "relay@p.iam.gserviceaccount.com", private_key: pem }))!;
  const jwt = await assertion(sa, now);
  const [h, c, sig] = jwt.split(".");
  const dec = (x: string) => JSON.parse(atob(x.replace(/-/g, "+").replace(/_/g, "/")));
  assertEquals(dec(h), { alg: "RS256", typ: "JWT" });
  assertEquals(dec(c), {
    iss: "relay@p.iam.gserviceaccount.com",
    scope: "https://www.googleapis.com/auth/firebase.messaging",
    aud: "https://oauth2.googleapis.com/token",
    iat: now,
    exp: now + 3600,
  });
  const raw = Uint8Array.from(atob(sig.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - sig.length % 4) % 4)), (x) => x.charCodeAt(0));
  assert(await crypto.subtle.verify("RSASSA-PKCS1-v1_5", pair.publicKey, raw, new TextEncoder().encode(`${h}.${c}`)));
});

Deno.test("http: android requests are inert without FCM_SERVICE_ACCOUNT, bad fields are 400", async () => {
  const post = (path: string, body: unknown) =>
    handle(new Request("https://relay.test" + path, { method: "POST", body: JSON.stringify(body) }), "10.0.0.1");
  const r = await post("/v1/notify", { platform: "android", token, event: "ready_check" });
  assertEquals(r.status, 503);
  assertEquals(await r.json(), { error: "fcm-unconfigured" });
  const bad = await post("/v1/notify", { platform: "android", token: "short", event: "ready_check" });
  assertEquals(bad.status, 400);
  assertEquals((await bad.json()).field, "token");
});
