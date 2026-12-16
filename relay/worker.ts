// Cloudflare Workers entry point for the push relay (see relay/README.md). Secrets are Worker bindings:
// APNS_KEY_P8, APNS_KEY_ID, APNS_TEAM_ID (and optionally APNS_BUNDLE_ID); FCM_SERVICE_ACCOUNT for Android (relay/fcm.ts).
import { configure, handle } from "./main.ts";

export default {
  fetch(request: Request, env: Record<string, unknown>): Promise<Response> {
    configure(env);
    return handle(request, request.headers.get("CF-Connecting-IP") ?? "?");
  },
};
