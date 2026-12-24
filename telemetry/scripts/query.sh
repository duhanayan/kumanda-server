#!/bin/sh
# Owner-only queries straight against D1 (uses your `npx wrangler login`; no token in the repo).
# Usage: scripts/query.sh <name> [days] [--local]
#   errors      top error groups (fatal first)
#   crashfree   active installs and crash-free share per app/version/platform
#   screens     slowest / hottest screens (frame-time histogram sums; the dashboard computes percentiles)
#   devices     jank, heat and battery per device model and OS
#   requests    request volume, errors and worst latency per endpoint
#   process     desktop CPU / memory / start time per OS and version
#   samples FP  latest samples of one error group
# The dashboard (https://reports.leagueremote.com/admin) shows the same with percentiles.
set -eu
cd "$(dirname "$0")/.."
name=${1:-errors}
days=${2:-7}
case "$days" in '' | *[!0-9]*) days=7 ;; esac  # `samples <fingerprint>` passes a fingerprint here, not a number
where="--remote"
for a in "$@"; do [ "$a" = "--local" ] && where="--local"; done
since="date('now', '-$((days - 1)) days')"
case "$name" in
  errors) sql="SELECT g.fp, g.app, g.kind, g.type, substr(g.title,1,60) AS title, g.fatal, sum(d.count) AS n,
      (SELECT count(DISTINCT install) FROM error_installs i WHERE i.fp = g.fp AND i.day >= $since) AS installs,
      g.first_version, g.last_version FROM error_daily d JOIN error_groups g ON g.fp = d.fp
      WHERE d.day >= $since GROUP BY g.fp ORDER BY g.fatal DESC, n DESC LIMIT 30" ;;
  crashfree) sql="SELECT app, version, platform, count(DISTINCT install) AS installs,
      round(100.0 * (count(DISTINCT install) - count(DISTINCT CASE WHEN fatal > 0 THEN install END)) / count(DISTINCT install), 1) AS crash_free_pct,
      sum(sessions) AS sessions, sum(fatal) AS fatal FROM installs_daily WHERE day >= $since
      GROUP BY app, version, platform ORDER BY app, version DESC" ;;
  screens) sql="SELECT screen, round(sum(seconds) / 3600.0, 1) AS hours, round(1.0 * sum(frames) / max(sum(seconds), 1), 1) AS fps,
      round(100.0 * sum(jank) / max(sum(frames), 1), 1) AS jank_pct, max(worst_ms) AS worst_ms,
      round(100.0 * (sum(t_serious) + sum(t_critical)) / max(sum(seconds), 1), 1) AS hot_pct,
      round(sum(batt_drop) / 10.0 / max(sum(batt_seconds) / 3600.0, 0.01), 1) AS drain_pct_h
      FROM perf_screens WHERE day >= $since GROUP BY screen ORDER BY hours DESC" ;;
  devices) sql="SELECT platform, os_major, device, round(sum(seconds) / 3600.0, 1) AS hours,
      round(100.0 * sum(jank) / max(sum(frames), 1), 1) AS jank_pct,
      round(100.0 * (sum(t_serious) + sum(t_critical)) / max(sum(seconds), 1), 1) AS hot_pct,
      round(sum(batt_drop) / 10.0 / max(sum(batt_seconds) / 3600.0, 0.01), 1) AS drain_pct_h
      FROM perf_screens WHERE day >= $since GROUP BY platform, os_major, device ORDER BY jank_pct DESC" ;;
  requests) sql="SELECT app, kind, name, sum(count) AS n, round(100.0 * sum(errors) / max(sum(count), 1), 1) AS err_pct,
      max(max_ms) AS max_ms, sum(l7 + l8 + l9 + l10) AS over_1s FROM perf_requests WHERE day >= $since
      GROUP BY app, kind, name ORDER BY over_1s DESC, n DESC LIMIT 40" ;;
  process) sql="SELECT platform, os_major, version, runtime, sum(sessions) AS sessions,
      round(sum(cpu_sum) / max(sum(cpu_samples), 1), 1) AS cpu_avg, max(cpu_max) AS cpu_max,
      round(sum(rss_sum) / max(sum(cpu_samples), 1)) AS rss_avg_mb, max(rss_max) AS rss_max_mb,
      round(1.0 * sum(start_ms_sum) / max(sum(start_n), 1)) AS start_ms FROM perf_process
      WHERE day >= $since AND app = 'desktop' GROUP BY platform, os_major, version, runtime" ;;
  samples) fp=${2:?fingerprint}; case "$fp" in *[!0-9a-f]*) echo "bad fingerprint" >&2; exit 2 ;; esac
      sql="SELECT datetime(received, 'unixepoch') AS at, version, platform, os, device, message, stack, context, log
      FROM error_samples WHERE fp = '$fp' ORDER BY received DESC LIMIT 5" ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
exec npx wrangler d1 execute league-remote-telemetry "$where" --command "$sql"
