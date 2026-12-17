# League Remote telemetry (error reports + performance summaries)

A Cloudflare Worker at `reports.leagueremote.com` that receives:

- **error reports** from the phone app and the desktop app (Dart/Flutter errors, iOS crash and hang diagnostics,
  connection problems, Python exceptions, the desktop's `crash.log`, League client (LCU) failures, updater and push
  relay failures), and
- **performance summaries** (per screen: frame build/raster time histograms, jank, thermal state, battery drain,
  request rate; per endpoint: latency histograms for phone→PC, desktop handlers, desktop→LCU; desktop CPU/memory;
  start time and session length),

stores them in **D1** as grouped counters, and shows them to the owner at `/admin`.

Clients: `kumanda_telemetry.py` (desktop), `lib/core/telemetry/` (kumanda-app). Contract: `docs/API.md` →
"Telemetry". The clients have `https://reports.leagueremote.com` built in (desktop `DEFAULT_URL`, packaged builds only; app
`TelemetryConfig.defaultUrl`). **Deploy this Worker before releasing them**: until then reports queue up (at most
10 per device) and are retried.

## Why this shape

- **Public endpoint, no secret in the apps.** Anything shipped in an app is public, so the Worker defends itself:
  strict versioned schemas (unknown fields rejected, every string has a pattern/length cap, every number a range),
  96 KB body cap, ≤10 reports per request, per-IP rate limit (Workers Rate Limiting binding, 30 requests/60 s),
  per-install daily quota (`DAILY_POSTS`, 60), per-report count cap (100), no CORS (browsers can't post to it),
  kill switch (`INGEST = "off"` → 503 + Retry-After 1 day). Later, if abuse shows up: App Attest / Play Integrity
  tokens (see telemetry-thoughts in the night folder).
- **Counters, not copies.** Identical errors share a fingerprint (app + kind + type + normalized top frames of our
  own code, line numbers and ids stripped; normalized message when there is no stack). One row per group,
  per-day counters per version / platform / OS major / device model, distinct installs per day, and at most
  5 samples per group (+ the first sample of every new version).
- **Exact percentiles across devices.** Clients count frame and latency times into fixed buckets
  (`src/hist.ts`); the Worker adds the buckets; the dashboard computes p50/p95/p99 from the sums.
- **Privacy.** Clients scrub before sending and the Worker scrubs again (`src/scrub.ts`): access keys, LCU
  passwords, auth headers, OS user names in paths, e-mails, Riot IDs (`name#tag`), PUUIDs, IPs, long tokens.
  The random install id is stored only as an HMAC with `INSTALL_SALT`; IP addresses are never stored (the rate
  limiter sees a hash). User-facing text: the privacy policy on leagueremote.com (kumanda-site).

## Storage and free-plan budget

D1 (free: 5 GB, 5M rows read/day, 100k rows written/day; indexed writes count extra rows).

| Request | Rows written (approx.) |
|---|---|
| error report with 1 report | 5-6 (group, daily, installs, sample when kept, quota) |
| performance summary, 10 screens + 20 endpoints | ~33 |

Phones send at most one summary per ~6 h of use and errors in batches, desktops one summary per 6 h of uptime.
At ~1,000 daily active devices that is ~30-40k rows/day: inside the free plan. Past ~2,500 daily devices move to
Workers Paid ($5/month: 50M rows written/month included) or move per-screen data to Workers Analytics Engine.
Workers free plan: 100k requests/day, 10 ms CPU per request (validation + hashing fit easily).

## Retention (daily cron, 03:17 UTC)

| Data | Kept |
|---|---|
| error samples (stack, context, last log lines) | 30 days |
| anything keyed by the (hashed) install id: `installs_daily`, `error_installs` | 90 days |
| daily aggregates (`error_daily`, `perf_*`) and error groups (since last seen) | 180 days |

## Endpoints

| | |
|---|---|
| `POST /v1/errors` | error reports, `202 {"ok":true,"groups":[fp…]}` |
| `POST /v1/perf` | performance summary, `202 {"ok":true}` |
| `GET /admin` | owner dashboard (page holds no data) |
| `GET /admin/api/…` | JSON: `overview`, `errors`, `error?fp=`, `screens?by=` (`screen`, `device`, `os`, `version`, `screen_device`), `requests` (`?by=os`), `process`; filters `days`, `app`, `platform`, `version` |

Client rules: 2xx → drop the batch; 400/404/405/413/415 → drop (bad data, never retried); 429/503/5xx/network →
keep and retry later (honour `Retry-After`, otherwise exponential backoff up to 6 h).

## Deploy (owner, from this folder)

Deployed 2026-12-17: D1 `league-remote-telemetry` (region EEUR, id in `wrangler.toml`), secrets `INSTALL_SALT` and
`ADMIN_TOKEN` set, Worker `league-remote-reports` live at `https://reports.leagueremote.com`. To ship a change:
`npx wrangler deploy` from this folder. The steps below are for a fresh account.

```bash
cd telemetry
npx wrangler login                                   # once
npx wrangler d1 create league-remote-telemetry       # copy the printed database_id into wrangler.toml
npx wrangler d1 migrations apply league-remote-telemetry --remote
openssl rand -base64 32 | npx wrangler secret put INSTALL_SALT
openssl rand -base64 32 | tee /dev/tty | npx wrangler secret put ADMIN_TOKEN   # keep it in your password manager
npx wrangler deploy                                  # creates reports.leagueremote.com (custom domain)
curl https://reports.leagueremote.com/               # → league remote reports
```

The clients already point at `https://reports.leagueremote.com` (desktop `kumanda_telemetry.DEFAULT_URL`, app
`TelemetryConfig.defaultUrl` in `lib/core/telemetry/telemetry_config.dart`); release them after this deploy.

### Dashboard access (pick one or both)

1. **Cloudflare Access (recommended, free up to 50 users):** Zero Trust → Access → Applications → Add →
   Self-hosted, domain `reports.leagueremote.com`, path `admin`, policy "Allow" → Emails → your address.
   Copy the application's **AUD tag** and your team domain (`<team>.cloudflareaccess.com`) into `wrangler.toml`
   (`ACCESS_AUD`, `ACCESS_TEAM_DOMAIN`) and deploy. The Worker verifies the `Cf-Access-Jwt-Assertion` JWT itself
   (RS256, `aud`, `iss`, `exp`), so a misconfigured Access app can't expose the data.
2. **Token:** open `https://reports.leagueremote.com/admin` and paste `ADMIN_TOKEN` when asked (kept in this tab's
   sessionStorage only), or `curl -H "Authorization: Bearer $TOKEN" https://reports.leagueremote.com/admin/api/errors`.

Without either, `/admin` answers 404.

### Queries from the terminal

`scripts/query.sh <errors, crashfree, screens, devices, requests or process> [days]` and `scripts/query.sh samples <fp>`
run SQL with your wrangler login (`--local` for `wrangler dev` data).

### iOS crash stacks

MetricKit stacks arrive unsymbolicated (`Runner + 123456`, plus the binaries' UUIDs on the last line). Keep each
release's Xcode archive, then: `scripts/symbolicate.sh <archive>/dSYMs < stack.txt`. Dart errors arrive with
function names because release builds are not obfuscated (if `--obfuscate --split-debug-info` is ever used, keep
the symbols per version and use `flutter symbolize`).

### GitHub issues (optional, off)

One issue per error group once it reaches `GITHUB_MIN_COUNT` occurrences; the issue holds the group summary only
(type, normalized title, top frames, version, count, a link to the dashboard), no logs or context.

```bash
# fine-grained token: only the target repo, "Issues: Read and write"
npx wrangler secret put GITHUB_TOKEN
# wrangler.toml: GITHUB_ISSUES = "on", GITHUB_REPO = "duhanayan/kumanda-server" (or a private repo), then deploy
```

### Kill switch

`INGEST = "off"` in `wrangler.toml` + `npx wrangler deploy`: every client gets 503 + `Retry-After: 86400` and keeps
its small queue. To delete everything: `npx wrangler d1 delete league-remote-telemetry`.

## Develop

```bash
deno task check                        # fmt + lint + unit tests (D1 emulated with node:sqlite)
printf 'ADMIN_TOKEN=%s\nINSTALL_SALT=dev\n' "$(openssl rand -hex 16)" > .dev.vars
npx wrangler d1 migrations apply league-remote-telemetry --local
npx wrangler dev --port 8788           # then KUMANDA_TELEMETRY=http://127.0.0.1:8788 for the desktop
```
