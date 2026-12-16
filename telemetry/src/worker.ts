// Cloudflare Workers entry point (see ../README.md). Bindings: DB (D1), RL_IP (rate limit), vars and secrets.
import { type Ctx, type Env, handle, scheduled } from "./main.ts";

export default {
  fetch(request: Request, env: Env, ctx: Ctx): Promise<Response> {
    // The address is used only for the rate limit (hashed) and never stored.
    return handle(request, env, ctx, request.headers.get("CF-Connecting-IP") ?? "?");
  },
  scheduled(_event: unknown, env: Env, ctx: Ctx): void {
    ctx.waitUntil(scheduled(env));
  },
};
