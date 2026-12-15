// Owner-only access to /admin. Two ways, either is enough; with neither configured /admin answers 404.
// 1. Cloudflare Access (recommended): an Access application on reports.leagueremote.com/admin* with the owner's
//    e-mail as the only allowed identity. Access puts a signed JWT in `Cf-Access-Jwt-Assertion`; we verify it
//    (RS256, keys from https://<team>.cloudflareaccess.com/cdn-cgi/access/certs, aud = the application's AUD tag).
// 2. A bearer token set with `npx wrangler secret put ADMIN_TOKEN` (never in the repo), for scripts / curl.

export interface AuthEnv {
  ADMIN_TOKEN?: string;
  ACCESS_TEAM_DOMAIN?: string; // e.g. leagueremote.cloudflareaccess.com
  ACCESS_AUD?: string;
}

export function adminConfigured(env: AuthEnv) {
  return Boolean((env.ADMIN_TOKEN && env.ADMIN_TOKEN.length >= 24) || (env.ACCESS_TEAM_DOMAIN && env.ACCESS_AUD));
}

function sameBytes(a: string, b: string) {
  const x = new TextEncoder().encode(a), y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

const b64url = (s: string) =>
  Uint8Array.from(
    atob(s.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(s.length / 4) * 4, "=")),
    (c) => c.charCodeAt(0),
  );

type Jwk = JsonWebKey & { kid?: string };
let jwksCache: { at: number; team: string; keys: Jwk[] } | null = null;

async function accessKeys(team: string, fetcher: typeof fetch): Promise<Jwk[]> {
  if (jwksCache && jwksCache.team === team && Date.now() - jwksCache.at < 3600_000) return jwksCache.keys;
  const r = await fetcher(`https://${team}/cdn-cgi/access/certs`);
  const body = (await r.json()) as { keys?: Jwk[] };
  jwksCache = { at: Date.now(), team, keys: body.keys ?? [] };
  return jwksCache.keys;
}

export async function verifyAccessJwt(
  token: string,
  env: AuthEnv,
  fetcher: typeof fetch = fetch,
  nowS = Date.now() / 1000,
) {
  const parts = token.split(".");
  if (parts.length !== 3 || !env.ACCESS_TEAM_DOMAIN || !env.ACCESS_AUD) return false;
  try {
    const header = JSON.parse(new TextDecoder().decode(b64url(parts[0])));
    const claims = JSON.parse(new TextDecoder().decode(b64url(parts[1])));
    if (header.alg !== "RS256") return false;
    const jwk = (await accessKeys(env.ACCESS_TEAM_DOMAIN, fetcher)).find((k) => k.kid === header.kid);
    if (!jwk) return false;
    const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, [
      "verify",
    ]);
    const ok = await crypto.subtle.verify(
      "RSASSA-PKCS1-v1_5",
      key,
      b64url(parts[2]),
      new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
    );
    const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
    return ok && aud.includes(env.ACCESS_AUD) && claims.iss === `https://${env.ACCESS_TEAM_DOMAIN}` &&
      typeof claims.exp === "number" && claims.exp > nowS && (claims.nbf === undefined || claims.nbf <= nowS + 60);
  } catch {
    return false;
  }
}

export async function isOwner(req: Request, env: AuthEnv, fetcher: typeof fetch = fetch) {
  const auth = req.headers.get("authorization") ?? "";
  if (
    env.ADMIN_TOKEN && env.ADMIN_TOKEN.length >= 24 && auth.startsWith("Bearer ") &&
    sameBytes(auth.slice(7), env.ADMIN_TOKEN)
  ) {
    return true;
  }
  const jwt = req.headers.get("cf-access-jwt-assertion");
  return jwt ? await verifyAccessJwt(jwt, env, fetcher) : false;
}

export function resetJwksCacheForTest() {
  jwksCache = null;
}
