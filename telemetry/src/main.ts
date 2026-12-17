// League Remote telemetry Worker: error/crash reports and periodic performance summaries from the phone app and
// the desktop app, stored in D1 as grouped counters; an owner-only dashboard at /admin. See ../README.md.
//
// The endpoint has to be public (no secret can live in a shipped app), so it defends itself instead:
// strict schemas, 96 KB bodies, per-IP rate limit, per-install daily quota, counters instead of copies,
// per-report count caps, scrubbing, a kill switch (INGEST = "off"), and no CORS (browsers can't post to it).

import { adminConfigured, type AuthEnv, isOwner } from "./auth.ts";
import { dashboardHtml } from "./dashboard.ts";
import { githubEnabled, type GithubEnv, needsIssue, openIssue } from "./github.ts";
import {
  errorDetail,
  overview,
  parseFilter,
  perfCounters,
  perfProcess,
  perfRequests,
  perfScreens,
  setups,
  topErrors,
} from "./queries.ts";
import { MAX_BODY, parseErrors, parsePerf, SchemaError } from "./schema.ts";
import { countPost, type D1Database, hashInstall, prune, storeErrors, storePerf } from "./store.ts";

export interface RateLimiter {
  limit(o: { key: string }): Promise<{ success: boolean }>;
}

export interface Env extends AuthEnv, GithubEnv {
  DB: D1Database;
  RL_IP?: RateLimiter; // [[ratelimits]] binding (wrangler.toml)
  INSTALL_SALT?: string; // secret
  INGEST?: string; // "off" = kill switch
  DAILY_POSTS?: string; // per install per day, default 60
}

export interface Ctx {
  waitUntil(p: Promise<unknown>): void;
}

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...headers },
  });

// Fallback when the rate-limit binding is missing (wrangler dev without it, tests): per isolate, best effort.
const memory = new Map<string, { at: number; n: number }>();
export const IP_LIMIT = { limit: 30, period: 60 };

async function ipAllowed(env: Env, ip: string): Promise<boolean> {
  // The key is a hash so not even the limiter's memory holds the address.
  const key = (await hashInstall(ip, "ip")).slice(0, 16);
  if (env.RL_IP) return (await env.RL_IP.limit({ key })).success;
  const now = Date.now();
  const e = memory.get(key);
  if (!e || now - e.at > IP_LIMIT.period * 1000) {
    if (memory.size > 10000) memory.clear();
    memory.set(key, { at: now, n: 1 });
    return true;
  }
  e.n++;
  return e.n <= IP_LIMIT.limit;
}

export function resetMemoryForTest() {
  memory.clear();
}

async function readJson(req: Request): Promise<unknown> {
  const len = Number(req.headers.get("content-length") ?? "0");
  if (len > MAX_BODY) throw new RangeError();
  const reader = req.body?.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  if (reader) {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > MAX_BODY) {
        await reader.cancel();
        throw new RangeError();
      }
      chunks.push(value);
    }
  }
  const all = new Uint8Array(size);
  let o = 0;
  for (const c of chunks) (all.set(c, o), (o += c.length));
  return JSON.parse(new TextDecoder().decode(all));
}

async function ingest(
  req: Request,
  env: Env,
  ctx: Ctx,
  ip: string,
  kind: "errors" | "perf",
  nowS: number,
  fetcher: typeof fetch,
) {
  if (env.INGEST === "off") return json(503, { ok: false, code: "PAUSED" }, { "retry-after": "86400" });
  if (!(req.headers.get("content-type") ?? "").startsWith("application/json")) {
    return json(415, { ok: false, code: "JSON_ONLY" });
  }
  if (!(await ipAllowed(env, ip))) return json(429, { ok: false, code: "RATE_LIMIT" }, { "retry-after": "60" });
  let raw: unknown;
  try {
    raw = await readJson(req);
  } catch (e) {
    return e instanceof RangeError
      ? json(413, { ok: false, code: "TOO_LARGE", max: MAX_BODY })
      : json(400, { ok: false, code: "BAD_JSON" });
  }
  let body;
  try {
    body = kind === "errors" ? parseErrors(raw, nowS) : parsePerf(raw, nowS);
  } catch (e) {
    if (e instanceof SchemaError) return json(400, { ok: false, code: "SCHEMA", detail: e.message });
    throw e;
  }
  const install = await hashInstall(body.install, env.INSTALL_SALT || "dev-salt");
  const posts = await countPost(env.DB, body, install, nowS);
  const cap = parseInt(env.DAILY_POSTS ?? "60", 10) || 60;
  if (posts > cap) return json(429, { ok: false, code: "DAILY_QUOTA" }, { "retry-after": "86400" });
  if (kind === "perf") {
    await storePerf(env.DB, body as ReturnType<typeof parsePerf>, install, nowS);
    return json(202, { ok: true });
  }
  const groups = await storeErrors(env.DB, body as ReturnType<typeof parseErrors>, install, nowS);
  if (githubEnabled(env)) {
    const dashboard = new URL("/admin", req.url).toString();
    for (const g of groups.filter((g) => needsIssue(g, env))) {
      ctx.waitUntil((async () => {
        // Claim the group first so two concurrent requests don't open two issues.
        const claim = await env.DB.prepare(
          `UPDATE error_groups SET issue_url = 'pending' WHERE fp = ? AND issue_url IS NULL RETURNING fp`,
        )
          .bind(g.fp).first();
        if (!claim) return;
        const url = await openIssue(g, env, dashboard, fetcher).catch(() => null);
        if (url) await env.DB.prepare(`UPDATE error_groups SET issue_url = ? WHERE fp = ?`).bind(url, g.fp).run();
        else await env.DB.prepare(`UPDATE error_groups SET issue_url = NULL WHERE fp = ?`).bind(g.fp).run();
      })());
    }
  }
  return json(202, { ok: true, groups: groups.map((g) => g.fp) });
}

async function admin(req: Request, env: Env, url: URL, nowS: number, fetcher: typeof fetch) {
  if (!adminConfigured(env)) return new Response("not found", { status: 404 });
  if (url.pathname === "/admin" || url.pathname === "/admin/") {
    // The page holds no data; every number comes from /admin/api with the owner's credentials.
    return new Response(dashboardHtml(), {
      headers: {
        "content-type": "text/html; charset=utf-8",
        "cache-control": "no-store",
        "content-security-policy":
          "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
        "x-frame-options": "DENY",
        "referrer-policy": "no-referrer",
      },
    });
  }
  if (!(await isOwner(req, env, fetcher))) return json(401, { ok: false, code: "UNAUTHORIZED" });
  const f = parseFilter(url);
  const db = env.DB;
  switch (url.pathname) {
    case "/admin/api/overview":
      return json(200, await overview(db, f, nowS));
    case "/admin/api/errors":
      return json(200, await topErrors(db, f, nowS));
    case "/admin/api/error": {
      const fp = url.searchParams.get("fp") ?? "";
      const d = /^[0-9a-f]{20}$/.test(fp) ? await errorDetail(db, fp, f, nowS) : null;
      return d ? json(200, d) : json(404, { ok: false, code: "NOT_FOUND" });
    }
    case "/admin/api/screens":
      return json(
        200,
        await perfScreens(db, f, nowS, url.searchParams.get("by") ?? "screen", url.searchParams.get("screen")),
      );
    case "/admin/api/requests":
      return json(200, await perfRequests(db, f, nowS, url.searchParams.get("by") === "os"));
    case "/admin/api/process":
      return json(200, await perfProcess(db, f, nowS));
    case "/admin/api/counters":
      return json(200, await perfCounters(db, f, nowS, url.searchParams.get("by") === "version"));
    case "/admin/api/setups":
      return json(200, await setups(db, f, nowS, url.searchParams.get("by") ?? "os"));
  }
  return json(404, { ok: false, code: "NOT_FOUND" });
}

export async function handle(
  req: Request,
  env: Env,
  ctx: Ctx,
  ip: string,
  nowS = Math.floor(Date.now() / 1000),
  fetcher: typeof fetch = fetch,
): Promise<Response> {
  const url = new URL(req.url);
  try {
    if (url.pathname === "/v1/errors" || url.pathname === "/v1/perf") {
      if (req.method !== "POST") return json(405, { ok: false, code: "POST_ONLY" }, { allow: "POST" });
      return await ingest(req, env, ctx, ip, url.pathname === "/v1/errors" ? "errors" : "perf", nowS, fetcher);
    }
    if (url.pathname.startsWith("/admin")) {
      if (req.method !== "GET") return json(405, { ok: false, code: "GET_ONLY" });
      return await admin(req, env, url, nowS, fetcher);
    }
    if (url.pathname === "/" && req.method === "GET") {
      return new Response("league remote reports\n", { headers: { "content-type": "text/plain" } });
    }
    return json(404, { ok: false, code: "NOT_FOUND" });
  } catch (e) {
    console.error("telemetry error", e instanceof Error ? e.message : String(e));
    return json(500, { ok: false, code: "INTERNAL" });
  }
}

export async function scheduled(env: Env, nowS = Math.floor(Date.now() / 1000)) {
  await prune(env.DB, nowS);
}
