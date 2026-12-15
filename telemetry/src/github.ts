// Optional: open one GitHub issue per error group, from the Worker, so users need no GitHub account.
// Off unless GITHUB_ISSUES = "on" and a GITHUB_TOKEN secret (fine-grained, Issues: write on GITHUB_REPO only) exist.
// An issue is opened once per group, when its total reaches GITHUB_MIN_COUNT (default 3: one-off noise stays out).
// The issue carries only the group summary (type, normalized title, top frames, versions, counts); no log lines,
// no context, no device ids, because the repo may be public.

import type { NewGroup } from "./store.ts";

export interface GithubEnv {
  GITHUB_ISSUES?: string;
  GITHUB_REPO?: string; // owner/name
  GITHUB_TOKEN?: string;
  GITHUB_MIN_COUNT?: string;
  GITHUB_LABEL?: string;
}

export function githubEnabled(env: GithubEnv) {
  return env.GITHUB_ISSUES === "on" && !!env.GITHUB_TOKEN && /^[\w.-]+\/[\w.-]+$/.test(env.GITHUB_REPO ?? "");
}

export function needsIssue(g: NewGroup, env: GithubEnv) {
  const min = Math.max(parseInt(env.GITHUB_MIN_COUNT ?? "3", 10) || 3, 1);
  return !g.issueUrl && g.total >= min;
}

export function issueBody(g: NewGroup, dashboard: string) {
  const title = `[${g.app}] ${g.kind}: ${g.type}: ${g.title}`.slice(0, 200);
  const body = [
    `Automatic report from League Remote telemetry.`,
    ``,
    `| | |`,
    `|---|---|`,
    `| App | ${g.app} ${g.version} (${g.platform}) |`,
    `| Kind | ${g.kind} |`,
    `| Type | \`${g.type.replace(/`/g, "'")}\` |`,
    `| Occurrences so far | ${g.total} |`,
    `| Fingerprint | \`${g.fp}\` |`,
    ``,
    g.frames.length ? "Top frames:\n```\n" + g.frames.join("\n") + "\n```" : "_No stack._",
    ``,
    `Details (owner only): ${dashboard}#error=${g.fp}`,
  ].join("\n");
  return { title, body };
}

export async function openIssue(g: NewGroup, env: GithubEnv, dashboard: string, fetcher: typeof fetch = fetch) {
  const { title, body } = issueBody(g, dashboard);
  const r = await fetcher(`https://api.github.com/repos/${env.GITHUB_REPO}/issues`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`,
      accept: "application/vnd.github+json",
      "user-agent": "league-remote-telemetry",
      "x-github-api-version": "2022-11-28",
      "content-type": "application/json",
    },
    body: JSON.stringify({ title, body, labels: [env.GITHUB_LABEL || "telemetry"] }),
  });
  if (!r.ok) return null;
  const j = (await r.json()) as { html_url?: string };
  return j.html_url ?? null;
}
