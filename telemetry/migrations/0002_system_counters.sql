-- League Remote telemetry, D1 schema v1 additions (2026-12): device setup per install, quality counters, and the
-- device setup and the action trail on error samples. Still nothing that identifies a person: `install` is the salted hash, hardware
-- fields are model names and sizes (no device or computer names, no serials), language only.

-- Latest known setup of each install (hardware, OS build, WebView and League client versions). One row per install
-- and app, overwritten on every accepted report; joins with installs_daily / error_installs on `install` answer
-- "which setups crash or are slow". Aged out with installs_daily.
CREATE TABLE install_systems (
  install    TEXT NOT NULL,
  app        TEXT NOT NULL,
  last_day   TEXT NOT NULL,
  version    TEXT NOT NULL,
  platform   TEXT NOT NULL,
  os         TEXT NOT NULL,
  device     TEXT NOT NULL,
  os_build   TEXT, edition TEXT, arch TEXT, cpu TEXT, cores INTEGER, ram_gb INTEGER, gpu TEXT, gpu_driver TEXT,
  board      TEXT, webview TEXT, league TEXT, locale TEXT, refresh_hz INTEGER, text_scale REAL, low_power INTEGER,
  screen     TEXT,
  PRIMARY KEY (install, app)
) WITHOUT ROWID;
CREATE INDEX install_systems_last_day ON install_systems (last_day);

-- Quality counters from performance summaries (connection drops, reconnect time, League launch time, ...).
-- n = occurrences, sum/max = milliseconds for timings.
CREATE TABLE perf_counters (
  day TEXT NOT NULL, app TEXT NOT NULL, version TEXT NOT NULL, platform TEXT NOT NULL, os_major TEXT NOT NULL,
  name TEXT NOT NULL,
  reports INTEGER NOT NULL DEFAULT 0, n INTEGER NOT NULL DEFAULT 0, sum INTEGER NOT NULL DEFAULT 0,
  max INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, app, version, platform, os_major, name)
) WITHOUT ROWID;

-- The reporting device's setup next to each kept sample (JSON object, same keys as install_systems).
ALTER TABLE error_samples ADD COLUMN system TEXT NOT NULL DEFAULT '{}';

-- The steps right before each kept sample: [{t: seconds before, c: screen|tap|action|phase|conn|result|app, m}].
ALTER TABLE error_samples ADD COLUMN trail TEXT NOT NULL DEFAULT '[]';
