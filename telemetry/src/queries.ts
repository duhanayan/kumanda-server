// Read side for the owner's dashboard (`/admin`) and `scripts/query.sh`. Each query answers one question:
// what breaks most, where, since which version; which screens / devices / endpoints cost the most.

import { FRAME_BOUNDS, LATENCY_BOUNDS, percentile } from "./hist.ts";
import { type D1Database, day } from "./store.ts";

export interface Filter {
  days: number;
  app: string | null; // mobile | desktop | null = both
  version: string | null;
  platform: string | null;
}

export function parseFilter(url: URL): Filter {
  const days = Math.min(Math.max(parseInt(url.searchParams.get("days") ?? "7", 10) || 7, 1), 180);
  const pick = (k: string, re: RegExp) => {
    const v = url.searchParams.get(k);
    return v && re.test(v) ? v : null;
  };
  return {
    days,
    app: pick("app", /^(mobile|desktop)$/),
    version: pick("version", /^[0-9A-Za-z.+-]{1,32}$/),
    platform: pick("platform", /^(ios|android|macos|windows|linux)$/),
  };
}

/** WHERE clause on tables that have day/app/version/platform columns. */
function where(f: Filter, now: number, alias = "") {
  const a = alias ? `${alias}.` : "";
  const parts = [`${a}day >= ?`];
  const args: unknown[] = [day(now - (f.days - 1) * 86400)];
  if (f.app) (parts.push(`${a}app = ?`), args.push(f.app));
  if (f.version) (parts.push(`${a}version = ?`), args.push(f.version));
  if (f.platform) (parts.push(`${a}platform = ?`), args.push(f.platform));
  return { sql: parts.join(" AND "), args };
}

const hsum = (p: string) => Array.from({ length: 11 }, (_, i) => `sum(${p}${i}) AS ${p}${i}`).join(", ");
const hget = (row: Record<string, unknown>, p: string) =>
  Array.from({ length: 11 }, (_, i) => Number(row[`${p}${i}`] ?? 0));
const pct = (v: number, of: number) => (of > 0 ? Math.round((1000 * v) / of) / 10 : null);

async function all(db: D1Database, sql: string, args: unknown[]) {
  return (await db.prepare(sql).bind(...args).all()).results ?? [];
}

/** Active installs, sessions and crash-free share per app / version / platform. */
export async function overview(db: D1Database, f: Filter, now: number) {
  const w = where(f, now);
  const rows = await all(
    db,
    `SELECT app, version, platform, count(DISTINCT install) AS installs,
            count(DISTINCT CASE WHEN fatal > 0 THEN install END) AS crashed_installs,
            sum(sessions) AS sessions, sum(fatal) AS fatal_events, sum(posts) AS posts
     FROM installs_daily WHERE ${w.sql} GROUP BY app, version, platform ORDER BY app, version DESC, platform`,
    w.args,
  );
  return rows.map((r) => {
    const installs = Number(r.installs), sessions = Number(r.sessions), fatal = Number(r.fatal_events);
    return {
      ...r,
      crash_free_installs_pct: installs ? pct(installs - Number(r.crashed_installs), installs) : null,
      // Sessions come from performance summaries; without them this stays empty.
      crash_free_sessions_pct: sessions ? pct(Math.max(sessions - fatal, 0), sessions) : null,
    };
  });
}

/** Top error groups in the window, with occurrences, affected installs and the versions they were seen on. */
export async function topErrors(db: D1Database, f: Filter, now: number, limit = 50) {
  const w = where({ ...f, app: null }, now, "d");
  const appSql = f.app ? " AND g.app = ?" : "";
  const rows = await all(
    db,
    `SELECT g.fp, g.app, g.kind, g.type, g.title, g.fatal, g.first_version, g.last_version, g.first_seen, g.last_seen,
            g.issue_url, sum(d.count) AS count,
            (SELECT count(DISTINCT install) FROM error_installs i WHERE i.fp = g.fp AND i.day >= ?) AS installs,
            group_concat(DISTINCT d.version) AS versions, group_concat(DISTINCT d.platform) AS platforms
     FROM error_daily d JOIN error_groups g ON g.fp = d.fp
     WHERE ${w.sql}${appSql}
     GROUP BY g.fp ORDER BY g.fatal DESC, count DESC LIMIT ?`,
    [w.args[0], ...w.args, ...(f.app ? [f.app] : []), limit],
  );
  return rows;
}

/** One group: breakdown by version / platform / OS / device, daily trend, samples. */
export async function errorDetail(db: D1Database, fp: string, f: Filter, now: number) {
  const group = await db.prepare(`SELECT * FROM error_groups WHERE fp = ?`).bind(fp).first();
  if (!group) return null;
  const since = day(now - (f.days - 1) * 86400);
  const [byDim, trend, samples, setups] = await Promise.all([
    all(
      db,
      `SELECT version, platform, os_major, device, sum(count) AS count FROM error_daily WHERE fp = ? AND day >= ?
       GROUP BY version, platform, os_major, device ORDER BY count DESC LIMIT 50`,
      [fp, since],
    ),
    all(db, `SELECT day, sum(count) AS count FROM error_daily WHERE fp = ? AND day >= ? GROUP BY day ORDER BY day`, [
      fp,
      since,
    ]),
    all(
      db,
      `SELECT received, version, platform, os, device, message, stack, context, log, system, trail FROM error_samples
       WHERE fp = ? ORDER BY received DESC LIMIT 10`,
      [fp],
    ),
    // Which setups this error hits (affected installs by OS build, GPU, CPU, RAM, WebView, League version).
    all(
      db,
      `SELECT s.os, s.os_build, s.cpu, s.gpu, s.gpu_driver, s.ram_gb, s.board, s.webview, s.league,
              count(DISTINCT e.install) AS installs
       FROM error_installs e JOIN install_systems s ON s.install = e.install
       WHERE e.fp = ? AND e.day >= ? AND s.app = ?
       GROUP BY s.os, s.os_build, s.cpu, s.gpu, s.gpu_driver, s.ram_gb, s.board, s.webview, s.league
       ORDER BY installs DESC LIMIT 30`,
      [fp, since, group.app],
    ),
  ]);
  return {
    group,
    byDim,
    trend,
    setups,
    samples: samples.map((s) => ({
      ...s,
      context: JSON.parse(String(s.context)),
      log: JSON.parse(String(s.log)),
      system: JSON.parse(String(s.system ?? "{}")),
      trail: JSON.parse(String(s.trail ?? "[]")),
    })),
  };
}

function screenRow(r: Record<string, unknown>) {
  const b = hget(r, "b"), rr = hget(r, "r");
  const seconds = Number(r.seconds), frames = Number(r.frames), battSec = Number(r.batt_seconds);
  return {
    seconds,
    hours: Math.round(seconds / 36) / 100,
    fps: seconds ? Math.round((10 * frames) / seconds) / 10 : 0,
    jank_pct: pct(Number(r.jank), frames),
    build_p50: percentile(b, FRAME_BOUNDS, 50),
    build_p95: percentile(b, FRAME_BOUNDS, 95),
    raster_p50: percentile(rr, FRAME_BOUNDS, 50),
    raster_p95: percentile(rr, FRAME_BOUNDS, 95),
    raster_p99: percentile(rr, FRAME_BOUNDS, 99),
    worst_ms: Number(r.worst_ms),
    hot_pct: pct(Number(r.t_serious) + Number(r.t_critical), seconds), // time in serious/critical thermal state
    warm_pct: pct(Number(r.t_fair), seconds),
    // Battery used per hour on battery, in percent. Comparable across screens: "which screen drains most".
    drain_pct_per_h: battSec >= 300 ? Math.round((Number(r.batt_drop) / 10 / (battSec / 3600)) * 10) / 10 : null,
    requests_per_min: seconds ? Math.round((600 * Number(r.requests)) / seconds) / 10 : 0,
  };
}

const SCREEN_GROUPS: Record<string, string> = {
  screen: "screen",
  device: "device, os_major",
  os: "platform, os_major",
  version: "version",
  screen_device: "screen, device",
};

/** Per screen (default) or per device / OS / version: frame times, jank, heat, battery, request rate.
 * Sorted by "cost" = time spent × badness so the top rows are what to optimize first. */
export async function perfScreens(db: D1Database, f: Filter, now: number, by = "screen", screen: string | null = null) {
  const group = SCREEN_GROUPS[by] ?? "screen";
  const w = where(f, now);
  const extra = screen ? " AND screen = ?" : "";
  const rows = await all(
    db,
    `SELECT ${group}, sum(reports) AS reports, sum(seconds) AS seconds, sum(frames) AS frames, sum(jank) AS jank,
            max(worst_ms) AS worst_ms, ${hsum("b")}, ${hsum("r")}, sum(t_fair) AS t_fair, sum(t_serious) AS t_serious,
            sum(t_critical) AS t_critical, sum(batt_seconds) AS batt_seconds, sum(batt_drop) AS batt_drop,
            sum(requests) AS requests
     FROM perf_screens WHERE ${w.sql}${extra} GROUP BY ${group} ORDER BY seconds DESC LIMIT 200`,
    [...w.args, ...(screen ? [screen] : [])],
  );
  return rows
    .map((r) => {
      const keys = Object.fromEntries(group.split(", ").map((k) => [k, r[k]]));
      const s = screenRow(r);
      const cost = Math.round(s.hours * ((s.jank_pct ?? 0) + (s.hot_pct ?? 0) + (s.drain_pct_per_h ?? 0)) * 10) / 10;
      return { ...keys, reports: r.reports, ...s, cost };
    })
    .sort((a, b) => b.cost - a.cost);
}

/** Request latency per endpoint (kind phone/api/lcu/remote), optionally split by platform + OS. */
export async function perfRequests(db: D1Database, f: Filter, now: number, byOs = false) {
  const w = where(f, now);
  const group = byOs ? "kind, name, platform, os_major" : "kind, name";
  const rows = await all(
    db,
    `SELECT ${group}, sum(count) AS count, sum(errors) AS errors, max(max_ms) AS max_ms, ${hsum("l")}
     FROM perf_requests WHERE ${w.sql} GROUP BY ${group} LIMIT 500`,
    w.args,
  );
  return rows
    .map((r) => {
      const l = hget(r, "l");
      const count = Number(r.count);
      const p50 = percentile(l, LATENCY_BOUNDS, 50), p95 = percentile(l, LATENCY_BOUNDS, 95);
      return {
        ...Object.fromEntries(group.split(", ").map((k) => [k, r[k]])),
        count,
        error_pct: pct(Number(r.errors), count),
        p50_ms: p50,
        p95_ms: p95,
        p99_ms: percentile(l, LATENCY_BOUNDS, 99),
        max_ms: Number(r.max_ms),
        // Rough total waiting time this endpoint causes (count × p50), for "what costs the most".
        total_s: p50 === null ? 0 : Math.round((count * p50) / 1000),
      };
    })
    .sort((a, b) => b.total_s - a.total_s);
}

/** Desktop process (CPU, memory) and app start / session length, per platform + OS + version. */
export async function perfProcess(db: D1Database, f: Filter, now: number) {
  const w = where(f, now);
  const rows = await all(
    db,
    `SELECT app, platform, os_major, version, runtime, sum(reports) AS reports, sum(sessions) AS sessions,
            sum(seconds) AS seconds, sum(cpu_samples) AS cpu_samples, sum(cpu_sum) AS cpu_sum, max(cpu_max) AS cpu_max,
            sum(rss_sum) AS rss_sum, max(rss_max) AS rss_max, sum(start_n) AS start_n, sum(start_ms_sum) AS start_ms_sum,
            max(start_ms_max) AS start_ms_max
     FROM perf_process WHERE ${w.sql} GROUP BY app, platform, os_major, version, runtime ORDER BY seconds DESC LIMIT 200`,
    w.args,
  );
  return rows.map((r) => {
    const n = Number(r.cpu_samples), sn = Number(r.start_n), sessions = Number(r.sessions);
    return {
      app: r.app,
      platform: r.platform,
      os_major: r.os_major,
      version: r.version,
      runtime: r.runtime,
      reports: r.reports,
      sessions,
      avg_session_min: sessions ? Math.round(Number(r.seconds) / sessions / 6) / 10 : null,
      cpu_avg_pct: n ? Math.round((10 * Number(r.cpu_sum)) / n) / 10 : null,
      cpu_max_pct: n ? Number(r.cpu_max) : null,
      rss_avg_mb: n ? Math.round(Number(r.rss_sum) / n) : null,
      rss_max_mb: n ? Number(r.rss_max) : null,
      start_avg_ms: sn ? Math.round(Number(r.start_ms_sum) / sn) : null,
      start_max_ms: sn ? Number(r.start_ms_max) : null,
    };
  });
}

/** Quality counters (connection drops, reconnect time, League launch time, failed actions ...). */
export async function perfCounters(db: D1Database, f: Filter, now: number, byVersion = false) {
  const w = where(f, now);
  const group = byVersion ? "app, platform, version, name" : "app, platform, name";
  const rows = await all(
    db,
    `SELECT ${group}, sum(reports) AS reports, sum(n) AS n, sum(sum) AS sum, max(max) AS max
     FROM perf_counters WHERE ${w.sql} GROUP BY ${group} ORDER BY n DESC LIMIT 500`,
    w.args,
  );
  return rows.map((r) => ({
    ...Object.fromEntries(group.split(", ").map((k) => [k, r[k]])),
    reports: Number(r.reports),
    n: Number(r.n),
    // Per summary (about 6 h of use): how often it happens to one install.
    per_report: Number(r.reports) ? Math.round((10 * Number(r.n)) / Number(r.reports)) / 10 : null,
    avg_ms: Number(r.sum) && Number(r.n) ? Math.round(Number(r.sum) / Number(r.n)) : null,
    max_ms: Number(r.max) || null,
  }));
}

const SETUP_GROUPS: Record<string, string> = {
  os: "platform, os, os_build",
  cpu: "cpu",
  gpu: "gpu, gpu_driver",
  ram: "ram_gb",
  board: "board",
  webview: "webview",
  league: "league",
  device: "device",
  locale: "locale",
  screen: "screen, text_scale",
};

/** Active installs by setup, with how many of them reported a fatal error in the period (crash rate per setup). */
export async function setups(db: D1Database, f: Filter, now: number, by = "os") {
  const group = SETUP_GROUPS[by] ?? SETUP_GROUPS.os;
  const w = where(f, now, "d");
  const cols = group.split(", ").map((c) => `s.${c}`).join(", ");
  const rows = await all(
    db,
    `SELECT ${cols}, count(DISTINCT d.install) AS installs,
            count(DISTINCT CASE WHEN d.fatal > 0 THEN d.install END) AS crashed, sum(d.sessions) AS sessions
     FROM installs_daily d JOIN install_systems s ON s.install = d.install AND s.app = d.app
     WHERE ${w.sql} GROUP BY ${cols} ORDER BY installs DESC LIMIT 200`,
    w.args,
  );
  return rows.map((r) => ({
    ...Object.fromEntries(group.split(", ").map((k) => [k, r[k]])),
    installs: Number(r.installs),
    sessions: Number(r.sessions),
    crash_install_pct: pct(Number(r.crashed), Number(r.installs)),
  }));
}
