// D1 on top of node:sqlite (Deno), enough for unit tests: prepare/bind/first/all/run and batch (one transaction).
import { DatabaseSync } from "node:sqlite";
import type { D1Database, D1PreparedStatement } from "../src/store.ts";

export function memoryD1(): D1Database & { raw: DatabaseSync } {
  const raw = new DatabaseSync(":memory:");
  for (const m of ["0001_init.sql", "0002_system_counters.sql"]) {
    raw.exec(Deno.readTextFileSync(new URL(`../migrations/${m}`, import.meta.url)));
  }
  const stmt = (sql: string, args: unknown[] = []): D1PreparedStatement & { exec(): Record<string, unknown>[] } => {
    const exec = () => raw.prepare(sql).all(...(args as never[])) as Record<string, unknown>[];
    return {
      bind: (...a: unknown[]) => stmt(sql, a),
      exec,
      first: <T>() => Promise.resolve((exec()[0] ?? null) as T | null),
      all: <T>() => Promise.resolve({ results: exec() as T[] }),
      run: () => Promise.resolve(exec()),
    };
  };
  return {
    raw,
    prepare: (sql) => stmt(sql),
    batch: (list) => {
      raw.exec("BEGIN");
      try {
        const out = list.map((s) => ({ results: (s as ReturnType<typeof stmt>).exec() }));
        raw.exec("COMMIT");
        return Promise.resolve(out);
      } catch (e) {
        raw.exec("ROLLBACK");
        return Promise.reject(e);
      }
    },
  };
}
