-- League Remote telemetry, D1 schema v1. Apply with `npx wrangler d1 migrations apply telemetry --remote`.
-- Nothing here identifies a person: `install` is a salted hash of a random per-install id, IPs are never stored,
-- text fields are scrubbed by the client and again by the Worker. Rows age out in the daily cron (see README).

-- One row per error group (fingerprint = normalized stack/message, see src/fingerprint.ts). Counters, not copies.
CREATE TABLE error_groups (
  fp            TEXT PRIMARY KEY,
  app           TEXT NOT NULL,          -- mobile | desktop
  kind          TEXT NOT NULL,          -- dart, native_crash, python, connection, ...
  type          TEXT NOT NULL,          -- exception type / signal / error code
  title         TEXT NOT NULL,          -- scrubbed, normalized first line
  frames        TEXT NOT NULL,          -- normalized top frames, one per line
  fatal         INTEGER NOT NULL DEFAULT 0,
  total         INTEGER NOT NULL DEFAULT 0,
  first_seen    INTEGER NOT NULL,       -- unix seconds
  last_seen     INTEGER NOT NULL,
  first_version TEXT NOT NULL,
  last_version  TEXT NOT NULL,
  issue_url     TEXT                    -- set when forwarded to GitHub (optional feature)
);
CREATE INDEX error_groups_last_seen ON error_groups (last_seen);

-- Per day / group / version / platform / OS major / device model occurrence counts.
CREATE TABLE error_daily (
  day      TEXT NOT NULL,               -- YYYY-MM-DD (UTC)
  fp       TEXT NOT NULL,
  version  TEXT NOT NULL,
  platform TEXT NOT NULL,
  os_major TEXT NOT NULL,
  device   TEXT NOT NULL,
  count    INTEGER NOT NULL DEFAULT 0,
  fatal    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, fp, version, platform, os_major, device)
) WITHOUT ROWID;

-- Distinct installs hit by a group per day ("how many users are affected").
CREATE TABLE error_installs (
  day     TEXT NOT NULL,
  fp      TEXT NOT NULL,
  install TEXT NOT NULL,
  PRIMARY KEY (day, fp, install)
) WITHOUT ROWID;

-- A few full (scrubbed) examples per group: stack, context, last log lines.
CREATE TABLE error_samples (
  id       INTEGER PRIMARY KEY,
  fp       TEXT NOT NULL,
  received INTEGER NOT NULL,
  version  TEXT NOT NULL,
  platform TEXT NOT NULL,
  os       TEXT NOT NULL,
  device   TEXT NOT NULL,
  message  TEXT NOT NULL,
  stack    TEXT NOT NULL,
  context  TEXT NOT NULL,               -- JSON object
  log      TEXT NOT NULL                -- JSON array of strings
);
CREATE INDEX error_samples_fp ON error_samples (fp, received);

-- Installs seen per day: active-install counts, crash-free share, and the per-install daily quota.
CREATE TABLE installs_daily (
  day      TEXT NOT NULL,
  install  TEXT NOT NULL,
  app      TEXT NOT NULL,
  version  TEXT NOT NULL,
  platform TEXT NOT NULL,
  os_major TEXT NOT NULL,
  device   TEXT NOT NULL,
  posts    INTEGER NOT NULL DEFAULT 0,  -- accepted requests today (quota)
  fatal    INTEGER NOT NULL DEFAULT 0,  -- fatal errors reported today
  sessions INTEGER NOT NULL DEFAULT 0,  -- sessions reported by performance summaries
  PRIMARY KEY (day, install, app)
) WITHOUT ROWID;

-- Performance: per screen. b* = build-time histogram, r* = raster-time histogram (src/hist.ts FRAME_BOUNDS).
CREATE TABLE perf_screens (
  day TEXT NOT NULL, app TEXT NOT NULL, version TEXT NOT NULL, platform TEXT NOT NULL, os_major TEXT NOT NULL,
  device TEXT NOT NULL, screen TEXT NOT NULL,
  reports INTEGER NOT NULL DEFAULT 0, seconds INTEGER NOT NULL DEFAULT 0, frames INTEGER NOT NULL DEFAULT 0,
  jank INTEGER NOT NULL DEFAULT 0, worst_ms INTEGER NOT NULL DEFAULT 0,
  b0 INTEGER NOT NULL DEFAULT 0, b1 INTEGER NOT NULL DEFAULT 0, b2 INTEGER NOT NULL DEFAULT 0, b3 INTEGER NOT NULL DEFAULT 0,
  b4 INTEGER NOT NULL DEFAULT 0, b5 INTEGER NOT NULL DEFAULT 0, b6 INTEGER NOT NULL DEFAULT 0, b7 INTEGER NOT NULL DEFAULT 0,
  b8 INTEGER NOT NULL DEFAULT 0, b9 INTEGER NOT NULL DEFAULT 0, b10 INTEGER NOT NULL DEFAULT 0,
  r0 INTEGER NOT NULL DEFAULT 0, r1 INTEGER NOT NULL DEFAULT 0, r2 INTEGER NOT NULL DEFAULT 0, r3 INTEGER NOT NULL DEFAULT 0,
  r4 INTEGER NOT NULL DEFAULT 0, r5 INTEGER NOT NULL DEFAULT 0, r6 INTEGER NOT NULL DEFAULT 0, r7 INTEGER NOT NULL DEFAULT 0,
  r8 INTEGER NOT NULL DEFAULT 0, r9 INTEGER NOT NULL DEFAULT 0, r10 INTEGER NOT NULL DEFAULT 0,
  t_fair INTEGER NOT NULL DEFAULT 0, t_serious INTEGER NOT NULL DEFAULT 0, t_critical INTEGER NOT NULL DEFAULT 0,
  batt_seconds INTEGER NOT NULL DEFAULT 0,  -- seconds on battery (not charging) while measured
  batt_drop INTEGER NOT NULL DEFAULT 0,     -- battery used in that time, in permille
  requests INTEGER NOT NULL DEFAULT 0,      -- network requests made while on this screen
  PRIMARY KEY (day, app, version, platform, os_major, device, screen)
) WITHOUT ROWID;

-- Performance: request latency. kind = phone (phone -> PC), api (desktop handler), lcu (desktop -> League client),
-- remote (desktop -> internet). l* = latency histogram (src/hist.ts LATENCY_BOUNDS).
CREATE TABLE perf_requests (
  day TEXT NOT NULL, app TEXT NOT NULL, version TEXT NOT NULL, platform TEXT NOT NULL, os_major TEXT NOT NULL,
  kind TEXT NOT NULL, name TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0, max_ms INTEGER NOT NULL DEFAULT 0,
  l0 INTEGER NOT NULL DEFAULT 0, l1 INTEGER NOT NULL DEFAULT 0, l2 INTEGER NOT NULL DEFAULT 0, l3 INTEGER NOT NULL DEFAULT 0,
  l4 INTEGER NOT NULL DEFAULT 0, l5 INTEGER NOT NULL DEFAULT 0, l6 INTEGER NOT NULL DEFAULT 0, l7 INTEGER NOT NULL DEFAULT 0,
  l8 INTEGER NOT NULL DEFAULT 0, l9 INTEGER NOT NULL DEFAULT 0, l10 INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, app, version, platform, os_major, kind, name)
) WITHOUT ROWID;

-- Performance: per session / process (desktop CPU and memory, app start time, session length).
CREATE TABLE perf_process (
  day TEXT NOT NULL, app TEXT NOT NULL, version TEXT NOT NULL, platform TEXT NOT NULL, os_major TEXT NOT NULL,
  device TEXT NOT NULL, runtime TEXT NOT NULL,  -- e.g. python 3.12 (desktop), '-' (mobile)
  reports INTEGER NOT NULL DEFAULT 0, sessions INTEGER NOT NULL DEFAULT 0, seconds INTEGER NOT NULL DEFAULT 0,
  cpu_samples INTEGER NOT NULL DEFAULT 0, cpu_sum REAL NOT NULL DEFAULT 0, cpu_max REAL NOT NULL DEFAULT 0,
  rss_sum REAL NOT NULL DEFAULT 0, rss_max REAL NOT NULL DEFAULT 0,
  start_n INTEGER NOT NULL DEFAULT 0, start_ms_sum INTEGER NOT NULL DEFAULT 0, start_ms_max INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, app, version, platform, os_major, device, runtime)
) WITHOUT ROWID;
