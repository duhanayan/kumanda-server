# Kumanda push relay

Forwards match-found / your-turn notifications and Live Activity updates from the Kumanda desktop app to
Apple Push Notification service, so the APNs key stays on the relay and never ships to users' computers.

- **Stateless**: nothing is stored or logged.
- **Fixed vocabulary**: payloads are built from localization keys and Live Activity phase names only; the relay
  can't be used to send arbitrary text.
- **Limits**: 40 requests/min per device token, 300/min per IP (best effort, per isolate), 4 KB bodies.

API: see "Push relay" in [`docs/API.md`](../docs/API.md).

## Deploy on Deno Deploy (free tier)

1. Create an APNs key: Apple Developer → Certificates, IDs & Profiles → Keys → **+**, enable
   *Apple Push Notifications service (APNs)*, download `AuthKey_<KEYID>.p8` (only downloadable once).
2. Sign in at <https://dash.deno.com> with GitHub, **New Project** → link this repository, entry point
   `relay/main.ts`, no build step.
3. Project → Settings → Environment Variables:
   - `APNS_KEY_P8`: the full contents of the .p8 file (including the BEGIN/END lines)
   - `APNS_KEY_ID`: the 10-character Key ID
   - `APNS_TEAM_ID`: `Q6W9UH774Z`
   - `APNS_BUNDLE_ID`: `com.duhanayan.kumanda` (default)
4. Settings → Domains → add `push.kumanda.site`, then in Cloudflare DNS add the record Deno shows
   (a `CNAME` to the project's `*.deno.dev` host, **DNS only**, not proxied) and the TXT verification record.
5. Check: `curl https://push.kumanda.site/` → `kumanda push relay`.

The desktop app uses `https://push.kumanda.site` by default; set `KUMANDA_PUSH_RELAY` to point elsewhere or
`off` to disable it.

## Run locally

```bash
deno test --allow-env relay/
APNS_KEY_P8="$(cat AuthKey_XXXX.p8)" APNS_KEY_ID=XXXX APNS_TEAM_ID=Q6W9UH774Z deno run --allow-net --allow-env relay/main.ts
KUMANDA_PUSH_RELAY=http://localhost:8000 python3 server.py
```
