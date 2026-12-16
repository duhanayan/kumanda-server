// Second line of defence: clients scrub before sending (kumanda_telemetry.py, lib/core/telemetry), the Worker
// scrubs again before anything is stored or forwarded. Same rules on all three sides; keep them in sync.

const RULES: [RegExp, string][] = [
  // Access key in URLs / headers, LCU basic auth, passwords, bearer tokens.
  [/([?&#](?:k|key|token|password|pw)=)[^&\s"']+/gi, "$1***"],
  [/\b(x-key|authorization|cookie|set-cookie)(["']?\s*[:=]\s*["']?)(basic |bearer )?[^\s"',;]+/gi, "$1$2$3***"],
  [
    /\b(password|passwd|remoting-auth-token|riotclient-auth-token|access[_-]?key)(["']?\s*[:=]\s*["']?)[^\s"',;]+/gi,
    "$1$2***",
  ],
  [/riot:[A-Za-z0-9_\-]{8,}/g, "riot:***"],
  // OS user names inside paths.
  [/([A-Za-z]:\\+(?:Users|Documents and Settings)\\+)[^\\/\s"']+/gi, "$1~"],
  [/(\/(?:Users|home)\/)[^/\s"']+/g, "$1~"],
  [/(\/var\/mobile\/Containers\/Data\/Application\/)[0-9A-F-]{36}/gi, "$1~"],
  // E-mail addresses, Riot IDs (name#tag), PUUIDs, IPs.
  [/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "<email>"],
  [/[^\s#@"'(){}\[\],:;/\\]{2,16}#[A-Za-z0-9]{2,5}\b/gu, "<riot-id>"],
  [/\b[A-Za-z0-9_-]{78}\b/g, "<puuid>"],
  [/\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b/g, "<ip>"],
  [/\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b/gi, "<ip>"],
  // Long opaque tokens (APNs device tokens, keys, JWTs).
  [/\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g, "<jwt>"],
  [/\b[0-9a-f]{40,}\b/gi, "<hex>"],
];

export function scrub(text: string): string {
  let out = text;
  for (const [re, to] of RULES) out = out.replace(re, to);
  return out;
}

export function scrubContext(
  ctx: Record<string, string | number | boolean>,
): Record<string, string | number | boolean> {
  const out: Record<string, string | number | boolean> = {};
  for (const [k, v] of Object.entries(ctx)) out[k] = typeof v === "string" ? scrub(v) : v;
  return out;
}
