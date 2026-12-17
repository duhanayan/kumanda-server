// deno-lint-ignore-file no-explicit-any
import { assert, assertEquals, assertMatch, assertNotEquals } from "@std/assert";
import { resetJwksCacheForTest, verifyAccessJwt } from "../src/auth.ts";
import { fingerprint, frames, normalizeMessage } from "../src/fingerprint.ts";
import { FRAME_BOUNDS, percentile } from "../src/hist.ts";
import { type Env, handle, resetMemoryForTest, scheduled } from "../src/main.ts";
import { parseErrors, parsePerf, SchemaError } from "../src/schema.ts";
import { scrub } from "../src/scrub.ts";
import { memoryD1 } from "./d1_shim.ts";

const NOW = 1_797_000_000; // 2026-12-10
const TOKEN = "t".repeat(32);

function setup(extra: Partial<Env> = {}) {
  resetMemoryForTest();
  const db = memoryD1();
  const env: Env = { DB: db, INSTALL_SALT: "salt", ADMIN_TOKEN: TOKEN, ...extra };
  const waits: Promise<unknown>[] = [];
  const ctx = { waitUntil: (p: Promise<unknown>) => void waits.push(p) };
  return { db, env, ctx, waits };
}

const envelope = (o: Record<string, unknown> = {}): any => ({
  v: 1,
  install: "AbCdEfGhIjKlMnOpQrStUv",
  app: "mobile",
  version: "1.7.0",
  build: "10",
  platform: "ios",
  os: "18.2",
  device: "iPhone14,6",
  ...o,
});

const dartStack = (line: number) =>
  `#0      ApiClient._get (package:kumanda/core/api/api_client.dart:${line}:7)\n` +
  `#1      <asynchronous suspension>\n#2      StateRepo.load (package:kumanda/core/state/repo.dart:${line + 3}:9)\n` +
  `#3      _rootRun (dart:async/zone.dart:1525:13)`;

const errorReport = (o: Record<string, unknown> = {}): any => ({
  kind: "dart",
  fatal: false,
  at: NOW - 60,
  type: "StateError",
  message: "Bad state: no element 42",
  stack: dartStack(72),
  context: { screen: "play/champSelect", phase: "ChampSelect" },
  log: ["21:04:05.123 NET GET /api/state → 500 (35 ms)"],
  ...o,
});

const hist = (at: number, n: number) => Array.from({ length: 11 }, (_, i) => (i === at ? n : 0));

const perfBody = (o: Record<string, unknown> = {}): any =>
  envelope({
    period: { start: NOW - 3600, end: NOW - 60 },
    sessions: { count: 2, seconds: 3000, start_ms: { n: 2, sum: 1800, max: 1100 } },
    screens: [
      {
        name: "play/champSelect",
        seconds: 1200,
        frames: 6000,
        jank: 600,
        worst_ms: 180,
        build: hist(1, 6000),
        raster: [0, 0, 0, 5400, 300, 0, 300, 0, 0, 0, 0],
        thermal: { fair: 600, serious: 120, critical: 0 },
        battery: { seconds: 1200, drop: 40 },
        requests: 600,
      },
      {
        name: "social",
        seconds: 1800,
        frames: 900,
        jank: 0,
        worst_ms: 20,
        build: hist(0, 900),
        raster: hist(1, 900),
        thermal: {},
        battery: { seconds: 1800, drop: 20 },
        requests: 300,
      },
    ],
    requests: [{
      kind: "phone",
      name: "GET /api/state",
      count: 900,
      errors: 9,
      max_ms: 3100,
      lat: [0, 0, 800, 90, 0, 0, 0, 0, 10, 0, 0],
    }],
    ...o,
  });

const post = (path: string, body: unknown, headers: Record<string, string> = {}) =>
  new Request("https://reports.leagueremote.com" + path, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });

const get = (path: string, token: string | null = TOKEN) =>
  new Request("https://reports.leagueremote.com" + path, {
    headers: token ? { authorization: `Bearer ${token}` } : {},
  });

// ---------------------------------------------------------------- schema

Deno.test("schema: a valid error body parses, defaults are filled", () => {
  const b = parseErrors(envelope({ reports: [errorReport({ log: undefined, context: undefined })] }), NOW);
  assertEquals(b.reports[0].count, 1);
  assertEquals(b.reports[0].log, []);
  assertEquals(b.reports[0].context, {});
});

Deno.test("schema: rejects unknown fields, other versions, bad formats and oversize values", () => {
  const bad: [unknown, RegExp][] = [
    [envelope({ reports: [errorReport()], email: "x" }), /body.email: unknown field/],
    [envelope({ v: 2, reports: [errorReport()] }), /unsupported schema version/],
    [envelope({ install: "short", reports: [errorReport()] }), /install: bad format/],
    [envelope({ app: "web", reports: [errorReport()] }), /app: must be one of/],
    [envelope({ device: "iPhone<script>", reports: [errorReport()] }), /device: bad format/],
    [envelope({ reports: [] }), /reports: must have 1..10/],
    [envelope({ reports: [errorReport({ kind: "boom" })] }), /kind: must be one of/],
    [envelope({ reports: [errorReport({ at: NOW - 40 * 86400 })] }), /at: out of range/],
    [envelope({ reports: [errorReport({ stack: "x".repeat(16001) })] }), /stack: longer than 16000/],
    [envelope({ reports: [errorReport({ context: { Name: "x" } })] }), /bad key/],
    [envelope({ reports: [errorReport({ context: { a: { b: 1 } } })] }), /must be a string, number or boolean/],
    [envelope({ reports: [errorReport({ context: null })] }), /context: must be an object/],
    [envelope({ reports: [errorReport({ log: Array(41).fill("x") })] }), /log: must have 0..40/],
  ];
  for (const [body, re] of bad) {
    try {
      parseErrors(body, NOW);
      throw new Error("accepted: " + re);
    } catch (e) {
      assert(e instanceof SchemaError, String(e));
      assertMatch(e.message, re);
    }
  }
});

Deno.test("schema: perf limits are physical (frames per second, jank <= frames, histogram size)", () => {
  parsePerf(perfBody(), NOW);
  const s = (o: Record<string, unknown>) => perfBody({ screens: [{ ...perfBody().screens[0], ...o }] });
  for (const body of [s({ frames: 10_000_000 }), s({ jank: 7000 }), s({ build: [1, 2] }), s({ name: "Play Screen" })]) {
    let threw = false;
    try {
      parsePerf(body, NOW);
    } catch (e) {
      threw = e instanceof SchemaError;
    }
    assert(threw, JSON.stringify(body.screens));
  }
});

// ---------------------------------------------------------------- scrub, fingerprint, histogram

Deno.test("scrub: keys, passwords, user paths, e-mails, Riot IDs, PUUIDs, IPs", () => {
  const s = scrub(
    "GET /icon/1?k=SECRET123 X-Key: abcdef riot:Zx9_abcdefgh password=hunter2 " +
      'File "/Users/duhan/Library/x.py" C:\\Users\\Ayşe\\AppData mail a.b@c.com Faker#KR1 ' +
      "puuid " + "a".repeat(78) + " from 192.168.1.20 and fe80::1:2:3:4",
  );
  for (
    const leak of [
      "SECRET123",
      "abcdef",
      "Zx9_abcdefgh",
      "hunter2",
      "duhan",
      "Ayşe",
      "a.b@c.com",
      "Faker#KR1",
      "a".repeat(78),
      "192.168.1.20",
      "fe80::1:2:3:4",
    ]
  ) {
    assert(!s.includes(leak), `${leak} leaked: ${s}`);
  }
  assert(s.includes("/Users/~/Library/x.py"));
});

Deno.test("scrub: leaves Dart stack frames and versions alone", () => {
  assertEquals(scrub(dartStack(72)), dartStack(72));
  assertEquals(scrub("League Remote 1.7.0 (10) iOS 18.2"), "League Remote 1.7.0 (10) iOS 18.2");
});

Deno.test("fingerprint: same bug, other lines / numbers → same group; other code → other group", async () => {
  const a = await fingerprint("mobile", errorReport());
  const b = await fingerprint("mobile", errorReport({ stack: dartStack(90), message: "Bad state: no element 7" }));
  const c = await fingerprint("mobile", errorReport({ stack: dartStack(72).replace("_get", "_post") }));
  assertEquals(a.fp, b.fp);
  assertNotEquals(a.fp, c.fp);
  assertEquals(a.frames, ["ApiClient._get (api_client.dart)", "StateRepo.load (repo.dart)"]);
  assertEquals(normalizeMessage("timeout after 5000 ms at 'x'"), "timeout after <n> ms at <s>");
});

Deno.test("fingerprint: Python frames, innermost first; native binary+offset", () => {
  const py = 'Traceback (most recent call last):\n  File "C:\\app\\server.py", line 10, in do_POST\n' +
    '  File "C:\\app\\kumanda_update.py", line 99, in check\nValueError: x';
  assertEquals(frames(py), ["check (kumanda_update.py)", "do_POST (server.py)"]);
  assertEquals(frames("Runner 0x1000 + 1234\nlibswiftCore.dylib + 99"), ["Runner+1234"]);
});

Deno.test("histogram percentiles interpolate inside buckets", () => {
  assertEquals(percentile(hist(0, 0), FRAME_BOUNDS, 50), null);
  assertEquals(percentile(hist(1, 10), FRAME_BOUNDS, 50), 6);
  assertEquals(percentile([0, 0, 0, 5400, 300, 0, 300, 0, 0, 0, 0], FRAME_BOUNDS, 95), 20);
  assertEquals(percentile(hist(10, 3), FRAME_BOUNDS, 99), 250);
});

// ---------------------------------------------------------------- ingest

Deno.test("errors: duplicates become counters, samples are capped, versions are tracked", async () => {
  const { db, env, ctx } = setup();
  for (let i = 0; i < 8; i++) {
    const r = await handle(
      post("/v1/errors", envelope({ reports: [errorReport({ stack: dartStack(70 + i), count: 2 })] })),
      env,
      ctx,
      "1.1.1.1",
      NOW,
    );
    assertEquals(r.status, 202);
  }
  await handle(post("/v1/errors", envelope({ version: "1.7.1", reports: [errorReport()] })), env, ctx, "1.1.1.1", NOW);
  const g = db.raw.prepare("SELECT total, first_version, last_version FROM error_groups").all();
  assertEquals(g.length, 1);
  assertEquals(g[0].total, 17);
  assertEquals(g[0].last_version, "1.7.1");
  const samples = db.raw.prepare("SELECT version FROM error_samples").all().map((r) => r.version);
  assertEquals(samples.length, 6); // 5 + the first one of 1.7.1
  const installs = db.raw.prepare("SELECT count(*) AS n FROM error_installs").get();
  assertEquals(installs?.n, 1);
});

Deno.test("errors: stored text is scrubbed again on the server", async () => {
  const { db, env, ctx } = setup();
  await handle(
    post(
      "/v1/errors",
      envelope({
        reports: [
          errorReport({
            message: "GET /x?k=LEAK1 failed for Faker#KR1",
            log: ["from 10.0.0.5"],
            context: { url: "/a?k=LEAK2" },
          }),
        ],
      }),
    ),
    env,
    ctx,
    "1.1.1.1",
    NOW,
  );
  const row = db.raw.prepare("SELECT message, context, log FROM error_samples").get()!;
  const all = JSON.stringify(row);
  for (const leak of ["LEAK1", "LEAK2", "Faker#KR1", "10.0.0.5"]) assert(!all.includes(leak), all);
  const stored = JSON.stringify(db.raw.prepare("SELECT * FROM installs_daily").all());
  assert(!stored.includes("AbCdEfGhIjKlMnOpQrStUv"), "raw install id stored");
});

Deno.test("abuse: size, content type, schema, per-IP rate, per-install quota, kill switch", async () => {
  const { env, ctx } = setup({ DAILY_POSTS: "3" });
  const body = envelope({ reports: [errorReport()] });
  assertEquals((await handle(post("/v1/errors", "x".repeat(100 * 1024)), env, ctx, "2.2.2.2", NOW)).status, 413);
  assertEquals((await handle(post("/v1/errors", "{", {}), env, ctx, "2.2.2.2", NOW)).status, 400);
  assertEquals(
    (await handle(post("/v1/errors", body, { "content-type": "text/plain" }), env, ctx, "2.2.2.2", NOW)).status,
    415,
  );
  assertEquals((await handle(new Request("https://x/v1/errors"), env, ctx, "2.2.2.2", NOW)).status, 405);
  const codes = [];
  for (let i = 0; i < 4; i++) codes.push((await handle(post("/v1/errors", body), env, ctx, "3.3.3.3", NOW)).status);
  assertEquals(codes, [202, 202, 202, 429]);
  resetMemoryForTest();
  const ip = [];
  for (let i = 0; i < 32; i++) ip.push((await handle(post("/v1/errors", { v: 9 }), env, ctx, "4.4.4.4", NOW)).status);
  assertEquals(ip.slice(0, 30).every((c) => c === 400), true);
  assertEquals(ip.slice(30), [429, 429]);
  const off = await handle(post("/v1/errors", body), { ...env, INGEST: "off" }, ctx, "5.5.5.5", NOW);
  assertEquals(off.status, 503);
  assertEquals(off.headers.get("retry-after"), "86400");
});

Deno.test("abuse: the rate-limit binding is used when present", async () => {
  const keys: string[] = [];
  const { env, ctx } = setup({ RL_IP: { limit: ({ key }) => (keys.push(key), Promise.resolve({ success: false })) } });
  const r = await handle(post("/v1/errors", envelope({ reports: [errorReport()] })), env, ctx, "6.6.6.6", NOW);
  assertEquals(r.status, 429);
  assertEquals(keys.length, 1);
  assert(!keys[0].includes("6.6.6.6"));
});

Deno.test("perf: summaries add up across devices; queries rank what costs most", async () => {
  const { env, ctx } = setup();
  for (const install of ["AbCdEfGhIjKlMnOpQrStUv", "ZZCdEfGhIjKlMnOpQrStUv"]) {
    assertEquals((await handle(post("/v1/perf", perfBody({ install })), env, ctx, "1.1.1.1", NOW)).status, 202);
  }
  await handle(
    post(
      "/v1/perf",
      envelope({
        app: "desktop",
        platform: "windows",
        os: "10.0.26100",
        device: "x86_64",
        runtime: "python 3.12.4",
        period: { start: NOW - 3600, end: NOW - 60 },
        sessions: { count: 1, seconds: 3500 },
        requests: [{
          kind: "lcu",
          name: "GET /lol-champ-select/v1/session",
          count: 100,
          errors: 0,
          max_ms: 900,
          lat: [0, 0, 50, 40, 10, 0, 0, 0, 0, 0, 0],
        }],
        process: { samples: 60, cpu_avg: 3.5, cpu_max: 40, rss_avg_mb: 120, rss_max_mb: 140 },
      }),
    ),
    env,
    ctx,
    "1.1.1.1",
    NOW,
  );
  // A fatal crash from one of the two phones.
  await handle(
    post(
      "/v1/errors",
      envelope({
        reports: [
          errorReport({ kind: "native_crash", fatal: true, type: "EXC_BAD_ACCESS", stack: "Runner 0x1 + 4242" }),
        ],
      }),
    ),
    env,
    ctx,
    "1.1.1.1",
    NOW,
  );

  const screens = await (await handle(get("/admin/api/screens"), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(screens[0].screen, "play/champSelect"); // janky, hot and draining: first to optimize
  assertEquals(screens[0].jank_pct, 10);
  assertEquals(screens[0].fps, 5);
  assertEquals(screens[0].hot_pct, 10);
  assertEquals(screens[0].drain_pct_per_h, 12);
  assertEquals(screens[0].raster_p95, 20);

  const devices = await (await handle(get("/admin/api/screens?by=device&app=mobile"), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(devices[0].device, "iPhone14,6");

  const requests = await (await handle(get("/admin/api/requests"), env, ctx, "9.9.9.9", NOW)).json();
  const state = requests.find((r: { name: string }) => r.name === "GET /api/state");
  assertEquals(state.count, 1800);
  assertEquals(state.error_pct, 1);

  const proc = await (await handle(get("/admin/api/process?app=desktop"), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(proc[0].cpu_avg_pct, 3.5);
  assertEquals(proc[0].runtime, "python 3.12.4");

  const ov = await (await handle(get("/admin/api/overview?app=mobile"), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(ov[0].installs, 2);
  assertEquals(ov[0].crash_free_installs_pct, 50);
  assertEquals(ov[0].crash_free_sessions_pct, 75);

  const errs = await (await handle(get("/admin/api/errors"), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(errs[0].type, "EXC_BAD_ACCESS");
  const detail = await (await handle(get(`/admin/api/error?fp=${errs[0].fp}`), env, ctx, "9.9.9.9", NOW)).json();
  assertEquals(detail.samples[0].context.screen, "play/champSelect");
});

Deno.test("retention: cron deletes old rows", async () => {
  const { db, env, ctx } = setup();
  await handle(post("/v1/errors", envelope({ reports: [errorReport()] })), env, ctx, "1.1.1.1", NOW);
  await scheduled(env, NOW + 31 * 86400);
  assertEquals(db.raw.prepare("SELECT count(*) AS n FROM error_samples").get()?.n, 0);
  assertEquals(db.raw.prepare("SELECT count(*) AS n FROM installs_daily").get()?.n, 1);
  await scheduled(env, NOW + 200 * 86400);
  for (const t of ["error_groups", "error_daily", "installs_daily", "error_installs"]) {
    assertEquals(db.raw.prepare(`SELECT count(*) AS n FROM ${t}`).get()?.n, 0, t);
  }
});

// ---------------------------------------------------------------- admin

Deno.test("admin: 404 when not configured, 401 without credentials, page has no data", async () => {
  const { env, ctx } = setup({ ADMIN_TOKEN: undefined });
  assertEquals((await handle(get("/admin"), env, ctx, "1.1.1.1", NOW)).status, 404);
  const { env: env2 } = setup({ ADMIN_TOKEN: "short" });
  assertEquals((await handle(get("/admin/api/errors"), env2, ctx, "1.1.1.1", NOW)).status, 404);
  const { env: env3 } = setup();
  assertEquals((await handle(get("/admin/api/errors", null), env3, ctx, "1.1.1.1", NOW)).status, 401);
  assertEquals((await handle(get("/admin/api/errors", "x".repeat(32)), env3, ctx, "1.1.1.1", NOW)).status, 401);
  const page = await handle(get("/admin", null), env3, ctx, "1.1.1.1", NOW);
  assertEquals(page.status, 200);
  assertMatch(page.headers.get("content-security-policy")!, /connect-src 'self'/);
});

async function accessFixture() {
  const kp = await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  );
  const jwk = { ...(await crypto.subtle.exportKey("jwk", kp.publicKey)), kid: "k1" };
  const enc = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
  const sign = async (claims: Record<string, unknown>) => {
    const data = `${enc({ alg: "RS256", kid: "k1" })}.${enc(claims)}`;
    const sig = new Uint8Array(
      await crypto.subtle.sign("RSASSA-PKCS1-v1_5", kp.privateKey, new TextEncoder().encode(data)),
    );
    return `${data}.${btoa(String.fromCharCode(...sig)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_")}`;
  };
  const fetcher = ((u: string) => {
    assertEquals(u, "https://team.cloudflareaccess.com/cdn-cgi/access/certs");
    return Promise.resolve(new Response(JSON.stringify({ keys: [jwk] })));
  }) as typeof fetch;
  return { sign, fetcher };
}

Deno.test("admin: Cloudflare Access JWT is verified (signature, aud, iss, exp)", async () => {
  resetJwksCacheForTest();
  const { sign, fetcher } = await accessFixture();
  const env = { ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com", ACCESS_AUD: "aud1" };
  const base = { aud: ["aud1"], iss: "https://team.cloudflareaccess.com", exp: NOW + 600, email: "owner@example.com" };
  assertEquals(await verifyAccessJwt(await sign(base), env, fetcher, NOW), true);
  assertEquals(await verifyAccessJwt(await sign({ ...base, aud: ["other"] }), env, fetcher, NOW), false);
  assertEquals(
    await verifyAccessJwt(await sign({ ...base, iss: "https://evil.cloudflareaccess.com" }), env, fetcher, NOW),
    false,
  );
  assertEquals(await verifyAccessJwt(await sign({ ...base, exp: NOW - 1 }), env, fetcher, NOW), false);
  const t = await sign(base);
  assertEquals(await verifyAccessJwt(t.slice(0, -4) + "AAAA", env, fetcher, NOW), false);
});

// ---------------------------------------------------------------- GitHub forwarding

Deno.test("github: off by default; when on, one issue per group at the threshold, no log lines", async () => {
  const calls: { url: string; body: string }[] = [];
  const fetcher = ((url: string, init: RequestInit) => {
    calls.push({ url, body: String(init.body) });
    return Promise.resolve(
      new Response(JSON.stringify({ html_url: "https://github.com/o/r/issues/1" }), { status: 201 }),
    );
  }) as unknown as typeof fetch;
  const body = envelope({ reports: [errorReport({ log: ["secret-ish log line"] })] });

  const off = setup();
  for (let i = 0; i < 3; i++) await handle(post("/v1/errors", body), off.env, off.ctx, "1.1.1.1", NOW, fetcher);
  assertEquals(calls.length, 0);

  const on = setup({ GITHUB_ISSUES: "on", GITHUB_TOKEN: "ghp_x", GITHUB_REPO: "o/r", GITHUB_MIN_COUNT: "2" });
  for (let i = 0; i < 4; i++) {
    await handle(post("/v1/errors", body), on.env, on.ctx, "1.1.1.1", NOW, fetcher);
    await Promise.all(on.waits);
  }
  assertEquals(calls.length, 1);
  assertEquals(calls[0].url, "https://api.github.com/repos/o/r/issues");
  assert(!calls[0].body.includes("secret-ish"));
  assertMatch(calls[0].body, /StateError/);
  assertEquals(
    on.db.raw.prepare("SELECT issue_url FROM error_groups").get()?.issue_url,
    "https://github.com/o/r/issues/1",
  );
});

// ---------------------------------------------------------------- setup, trail, counters

const winSystem = {
  os_build: "19045.5247",
  edition: "Professional",
  arch: "amd64",
  cpu: "AMD Ryzen 7 5800X 8-Core Processor",
  cores: 16,
  ram_gb: 32,
  gpu: "NVIDIA GeForce RTX 3070",
  gpu_driver: "32.0.15.6094",
  board: "ASUSTeK COMPUTER INC. ROG STRIX B550-F GAMING",
  webview: "WebView2 131.0.2903.112",
  league: "15.24.6987501",
  locale: "tr",
};
const desktopEnv = (o: Record<string, unknown> = {}) =>
  envelope({ app: "desktop", platform: "windows", os: "10.0.19045", device: "AMD64", build: undefined, ...o });

Deno.test("schema: system and trail are optional, strict, and names/regions are refused", () => {
  const ok = parseErrors(
    desktopEnv({
      system: winSystem,
      reports: [errorReport({
        kind: "action",
        trail: [{ t: 12, c: "screen", m: "champ_select" }, {
          t: 3,
          c: "result",
          m: "pick_champion 409 NOT_YOUR_TURN 120ms",
        }],
      })],
    }),
    NOW,
  );
  assertEquals(ok.system?.gpu, "NVIDIA GeForce RTX 3070");
  assertEquals(ok.reports[0].trail.length, 2);
  assertEquals(parseErrors(envelope({ reports: [errorReport()] }), NOW).reports[0].trail, []);
  const bad: Record<string, unknown>[] = [
    { system: { hostname: "DESKTOP-8HMJ50E" } }, // unknown key
    { system: { locale: "tr-TR" } }, // language only
    { system: { cpu: "x".repeat(65) } },
    { system: { ram_gb: -1 } },
    { system: { low_power: "yes" } },
    { reports: [errorReport({ trail: [{ t: 1, c: "chat", m: "hello" }] })] },
    { reports: [errorReport({ trail: [{ t: 1, c: "tap", m: "line\nbreak" }] })] },
    { reports: [errorReport({ trail: Array(41).fill({ t: 1, c: "tap", m: "x" }) })] },
  ];
  for (const b of bad) {
    let threw = false;
    try {
      parseErrors(desktopEnv({ reports: [errorReport()], ...b }), NOW);
    } catch (e) {
      threw = e instanceof SchemaError;
    }
    assert(threw, JSON.stringify(b));
  }
});

Deno.test("setup: stored per install, kept on samples, error detail lists affected setups", async () => {
  const { db, env, ctx } = setup();
  const body = desktopEnv({
    system: winSystem,
    reports: [errorReport({ trail: [{ t: 2, c: "tap", m: "lobby.invite" }] })],
  });
  assertEquals((await handle(post("/v1/errors", body), env, ctx, "1.1.1.1", NOW)).status, 202);
  // Same install, newer setup: the row is replaced, not duplicated.
  const newer = desktopEnv({ system: { ...winSystem, gpu_driver: "32.0.15.7000" }, reports: [errorReport()] });
  await handle(post("/v1/errors", newer), env, ctx, "1.1.1.1", NOW);
  const rows = db.raw.prepare("SELECT install, gpu, gpu_driver, locale FROM install_systems").all();
  assertEquals(rows.length, 1);
  assertEquals(rows[0].gpu_driver, "32.0.15.7000");
  assertNotEquals(rows[0].install, "AbCdEfGhIjKlMnOpQrStUv"); // salted hash, not the device's id
  const fp = String(db.raw.prepare("SELECT fp FROM error_groups").get()?.fp);
  const d = await (await handle(get(`/admin/api/error?fp=${fp}`), env, ctx, "1.1.1.1", NOW)).json();
  assertEquals(d.setups[0].gpu, "NVIDIA GeForce RTX 3070");
  assertEquals(d.setups[0].installs, 1);
  assertEquals(d.samples.at(-1).trail[0].m, "lobby.invite");
  assertEquals(d.samples.at(-1).system.board, winSystem.board);
  const s = await (await handle(get("/admin/api/setups?by=gpu"), env, ctx, "1.1.1.1", NOW)).json();
  assertEquals(s[0].installs, 1);
});

Deno.test("counters: summed per day, duplicates refused, listed with averages", async () => {
  const { db, env, ctx } = setup();
  const counters = [{ name: "conn.lost", n: 3 }, { name: "conn.restored", n: 3, sum: 9000, max: 6000 }];
  for (let i = 0; i < 2; i++) {
    const r = await handle(post("/v1/perf", perfBody({ counters })), env, ctx, "1.1.1.1", NOW);
    assertEquals(r.status, 202);
  }
  const dup = await handle(
    post("/v1/perf", perfBody({ counters: [{ name: "a", n: 1 }, { name: "a", n: 1 }] })),
    env,
    ctx,
    "1.1.1.1",
    NOW,
  );
  assertEquals(dup.status, 400);
  const row = db.raw.prepare("SELECT reports, n, sum, max FROM perf_counters WHERE name = 'conn.restored'").get();
  assertEquals([row?.reports, row?.n, row?.sum, row?.max], [2, 6, 18000, 6000]);
  const list = await (await handle(get("/admin/api/counters"), env, ctx, "1.1.1.1", NOW)).json();
  const restored = list.find((x: { name: string }) => x.name === "conn.restored");
  assertEquals([restored.n, restored.per_report, restored.avg_ms, restored.max_ms], [6, 3, 3000, 6000]);
  await scheduled(env, NOW + 400 * 86400);
  assertEquals(db.raw.prepare("SELECT count(*) AS n FROM perf_counters").get()?.n, 0);
});
