// Writes to D1. Every request is one quota statement plus one batch (a transaction). Duplicates become counters:
// a group row per fingerprint, per-day counters per version/platform/OS/device, a handful of samples per group.

import { fingerprint } from "./fingerprint.ts";
import type { Envelope, ErrorsBody, PerfBody, SystemInfo } from "./schema.ts";
import { scrub, scrubContext } from "./scrub.ts";

// Minimal D1 surface (Cloudflare D1 and the test shim both implement it).
export interface D1Result<T = Record<string, unknown>> {
  results?: T[];
}
export interface D1PreparedStatement {
  bind(...values: unknown[]): D1PreparedStatement;
  first<T = Record<string, unknown>>(): Promise<T | null>;
  all<T = Record<string, unknown>>(): Promise<D1Result<T>>;
  run(): Promise<unknown>;
}
export interface D1Database {
  prepare(sql: string): D1PreparedStatement;
  batch(statements: D1PreparedStatement[]): Promise<D1Result[]>;
}

export const SAMPLES_PER_GROUP = 5;
/** One report can say "this happened N times since the last send"; cap what a single install can add. */
export const MAX_COUNT_PER_REPORT = 100;

export const day = (now: number) => new Date(now * 1000).toISOString().slice(0, 10);
export const osMajor = (os: string) => os.match(/^\D*(\d+)/)?.[1] ?? os.slice(0, 12);

/** Salted hash of the random install id: the stored value can't be matched against a device's settings. */
export async function hashInstall(install: string, salt: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(salt),
    { name: "HMAC", hash: "SHA-256" },
    false,
    [
      "sign",
    ],
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(install));
  return [...new Uint8Array(sig)].slice(0, 12).map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Counts this request against the install's daily quota; returns the number of posts today including this one. */
export async function countPost(db: D1Database, env: Envelope, install: string, now: number): Promise<number> {
  const row = await db
    .prepare(
      `INSERT INTO installs_daily (day, install, app, version, platform, os_major, device, posts)
       VALUES (?, ?, ?, ?, ?, ?, ?, 1)
       ON CONFLICT (day, install, app) DO UPDATE SET posts = posts + 1, version = excluded.version,
         os_major = excluded.os_major, device = excluded.device
       RETURNING posts`,
    )
    .bind(day(now), install, env.app, env.version, env.platform, osMajor(env.os), env.device)
    .first<{ posts: number }>();
  return row?.posts ?? 1;
}

const SYSTEM_COLS: (keyof SystemInfo)[] = [
  "os_build",
  "edition",
  "arch",
  "cpu",
  "cores",
  "ram_gb",
  "gpu",
  "gpu_driver",
  "board",
  "webview",
  "league",
  "locale",
  "refresh_hz",
  "text_scale",
  "low_power",
  "screen",
];

/** Remembers the install's latest setup (only when the report carries one). Missing keys become NULL. */
export function systemStatement(db: D1Database, env: Envelope, install: string, now: number) {
  const sys = env.system;
  if (!sys) return null;
  const vals = SYSTEM_COLS.map((k) => {
    const v = sys[k];
    return v === undefined ? null : typeof v === "boolean" ? (v ? 1 : 0) : v;
  });
  return db.prepare(
    `INSERT INTO install_systems (install, app, last_day, version, platform, os, device, ${SYSTEM_COLS.join(", ")})
     VALUES (${Array(7 + SYSTEM_COLS.length).fill("?").join(", ")})
     ON CONFLICT (install, app) DO UPDATE SET last_day = excluded.last_day, version = excluded.version,
       platform = excluded.platform, os = excluded.os, device = excluded.device,
       ${SYSTEM_COLS.map((c) => `${c} = excluded.${c}`).join(", ")}`,
  ).bind(install, env.app, day(now), env.version, env.platform, env.os, env.device, ...vals);
}

export interface NewGroup {
  fp: string;
  total: number;
  app: string;
  kind: string;
  type: string;
  title: string;
  frames: string[];
  version: string;
  platform: string;
  issueUrl: string | null;
  fresh: boolean;
}

export async function storeErrors(db: D1Database, body: ErrorsBody, install: string, now: number): Promise<NewGroup[]> {
  const d = day(now);
  const os = osMajor(body.os);
  const stmts: D1PreparedStatement[] = [];
  const meta: Omit<NewGroup, "total" | "issueUrl" | "fresh">[] = [];
  let fatal = 0;
  for (const r of body.reports) {
    const clean = { ...r, type: scrub(r.type), message: scrub(r.message), stack: scrub(r.stack) };
    const { fp, frames, title } = await fingerprint(body.app, clean);
    const n = Math.min(r.count, MAX_COUNT_PER_REPORT);
    const f = r.fatal ? 1 : 0;
    fatal += f;
    stmts.push(
      db.prepare(
        `INSERT INTO error_groups (fp, app, kind, type, title, frames, fatal, total, first_seen, last_seen,
           first_version, last_version)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT (fp) DO UPDATE SET total = total + excluded.total, last_seen = excluded.last_seen,
           last_version = excluded.last_version, fatal = max(fatal, excluded.fatal)
         RETURNING total, issue_url, first_seen = ? AS fresh`,
      ).bind(
        fp,
        body.app,
        r.kind,
        clean.type,
        title,
        frames.join("\n"),
        f,
        n,
        now,
        now,
        body.version,
        body.version,
        now,
      ),
      db.prepare(
        `INSERT INTO error_daily (day, fp, version, platform, os_major, device, count, fatal) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT DO UPDATE SET count = count + excluded.count, fatal = fatal + excluded.fatal`,
      ).bind(d, fp, body.version, body.platform, os, body.device, n, f * n),
      db.prepare(`INSERT OR IGNORE INTO error_installs (day, fp, install) VALUES (?, ?, ?)`).bind(d, fp, install),
      // Keep a few samples per group, plus the first one of every new version.
      db.prepare(
        `INSERT INTO error_samples (fp, received, version, platform, os, device, message, stack, context, log, system, trail)
         SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
         WHERE (SELECT count(*) FROM error_samples WHERE fp = ?) < ?
            OR NOT EXISTS (SELECT 1 FROM error_samples WHERE fp = ? AND version = ?)`,
      ).bind(
        fp,
        now,
        body.version,
        body.platform,
        body.os,
        body.device,
        clean.message.slice(0, 2000),
        clean.stack,
        JSON.stringify(scrubContext(r.context)),
        JSON.stringify(r.log.map(scrub)),
        JSON.stringify(body.system ?? {}),
        JSON.stringify(r.trail.map((x) => ({ ...x, m: scrub(x.m) }))),
        fp,
        SAMPLES_PER_GROUP,
        fp,
        body.version,
      ),
    );
    meta.push({
      fp,
      app: body.app,
      kind: r.kind,
      type: clean.type,
      title,
      frames,
      version: body.version,
      platform: body.platform,
    });
  }
  if (fatal) {
    stmts.push(
      db.prepare(`UPDATE installs_daily SET fatal = fatal + ? WHERE day = ? AND install = ? AND app = ?`)
        .bind(fatal, d, install, body.app),
    );
  }
  const sys = systemStatement(db, body, install, now);
  if (sys) stmts.push(sys);
  const res = await db.batch(stmts);
  return meta.map((m, i) => {
    const row = (res[i * 4]?.results?.[0] ?? {}) as { total?: number; issue_url?: string | null; fresh?: number };
    return { ...m, total: row.total ?? 0, issueUrl: row.issue_url ?? null, fresh: row.fresh === 1 };
  });
}

export async function storePerf(db: D1Database, body: PerfBody, install: string, now: number): Promise<void> {
  const d = day(now);
  const os = osMajor(body.os);
  const dims = [d, body.app, body.version, body.platform, os];
  const stmts: D1PreparedStatement[] = [];
  const hcols = (p: string) => Array.from({ length: 11 }, (_, i) => `${p}${i}`);
  const add = (cols: string[]) => cols.map((c) => `${c} = ${c} + excluded.${c}`).join(", ");
  const screenCols = [
    "reports",
    "seconds",
    "frames",
    "jank",
    ...hcols("b"),
    ...hcols("r"),
    "t_fair",
    "t_serious",
    "t_critical",
    "batt_seconds",
    "batt_drop",
    "requests",
  ];
  for (const s of body.screens) {
    const values = [
      1,
      s.seconds,
      s.frames,
      s.jank,
      ...s.build,
      ...s.raster,
      s.thermal.fair,
      s.thermal.serious,
      s.thermal.critical,
      s.battery.seconds,
      s.battery.drop,
      s.requests,
    ];
    stmts.push(
      db.prepare(
        `INSERT INTO perf_screens (day, app, version, platform, os_major, device, screen, worst_ms, ${
          screenCols.join(", ")
        })
         VALUES (${Array(8 + screenCols.length).fill("?").join(", ")})
         ON CONFLICT DO UPDATE SET ${add(screenCols)}, worst_ms = max(worst_ms, excluded.worst_ms)`,
      ).bind(...dims, body.device, s.name, s.worst_ms, ...values),
    );
  }
  const reqCols = ["count", "errors", ...hcols("l")];
  for (const r of body.requests) {
    stmts.push(
      db.prepare(
        `INSERT INTO perf_requests (day, app, version, platform, os_major, kind, name, max_ms, ${reqCols.join(", ")})
         VALUES (${Array(8 + reqCols.length).fill("?").join(", ")})
         ON CONFLICT DO UPDATE SET ${add(reqCols)}, max_ms = max(max_ms, excluded.max_ms)`,
      ).bind(...dims, r.kind, r.name, r.max_ms, r.count, r.errors, ...r.lat),
    );
  }
  for (const c of body.counters) {
    stmts.push(
      db.prepare(
        `INSERT INTO perf_counters (day, app, version, platform, os_major, name, reports, n, sum, max)
         VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
         ON CONFLICT DO UPDATE SET reports = reports + 1, n = n + excluded.n, sum = sum + excluded.sum,
           max = max(max, excluded.max)`,
      ).bind(...dims, c.name, c.n, c.sum, c.max),
    );
  }
  const sys = systemStatement(db, body, install, now);
  if (sys) stmts.push(sys);
  const p = body.process;
  const st = body.sessions.start_ms;
  stmts.push(
    db.prepare(
      `INSERT INTO perf_process (day, app, version, platform, os_major, device, runtime, reports, sessions, seconds,
         cpu_samples, cpu_sum, cpu_max, rss_sum, rss_max, start_n, start_ms_sum, start_ms_max)
       VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
       ON CONFLICT DO UPDATE SET reports = reports + 1, sessions = sessions + excluded.sessions,
         seconds = seconds + excluded.seconds, cpu_samples = cpu_samples + excluded.cpu_samples,
         cpu_sum = cpu_sum + excluded.cpu_sum, cpu_max = max(cpu_max, excluded.cpu_max),
         rss_sum = rss_sum + excluded.rss_sum, rss_max = max(rss_max, excluded.rss_max),
         start_n = start_n + excluded.start_n, start_ms_sum = start_ms_sum + excluded.start_ms_sum,
         start_ms_max = max(start_ms_max, excluded.start_ms_max)`,
    ).bind(
      ...dims,
      body.device,
      body.runtime ?? "-",
      body.sessions.count,
      body.sessions.seconds,
      p?.samples ?? 0,
      p ? p.cpu_avg * p.samples : 0,
      p?.cpu_max ?? 0,
      p ? p.rss_avg_mb * p.samples : 0,
      p?.rss_max_mb ?? 0,
      st.n,
      st.sum,
      st.max,
    ),
    db.prepare(`UPDATE installs_daily SET sessions = sessions + ? WHERE day = ? AND install = ? AND app = ?`).bind(
      body.sessions.count,
      d,
      install,
      body.app,
    ),
  );
  await db.batch(stmts);
}

/** Daily cron: age out what we don't need any more (README → Retention). */
export const RETENTION_DAYS = { samples: 30, installs: 90, aggregates: 180, groups: 180 };

export async function prune(db: D1Database, now: number) {
  const before = (days: number) => day(now - days * 86400);
  await db.batch([
    db.prepare(`DELETE FROM error_samples WHERE received < ?`).bind(now - RETENTION_DAYS.samples * 86400),
    db.prepare(`DELETE FROM error_installs WHERE day < ?`).bind(before(RETENTION_DAYS.installs)),
    db.prepare(`DELETE FROM installs_daily WHERE day < ?`).bind(before(RETENTION_DAYS.installs)),
    db.prepare(`DELETE FROM install_systems WHERE last_day < ?`).bind(before(RETENTION_DAYS.installs)),
    db.prepare(`DELETE FROM perf_counters WHERE day < ?`).bind(before(RETENTION_DAYS.aggregates)),
    db.prepare(`DELETE FROM error_daily WHERE day < ?`).bind(before(RETENTION_DAYS.aggregates)),
    db.prepare(`DELETE FROM perf_screens WHERE day < ?`).bind(before(RETENTION_DAYS.aggregates)),
    db.prepare(`DELETE FROM perf_requests WHERE day < ?`).bind(before(RETENTION_DAYS.aggregates)),
    db.prepare(`DELETE FROM perf_process WHERE day < ?`).bind(before(RETENTION_DAYS.aggregates)),
    db.prepare(`DELETE FROM error_groups WHERE last_seen < ?`).bind(now - RETENTION_DAYS.groups * 86400),
  ]);
}
