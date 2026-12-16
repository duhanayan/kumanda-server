// Error grouping. Same bug on another device, another version or with another number in the message must land
// in the same group, so the fingerprint uses only stable parts: app, kind, exception type and the top frames of
// our own code with line numbers, addresses and ids stripped (or the normalized message when there is no stack).
// Versions are counted per group (error_daily), so "new in 1.7.0" and "fixed in 1.7.1" stay visible.

import type { ErrorReport } from "./schema.ts";

const MAX_FRAMES = 5;

/** Dart `#3  Foo.bar (package:kumanda/x.dart:12:7)`, Python `File ".../server.py", line 9, in do_action`,
 * MetricKit/native `Runner 0x1a2b + 1234` / `binary+offset`. Returns normalized frames, own code first. */
export function frames(stack: string): string[] {
  const out: string[] = [];
  const own: string[] = [];
  const lines = stack.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    let m = line.match(/^#\d+\s+(.+?)\s+\((?:package:|dart:)?([^():]+?)(?::\d+)*\)$/);
    if (m) {
      const f = `${m[1].replace(/<anonymous closure>/g, "<fn>")} (${m[2].split("/").pop()})`;
      out.push(f);
      if (line.includes("package:kumanda/")) own.push(f);
      continue;
    }
    m = line.match(/^File "([^"]+)", line \d+, in (.+)$/);
    if (m) {
      const file = m[1].split(/[\\/]/).pop()!;
      const f = `${m[2]} (${file})`;
      out.push(f);
      if (/^kumanda|^server\.py$/.test(file)) own.push(f);
      continue;
    }
    m = line.match(/^(\S+)\s+(?:0x[0-9a-f]+\s+)?\+\s*(\d+)$/i) ?? line.match(/^(\S+)\+(\d+)$/);
    if (m) {
      const f = `${m[1]}+${m[2]}`;
      out.push(f);
      if (/^(Runner|App|League_Remote|Kumanda)$/.test(m[1])) own.push(f);
    }
  }
  // Python prints the innermost frame last; Dart and native print it first.
  const pythonic = /^Traceback|File "/m.test(stack);
  const pick = (a: string[]) => (pythonic ? [...a].reverse() : a).slice(0, MAX_FRAMES);
  return own.length ? pick(own) : pick(out);
}

/** Message with volatile parts replaced: numbers, hex, quoted strings, ids, URLs. */
export function normalizeMessage(message: string): string {
  return message
    .split("\n")[0]
    .replace(/https?:\/\/\S+/g, "<url>")
    .replace(/(['"]).*?\1/g, "<s>")
    .replace(/0x[0-9a-f]+/gi, "<hex>")
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "<uuid>")
    .replace(/\d+(\.\d+)?/g, "<n>")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 160);
}

export async function fingerprint(app: string, r: Pick<ErrorReport, "kind" | "type" | "message" | "stack">) {
  const fr = frames(r.stack);
  const basis = [app, r.kind, r.type, ...(fr.length ? fr : [normalizeMessage(r.message)])].join("\n");
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(basis));
  const fp = [...new Uint8Array(digest)].slice(0, 10).map((b) => b.toString(16).padStart(2, "0")).join("");
  return { fp, frames: fr, title: normalizeMessage(r.message) || r.type };
}
