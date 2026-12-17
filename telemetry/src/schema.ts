// Strict request schemas (version 1). Unknown fields are rejected, every string has a pattern or a length cap,
// every number a range. A future client that needs more sends `"v": 2` and the Worker learns v2 first.
// Contract: docs/API.md → "Telemetry".

import { BUCKETS } from "./hist.ts";

export const SCHEMA_VERSION = 1;
export const MAX_BODY = 96 * 1024;

export const APPS = ["mobile", "desktop"] as const;
export const PLATFORMS = ["ios", "android", "macos", "windows", "linux"] as const;
export const ERROR_KINDS = [
  "dart", // uncaught Dart error (PlatformDispatcher / zone)
  "flutter", // FlutterError (build/layout/paint)
  "native_crash", // iOS MetricKit crash diagnostic, Android ApplicationExitInfo
  "native_hang", // iOS MetricKit hang diagnostic, Android ANR
  "connection", // phone could not reach / lost the PC
  "python", // uncaught exception on the desktop (sys / threading excepthook)
  "handler", // desktop HTTP handler error (error.log)
  "crash_log", // desktop crash.log found on the next start
  "lcu", // League client API problem
  "updater", // desktop updater failure
  "relay", // push relay unreachable / rejected
  "webview", // desktop window could not open
  "action", // something the user tried did not work (non-2xx, timeout, screen data failed to load); not a crash
] as const;
export const TRAIL_KINDS = ["screen", "tap", "action", "phase", "conn", "result", "app"] as const;
export const REQUEST_KINDS = ["phone", "api", "lcu", "remote"] as const;

export type App = typeof APPS[number];

export interface Envelope {
  v: number;
  install: string;
  app: App;
  version: string;
  build?: string;
  platform: typeof PLATFORMS[number];
  os: string;
  device: string;
  runtime?: string;
  system?: SystemInfo;
}

/** Hardware and software of the device, for "which setups are slow or crash". Nothing that names a person or a
 * device: no device or computer names, no serial numbers, no vendor ids, language only (no region). */
export interface SystemInfo {
  os_build?: string;
  edition?: string;
  arch?: string;
  cpu?: string;
  cores?: number;
  ram_gb?: number;
  gpu?: string;
  gpu_driver?: string;
  board?: string;
  webview?: string;
  league?: string;
  locale?: string;
  refresh_hz?: number;
  text_scale?: number;
  low_power?: boolean;
  screen?: string;
}

/** A named quality event in a performance period: how often (`n`) and, for timings, total and longest ms. */
export interface Counter {
  name: string;
  n: number;
  sum: number;
  max: number;
}

export interface ErrorReport {
  kind: typeof ERROR_KINDS[number];
  fatal: boolean;
  at: number;
  type: string;
  message: string;
  stack: string;
  context: Record<string, string | number | boolean>;
  log: string[];
  count: number;
  trail: TrailItem[];
}

/** What happened right before a report: names and codes only (screens, buttons, actions, phases, results). */
export interface TrailItem {
  t: number; // seconds before the report
  c: typeof TRAIL_KINDS[number];
  m: string;
}

export interface ErrorsBody extends Envelope {
  reports: ErrorReport[];
}

export interface ScreenStats {
  name: string;
  seconds: number;
  frames: number;
  jank: number;
  worst_ms: number;
  build: number[];
  raster: number[];
  thermal: { fair: number; serious: number; critical: number };
  battery: { seconds: number; drop: number };
  requests: number;
}

export interface RequestStats {
  kind: typeof REQUEST_KINDS[number];
  name: string;
  count: number;
  errors: number;
  max_ms: number;
  lat: number[];
}

export interface PerfBody extends Envelope {
  period: { start: number; end: number };
  sessions: { count: number; seconds: number; start_ms: { n: number; sum: number; max: number } };
  screens: ScreenStats[];
  requests: RequestStats[];
  process: { samples: number; cpu_avg: number; cpu_max: number; rss_avg_mb: number; rss_max_mb: number } | null;
  counters: Counter[];
}

export class SchemaError extends Error {}

type Obj = Record<string, unknown>;

const RE = {
  install: /^[A-Za-z0-9_-]{16,64}$/,
  version: /^[0-9]{1,3}(\.[0-9]{1,4}){1,3}([+-][A-Za-z0-9.]{1,16})?$/,
  build: /^[0-9]{1,9}$/,
  os: /^[A-Za-z0-9 ._()-]{1,40}$/,
  device: /^[A-Za-z0-9 ,._()+-]{1,48}$/,
  runtime: /^[a-z]{1,10} [0-9][0-9.]{0,15}$/,
  contextKey: /^[a-z][a-z0-9_]{0,31}$/,
  screen: /^[a-z][A-Za-z0-9_/.-]{0,47}$/,
  request: /^[A-Z]{3,7} \/[A-Za-z0-9_/{}.:@-]{0,95}$/,
  hardware: /^[A-Za-z0-9 ,._()@+\/-]{1,64}$/,
  label: /^[A-Za-z0-9 ._()+-]{1,40}$/,
  arch: /^[a-z0-9_]{1,16}$/,
  dotted: /^[0-9][0-9.]{0,31}$/,
  locale: /^[a-z]{2,3}$/,
  screenSize: /^[0-9]{2,5}x[0-9]{2,5}$/,
  counter: /^[a-z][a-z0-9_.]{0,47}$/,
  trail: /^[A-Za-z0-9 _.\/:#=<>{}()+-]{1,80}$/,
};

const SYSTEM_KEYS = [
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

function fail(path: string, why: string): never {
  throw new SchemaError(`${path}: ${why}`);
}

function obj(v: unknown, path: string, allowed: readonly string[]): Obj {
  if (typeof v !== "object" || v === null || Array.isArray(v)) fail(path, "must be an object");
  for (const k of Object.keys(v as Obj)) if (!allowed.includes(k)) fail(`${path}.${k}`, "unknown field");
  return v as Obj;
}

function record(v: unknown, path: string): Obj {
  if (typeof v !== "object" || v === null || Array.isArray(v)) fail(path, "must be an object");
  return v as Obj;
}

function str(v: unknown, path: string, max: number, re?: RegExp): string {
  if (typeof v !== "string") fail(path, "must be a string");
  if (v.length > max) fail(path, `longer than ${max}`);
  if (re && !re.test(v)) fail(path, "bad format");
  return v;
}

function int(v: unknown, path: string, min: number, max: number): number {
  if (typeof v !== "number" || !Number.isInteger(v)) fail(path, "must be an integer");
  if (v < min || v > max) fail(path, `out of range ${min}..${max}`);
  return v;
}

function num(v: unknown, path: string, min: number, max: number): number {
  if (typeof v !== "number" || !Number.isFinite(v)) fail(path, "must be a number");
  if (v < min || v > max) fail(path, `out of range ${min}..${max}`);
  return v;
}

function oneOf<T extends string>(v: unknown, path: string, values: readonly T[]): T {
  if (typeof v !== "string" || !values.includes(v as T)) fail(path, `must be one of ${values.join(", ")}`);
  return v as T;
}

function arr(v: unknown, path: string, max: number, min = 0): unknown[] {
  if (!Array.isArray(v)) fail(path, "must be an array");
  if (v.length > max || v.length < min) fail(path, `must have ${min}..${max} items`);
  return v;
}

function hist(v: unknown, path: string): number[] {
  const a = arr(v, path, BUCKETS, BUCKETS);
  return a.map((x, i) => int(x, `${path}[${i}]`, 0, 10_000_000));
}

const ENVELOPE = ["v", "install", "app", "version", "build", "platform", "os", "device", "runtime", "system"];

function system(v: unknown): SystemInfo | undefined {
  if (v === undefined) return undefined;
  const o = obj(v, "system", SYSTEM_KEYS);
  const out: SystemInfo = {};
  const s = (k: keyof SystemInfo, max: number, re: RegExp) => {
    if (o[k] !== undefined) (out as Obj)[k] = str(o[k], `system.${k}`, max, re);
  };
  s("os_build", 32, RE.label);
  s("edition", 32, RE.label);
  s("arch", 16, RE.arch);
  s("cpu", 64, RE.hardware);
  s("gpu", 64, RE.hardware);
  s("gpu_driver", 32, RE.dotted);
  s("board", 64, RE.hardware);
  s("webview", 40, RE.label);
  s("league", 32, RE.dotted);
  s("locale", 3, RE.locale);
  s("screen", 11, RE.screenSize);
  if (o.cores !== undefined) out.cores = int(o.cores, "system.cores", 1, 1024);
  if (o.ram_gb !== undefined) out.ram_gb = int(o.ram_gb, "system.ram_gb", 0, 65536);
  if (o.refresh_hz !== undefined) out.refresh_hz = int(o.refresh_hz, "system.refresh_hz", 0, 1000);
  if (o.text_scale !== undefined) out.text_scale = num(o.text_scale, "system.text_scale", 0.5, 5);
  if (o.low_power !== undefined) {
    if (typeof o.low_power !== "boolean") fail("system.low_power", "must be a boolean");
    out.low_power = o.low_power;
  }
  return out;
}

function envelope(o: Obj): Envelope {
  if (o.v !== SCHEMA_VERSION) fail("v", `unsupported schema version (this server speaks ${SCHEMA_VERSION})`);
  return {
    v: SCHEMA_VERSION,
    install: str(o.install, "install", 64, RE.install),
    app: oneOf(o.app, "app", APPS),
    version: str(o.version, "version", 32, RE.version),
    build: o.build === undefined ? undefined : str(o.build, "build", 9, RE.build),
    platform: oneOf(o.platform, "platform", PLATFORMS),
    os: str(o.os, "os", 40, RE.os),
    device: str(o.device, "device", 48, RE.device),
    runtime: o.runtime === undefined ? undefined : str(o.runtime, "runtime", 28, RE.runtime),
    system: system(o.system),
  };
}

/** Seconds since epoch that a report may carry: not older than 30 days, not more than 1 day ahead. */
function timestamp(v: unknown, path: string, now: number): number {
  return int(v, path, now - 30 * 86400, now + 86400);
}

export function parseErrors(raw: unknown, now: number): ErrorsBody {
  const o = obj(raw, "body", [...ENVELOPE, "reports"]);
  const env = envelope(o);
  const reports = arr(o.reports, "reports", 10, 1).map((r, i) => {
    const p = `reports[${i}]`;
    const x = obj(r, p, ["kind", "fatal", "at", "type", "message", "stack", "context", "log", "count", "trail"]);
    if (typeof x.fatal !== "boolean") fail(`${p}.fatal`, "must be a boolean");
    const ctx = x.context === undefined ? {} : record(x.context, `${p}.context`);
    const keys = Object.keys(ctx);
    if (keys.length > 16) fail(`${p}.context`, "more than 16 keys");
    const context: Record<string, string | number | boolean> = {};
    for (const k of keys) {
      if (!RE.contextKey.test(k)) fail(`${p}.context.${k}`, "bad key");
      const v = ctx[k];
      if (typeof v === "string") context[k] = str(v, `${p}.context.${k}`, 200);
      else if (typeof v === "number") context[k] = num(v, `${p}.context.${k}`, -1e12, 1e12);
      else if (typeof v === "boolean") context[k] = v;
      else fail(`${p}.context.${k}`, "must be a string, number or boolean");
    }
    return {
      kind: oneOf(x.kind, `${p}.kind`, ERROR_KINDS),
      fatal: x.fatal,
      at: timestamp(x.at, `${p}.at`, now),
      type: str(x.type, `${p}.type`, 120, /^[^\n]{1,120}$/),
      message: str(x.message ?? "", `${p}.message`, 2000),
      stack: str(x.stack ?? "", `${p}.stack`, 16000),
      context,
      log: x.log === undefined ? [] : arr(x.log, `${p}.log`, 40).map((l, j) => str(l, `${p}.log[${j}]`, 300)),
      count: x.count === undefined ? 1 : int(x.count, `${p}.count`, 1, 10000),
      trail: x.trail === undefined ? [] : arr(x.trail, `${p}.trail`, 40).map((it, j) => {
        const q = `${p}.trail[${j}]`;
        const y = obj(it, q, ["t", "c", "m"]);
        return {
          t: int(y.t, `${q}.t`, 0, 86400),
          c: oneOf(y.c, `${q}.c`, TRAIL_KINDS),
          m: str(y.m, `${q}.m`, 80, RE.trail),
        };
      }),
    };
  });
  return { ...env, reports };
}

export function parsePerf(raw: unknown, now: number): PerfBody {
  const o = obj(raw, "body", [...ENVELOPE, "period", "sessions", "screens", "requests", "process", "counters"]);
  const env = envelope(o);
  const per = obj(o.period, "period", ["start", "end"]);
  const start = timestamp(per.start, "period.start", now);
  const end = timestamp(per.end, "period.end", now);
  if (end < start || end - start > 8 * 86400) fail("period", "end must be after start, at most 8 days");
  const span = Math.max(end - start, 1);
  const s = obj(o.sessions, "sessions", ["count", "seconds", "start_ms"]);
  const st = s.start_ms === undefined
    ? { n: 0, sum: 0, max: 0 }
    : obj(s.start_ms, "sessions.start_ms", ["n", "sum", "max"]);
  const screens = arr(o.screens ?? [], "screens", 40).map((r, i) => {
    const p = `screens[${i}]`;
    const x = obj(r, p, [
      "name",
      "seconds",
      "frames",
      "jank",
      "worst_ms",
      "build",
      "raster",
      "thermal",
      "battery",
      "requests",
    ]);
    const seconds = int(x.seconds, `${p}.seconds`, 0, span + 60);
    const frames = int(x.frames, `${p}.frames`, 0, (seconds + 1) * 130);
    const th = x.thermal === undefined ? {} : obj(x.thermal, `${p}.thermal`, ["fair", "serious", "critical"]);
    const ba = x.battery === undefined ? {} : obj(x.battery, `${p}.battery`, ["seconds", "drop"]);
    return {
      name: str(x.name, `${p}.name`, 48, RE.screen),
      seconds,
      frames,
      jank: int(x.jank, `${p}.jank`, 0, frames),
      worst_ms: int(x.worst_ms ?? 0, `${p}.worst_ms`, 0, 600_000),
      build: hist(x.build, `${p}.build`),
      raster: hist(x.raster, `${p}.raster`),
      thermal: {
        fair: int(th.fair ?? 0, `${p}.thermal.fair`, 0, seconds),
        serious: int(th.serious ?? 0, `${p}.thermal.serious`, 0, seconds),
        critical: int(th.critical ?? 0, `${p}.thermal.critical`, 0, seconds),
      },
      battery: {
        seconds: int(ba.seconds ?? 0, `${p}.battery.seconds`, 0, seconds),
        drop: int(ba.drop ?? 0, `${p}.battery.drop`, 0, 1000),
      },
      requests: int(x.requests ?? 0, `${p}.requests`, 0, 10_000_000),
    };
  });
  const requests = arr(o.requests ?? [], "requests", 80).map((r, i) => {
    const p = `requests[${i}]`;
    const x = obj(r, p, ["kind", "name", "count", "errors", "max_ms", "lat"]);
    const count = int(x.count, `${p}.count`, 0, 10_000_000);
    return {
      kind: oneOf(x.kind, `${p}.kind`, REQUEST_KINDS),
      name: str(x.name, `${p}.name`, 104, RE.request),
      count,
      errors: int(x.errors ?? 0, `${p}.errors`, 0, count),
      max_ms: int(x.max_ms ?? 0, `${p}.max_ms`, 0, 3_600_000),
      lat: hist(x.lat, `${p}.lat`),
    };
  });
  let process: PerfBody["process"] = null;
  if (o.process !== undefined && o.process !== null) {
    const x = obj(o.process, "process", ["samples", "cpu_avg", "cpu_max", "rss_avg_mb", "rss_max_mb"]);
    process = {
      samples: int(x.samples, "process.samples", 0, 1_000_000),
      cpu_avg: num(x.cpu_avg, "process.cpu_avg", 0, 6400),
      cpu_max: num(x.cpu_max, "process.cpu_max", 0, 6400),
      rss_avg_mb: num(x.rss_avg_mb, "process.rss_avg_mb", 0, 65536),
      rss_max_mb: num(x.rss_max_mb, "process.rss_max_mb", 0, 65536),
    };
  }
  const seen = new Set<string>();
  const counters = arr(o.counters ?? [], "counters", 60).map((r, i) => {
    const p = `counters[${i}]`;
    const x = obj(r, p, ["name", "n", "sum", "max"]);
    const name = str(x.name, `${p}.name`, 48, RE.counter);
    if (seen.has(name)) fail(`${p}.name`, "duplicate");
    seen.add(name);
    return {
      name,
      n: int(x.n, `${p}.n`, 0, 10_000_000),
      sum: int(x.sum ?? 0, `${p}.sum`, 0, 1_000_000_000_000),
      max: int(x.max ?? 0, `${p}.max`, 0, 1_000_000_000),
    };
  });
  return {
    ...env,
    period: { start, end },
    sessions: {
      count: int(s.count, "sessions.count", 0, 10000),
      seconds: int(s.seconds, "sessions.seconds", 0, span + 60),
      start_ms: {
        n: int(st.n ?? 0, "sessions.start_ms.n", 0, 10000),
        sum: int(st.sum ?? 0, "sessions.start_ms.sum", 0, 10000 * 600_000),
        max: int(st.max ?? 0, "sessions.start_ms.max", 0, 600_000),
      },
    },
    screens,
    requests,
    process,
    counters,
  };
}
