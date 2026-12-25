import { assert, assertEquals, assertThrows } from "jsr:@std/assert@1";
import { allow, BadRequest, buildActivity, buildNotify, handle } from "./main.ts";

const token = "ab".repeat(32);
const now = 1_800_000_000;

Deno.test("notify: builds the same localized alert as the desktop sender", () => {
  const r = buildNotify({ token, env: "sandbox", event: "pick_turn", host: "DUHAN-PC", seconds: 27, dedupe: "12" }, now);
  const body = JSON.parse(r.body);
  assertEquals(body.aps.alert, { "title-loc-key": "PUSH_PICK_TURN_TITLE", "loc-key": "PUSH_PICK_TURN_BODY", "loc-args": ["27"] });
  assertEquals(body.aps.category, "TURN");
  assertEquals(body.kumanda, { event: "pick_turn", host: "DUHAN-PC" });
  assertEquals(r.headers["apns-push-type"], "alert");
  assertEquals(r.headers["apns-topic"], "com.duhanayan.kumanda");
  assertEquals(r.headers["apns-collapse-id"], "pick_turn-12");
  assertEquals(r.headers["apns-expiration"], String(now + 60));
});

Deno.test("notify: auto mode uses the auto text and no countdown", () => {
  const body = JSON.parse(buildNotify({ token, env: "production", event: "ban_turn", auto: true, seconds: 20 }, now).body);
  assertEquals(body.aps.alert["loc-key"], "PUSH_BAN_TURN_BODY_AUTO");
  assertEquals(body.aps.alert["loc-args"], []);
});

Deno.test("notify: passes a bundled sound name, falls back to default otherwise", () => {
  const sound = (v: unknown) => JSON.parse(buildNotify({ token, env: "sandbox", event: "ready_check", sound: v }, now).body).aps.sound;
  assertEquals(sound("kumanda_match.caf"), "kumanda_match.caf");
  assertEquals(sound(undefined), "default");
  assertEquals(sound("../x y.caf"), "default");
});

Deno.test("notify: rejects free text, bad tokens and unknown events", () => {
  assertThrows(() => buildNotify({ token, env: "sandbox", event: "hello" }), BadRequest);
  assertThrows(() => buildNotify({ token: "zz", env: "sandbox", event: "ready_check" }), BadRequest);
  assertThrows(() => buildNotify({ token, env: "dev", event: "ready_check" }), BadRequest);
  assertThrows(() => buildNotify({ token, env: "sandbox", event: "ready_check", host: "x".repeat(65) }), BadRequest);
  assertThrows(() => buildNotify({ token, env: "sandbox", event: "ready_check", host: "a\nb" }), BadRequest);
});

Deno.test("activity: update with a validated content state", () => {
  const r = buildActivity({ token, env: "sandbox", event: "update",
    state: { phase: "queue", since: now - 30, queue: "Ranked Solo/Duo" } }, now);
  const aps = JSON.parse(r.body).aps;
  assertEquals(aps.event, "update");
  assertEquals(aps["content-state"], { phase: "queue", since: now - 30, queue: "Ranked Solo/Duo", champion: "", auto: false });
  assertEquals(r.headers["apns-push-type"], "liveactivity");
  assertEquals(r.headers["apns-topic"], "com.duhanayan.kumanda.push-type.liveactivity");
  assertEquals(r.headers["apns-priority"], "5");
  // A new phase (desktop 1.7.5 and later mark it) does not wait for the phone to feel like it.
  const urgent = buildActivity({ token, env: "sandbox", event: "update", urgent: true,
    state: { phase: "locked", since: now - 30, queue: "Ranked Solo/Duo" } }, now);
  assertEquals(urgent.headers["apns-priority"], "10");
  assertEquals(JSON.parse(urgent.body).aps.alert, undefined);
});

Deno.test("activity: loading screen step, alert without auto text", () => {
  const r = buildActivity({ token, env: "sandbox", event: "update", alert: true, urgent: true,
    state: { phase: "loading", since: now - 90, queue: "Ranked Solo/Duo", champion: "Ahri", auto: true } }, now);
  const aps = JSON.parse(r.body).aps;
  assertEquals(aps["content-state"].phase, "loading");
  assertEquals(aps.alert, { title: { "loc-key": "PUSH_GAME_LOADING_TITLE" }, body: { "loc-key": "PUSH_GAME_LOADING_BODY", "loc-args": ["0"] } });
  assertEquals(r.headers["apns-priority"], "10");
});

Deno.test("activity: alert only for phases that need the player", () => {
  const found = JSON.parse(buildActivity({ token, env: "sandbox", event: "update", alert: true,
    state: { phase: "found", since: now, deadline: now + 10 } }, now).body).aps;
  assertEquals(found.alert.title["loc-key"], "PUSH_READY_CHECK_TITLE");
  const q = JSON.parse(buildActivity({ token, env: "sandbox", event: "update", alert: true,
    state: { phase: "queue", since: now } }, now).body).aps;
  assert(!("alert" in q));
});

Deno.test("notify: game start is a plain, non time-sensitive alert", () => {
  const aps = JSON.parse(buildNotify({ token, env: "sandbox", event: "game_start", auto: true, seconds: 5 }, now).body).aps;
  assertEquals(aps.alert, { "title-loc-key": "PUSH_GAME_START_TITLE", "loc-key": "PUSH_GAME_START_BODY", "loc-args": [] });
  assertEquals(aps["interruption-level"], "active");
  assert(!("category" in aps));
});

Deno.test("activity: game started alerts with sound, no auto text, and stays 60 s after the end", () => {
  const up = JSON.parse(buildActivity({ token, env: "sandbox", event: "update", alert: true,
    state: { phase: "started", since: now - 100, queue: "Ranked Solo/Duo", auto: true } }, now).body).aps;
  assertEquals(up.alert, { title: { "loc-key": "PUSH_GAME_START_TITLE" },
    body: { "loc-key": "PUSH_GAME_START_BODY", "loc-args": ["0"] }, sound: "default" });
  const end = JSON.parse(buildActivity({ token, env: "sandbox", event: "end",
    state: { phase: "started", since: now - 100 } }, now).body).aps;
  assertEquals(end["dismissal-date"], now + 60);
  assertEquals(end["content-state"].phase, "started");
  // Match found stays silent: the separate alert push rings.
  const found = JSON.parse(buildActivity({ token, env: "sandbox", event: "update", alert: true,
    state: { phase: "found", since: now, deadline: now + 10 } }, now).body).aps;
  assert(!("sound" in found.alert));
});

Deno.test("activity: a dismiss time that has just passed means now", () => {
  const st = { phase: "found", since: now - 30, deadline: now + 5, queue: "Ranked Solo/Duo" };
  const at = (dismiss: number) => JSON.parse(buildActivity({ token, env: "sandbox", event: "end", state: st, dismiss }, now).body).aps["dismissal-date"];
  assertEquals([at(now - 1), at(now), at(now + 2), at(now - 7200)], [now, now, now + 2, now + 30]);
});

Deno.test("activity: end gets a dismissal date, start carries attributes", () => {
  const end = JSON.parse(buildActivity({ token, env: "sandbox", event: "end", state: { phase: "locked", since: now } }, now).body).aps;
  assertEquals(end["dismissal-date"], now + 30);
  const start = JSON.parse(buildActivity({ token, env: "sandbox", event: "start", host: "PC",
    state: { phase: "queue", since: now } }, now).body).aps;
  assertEquals(start["attributes-type"], "KumandaActivityAttributes");
  assertEquals(start.attributes, { host: "PC" });
});

Deno.test("activity: stale date on update/start, none on end", () => {
  const aps = (event: string, state: Record<string, unknown>) =>
    JSON.parse(buildActivity({ token, env: "sandbox", event, state: { since: now, ...state } }, now).body).aps;
  assertEquals(aps("update", { phase: "queue" })["stale-date"], now + 1800);
  assertEquals(aps("update", { phase: "accepted" })["stale-date"], now + 60);
  assertEquals(aps("update", { phase: "found", deadline: now + 10 })["stale-date"], now + 40);
  assertEquals(aps("start", { phase: "pick", deadline: now + 20 })["stale-date"], now + 50);
  assert(!("stale-date" in aps("end", { phase: "locked" })));
});

Deno.test("activity: rejects unknown phases and out-of-range times", () => {
  assertThrows(() => buildActivity({ token, env: "sandbox", event: "update", state: { phase: "ingame", since: now } }, now), BadRequest);
  assertThrows(() => buildActivity({ token, env: "sandbox", event: "update", state: { phase: "queue", since: now + 9999 } }, now), BadRequest);
});

Deno.test("rate limit per key per minute", () => {
  for (let i = 0; i < 3; i++) assert(allow("t", 3, 1000));
  assert(!allow("t", 3, 1000));
  assert(allow("t", 3, 70_000));
});

Deno.test("http: health, 404, bad json, bad request, unconfigured relay", async () => {
  assertEquals((await handle(new Request("http://x/"))).status, 200);
  assertEquals((await handle(new Request("http://x/nope", { method: "POST" }))).status, 404);
  assertEquals((await handle(new Request("http://x/v1/notify", { method: "POST", body: "{" }))).status, 400);
  assertEquals((await handle(new Request("http://x/v1/notify", { method: "POST", body: "{}" }))).status, 400);
  const r = await handle(new Request("http://x/v1/notify", { method: "POST",
    body: JSON.stringify({ token, env: "sandbox", event: "push_test" }) }));
  assertEquals(r.status, 503); // no APNS_* env in tests
});

Deno.test("tokens: accepts 128-byte (simulator) tokens, rejects absurd lengths", () => {
  const long = "cd".repeat(128);
  buildNotify({ token: long, env: "sandbox", event: "ready_check" }, now);
  assertThrows(() => buildNotify({ token: "cd".repeat(300), env: "sandbox", event: "ready_check" }, now));
});

Deno.test("activity: push-to-start carries a silent title-only alert unless the phase has one", () => {
  const start = JSON.parse(buildActivity({ token, env: "sandbox", event: "start", host: "PC",
    state: { phase: "queue", since: now - 5 } }, now).body).aps;
  assertEquals(start.alert, { title: { "loc-key": "PUSH_TEST_TITLE" }, body: "" });
  const found = JSON.parse(buildActivity({ token, env: "sandbox", event: "start", alert: true,
    state: { phase: "found", since: now - 5, deadline: now + 10 } }, now).body).aps;
  assertEquals(found.alert.title, { "loc-key": "PUSH_READY_CHECK_TITLE" });
  const update = JSON.parse(buildActivity({ token, env: "sandbox", event: "update",
    state: { phase: "queue", since: now - 5 } }, now).body).aps;
  assertEquals(update.alert, undefined);
});
