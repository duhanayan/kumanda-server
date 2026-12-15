# Kumanda push relay

Forwards match-found / your-turn notifications and Live Activity updates from the Kumanda desktop app to
Apple Push Notification service, so the APNs key stays on the relay and never ships to users' computers.

- **Stateless**: nothing is stored or logged.
- **Fixed vocabulary**: payloads are built from localization keys and Live Activity phase names only; the relay
  can't be used to send arbitrary text.
- **Limits**: 40 requests/min per device token, 300/min per IP (best effort, per isolate), 4 KB bodies.

API: see "Push relay" in [`docs/API.md`](../docs/API.md).

## Deploy on Cloudflare Workers (free plan)

The relay runs as the `kumanda-push` Worker (`relay/worker.ts`, config in `relay/wrangler.toml`), served at
`push.leagueremote.com` as a Worker custom domain (Cloudflare creates the DNS record).

1. Create an APNs key: Apple Developer → Certificates, IDs & Profiles → Keys → **+**, enable
   *Apple Push Notifications service (APNs)* for Sandbox & Production, download `AuthKey_<KEYID>.p8`
   (only downloadable once). Put the Key ID in `wrangler.toml` (`APNS_KEY_ID`).
2. From `relay/`:
   ```bash
   npx wrangler login
   npx wrangler deploy
   npx wrangler secret put APNS_KEY_P8 < AuthKey_<KEYID>.p8
   ```
3. Check: `curl https://push.leagueremote.com/` → `kumanda push relay`. A POST with a fake token should come back
   with `{"status":400,"reason":"BadDeviceToken"}`, which proves the APNs key is accepted.

The desktop app uses `https://push.leagueremote.com` by default; set `KUMANDA_PUSH_RELAY` to point elsewhere or
`off` to disable it.

## Run locally

```bash
deno test --allow-env relay/
APNS_KEY_P8="$(cat AuthKey_XXXX.p8)" APNS_KEY_ID=XXXX APNS_TEAM_ID=Q6W9UH774Z deno run --allow-net --allow-env relay/main.ts
KUMANDA_PUSH_RELAY=http://localhost:8000 python3 server.py
```
