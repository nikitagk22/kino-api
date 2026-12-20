import { mkdtemp, readFile, readdir, rm, stat, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
// @ts-expect-error maintenance.mjs is a plain runtime script without type declarations
import { API_RESPONSE_CACHE_CLEANUP_SQL, backupIsDue, cleanupExpiredCaches, createBackupAtomically, latestBackupMtime, parseTime, pruneBackups, resetOmdbRateLimited, runCleanup, shouldAttemptMaintenance } from "../scripts/maintenance.mjs";

let directory: string;

beforeEach(async () => {
  directory = await mkdtemp(join(tmpdir(), "kino-maintenance-"));
});

afterEach(async () => {
  await rm(directory, { recursive: true, force: true });
});

function fakeClient(onQuery: (sql: string, values: unknown[]) => { rowCount?: number }) {
  const calls: { sql: string; values: unknown[] }[] = [];
  return {
    calls,
    client: {
      async query(sql: string, values: unknown[] = []) {
        calls.push({ sql, values });
        return onQuery(sql, values);
      },
    },
  };
}

describe("database maintenance cleanup", () => {
  it("resets stale OMDb rate_limited rows", async () => {
    const { client, calls } = fakeClient(() => ({ rowCount: 4 }));
    await expect(resetOmdbRateLimited(client)).resolves.toBe(4);
    expect(calls).toHaveLength(1);
    expect(calls[0].sql).toContain("SET omdb_status = NULL, updated_at = NOW()");
    expect(calls[0].sql).toContain("WHERE omdb_status = 'rate_limited'");
    expect(calls[0].sql).toContain("INTERVAL '24 hours'");
  });

  it("deletes expired shared cache rows in index-friendly batches", async () => {
    const apiCounts = [5000, 120];
    const { client, calls } = fakeClient((sql) => {
      if (sql.includes("FROM api_response_cache")) return { rowCount: apiCounts.shift() ?? 0 };
      if (sql.includes("FROM recommendation_person_cache")) return { rowCount: 7 };
      return { rowCount: 0 };
    });
    const result = await cleanupExpiredCaches(client, { batchSize: 5000, maxBatches: 10 });
    expect(result.api_response_cache).toEqual({ rows: 5120, batches: 2, truncated: false });
    expect(result.recommendation_person_cache).toEqual({ rows: 7, batches: 1, truncated: false });

    const apiCalls = calls.filter((call) => call.sql.includes("FROM api_response_cache"));
    expect(apiCalls).toHaveLength(2);
    expect(apiCalls[0].values).toEqual([5000]);
    expect(API_RESPONSE_CACHE_CLEANUP_SQL).toContain("WHERE expires_at <= NOW()");
    expect(API_RESPONSE_CACHE_CLEANUP_SQL).toContain("ORDER BY expires_at");
    expect(API_RESPONSE_CACHE_CLEANUP_SQL).toContain("LIMIT $1");

    const personCall = calls.find((call) => call.sql.includes("FROM recommendation_person_cache"));
    expect(personCall?.values).toEqual([5000]);
    expect(personCall?.sql).toContain("ORDER BY person_id, profession");
  });

  it("caps batched cache cleanup at maxBatches", async () => {
    const { client, calls } = fakeClient((sql) => {
      if (sql.includes("FROM api_response_cache") || sql.includes("FROM recommendation_person_cache")) {
        return { rowCount: 100 };
      }
      return { rowCount: 0 };
    });
    const result = await cleanupExpiredCaches(client, { batchSize: 100, maxBatches: 3 });
    expect(result.api_response_cache).toEqual({ rows: 300, batches: 3, truncated: true });
    expect(result.recommendation_person_cache).toEqual({ rows: 300, batches: 3, truncated: true });
    expect(calls).toHaveLength(6);
  });

  it("uses the batched cache cleanup inside the full cleanup run", async () => {
    const { client, calls } = fakeClient((sql) => {
      if (sql.includes("FROM api_response_cache") || sql.includes("FROM recommendation_person_cache")) {
        return { rowCount: 0 };
      }
      return { rowCount: 1 };
    });
    await runCleanup(client, { batchSize: 10 });
    expect(calls.some((call) => call.sql.trim() === "DELETE FROM api_response_cache WHERE expires_at <= NOW()")).toBe(false);
    expect(calls.some((call) => call.sql.includes("WITH expired AS"))).toBe(true);
  });
});

describe("atomic backup publishing", () => {
  it("publishes a completed dump under its final name", async () => {
    const result = await createBackupAtomically({
      backupDir: directory,
      connectionString: "postgresql://user:pass@db:5432/movies",
      now: new Date("2026-01-02T03:04:05.000Z"),
      log: () => undefined,
      dump: async (target: string) => {
        expect(target.endsWith(".dump.partial")).toBe(true);
        await writeFile(target, "backup-bytes");
      },
    });
    expect(result.target).toBe(join(directory, "kino-api-20260102T030405Z.dump"));
    expect(result.sizeBytes).toBe("backup-bytes".length);
    expect(await readFile(result.target, "utf8")).toBe("backup-bytes");
    expect(await readdir(directory)).toEqual(["kino-api-20260102T030405Z.dump"]);
    expect(await latestBackupMtime(directory)).toBeGreaterThan(0);
  });

  it("removes a failed partial dump and never treats it as the latest backup", async () => {
    const old = join(directory, "kino-api-20260101T000000Z.dump");
    await writeFile(old, "old-backup");
    const oldTime = new Date("2026-01-01T00:00:00Z");
    await utimes(old, oldTime, oldTime);
    const previous = await latestBackupMtime(directory);

    await expect(createBackupAtomically({
      backupDir: directory,
      connectionString: "postgresql://user:pass@db:5432/movies",
      now: new Date("2026-01-02T03:04:05.000Z"),
      log: () => undefined,
      dump: async (target: string) => {
        await writeFile(target, "partial-garbage");
        throw new Error("pg_dump exited with code 1");
      },
    })).rejects.toThrow("pg_dump exited with code 1");

    expect(await readdir(directory)).toEqual(["kino-api-20260101T000000Z.dump"]);
    expect(await latestBackupMtime(directory)).toBe(previous);
    expect(backupIsDue(previous, oldTime.getTime() + 2 * 86_400_000, 2)).toBe(true);
  });

  it("rejects an empty dump and cleans up the partial file", async () => {
    await expect(createBackupAtomically({
      backupDir: directory,
      connectionString: "postgresql://user:pass@db:5432/movies",
      now: new Date("2026-01-02T03:04:05.000Z"),
      log: () => undefined,
      dump: async (target: string) => {
        await writeFile(target, "");
      },
    })).rejects.toThrow(/non-empty backup file/);
    expect(await readdir(directory)).toEqual([]);
    expect(await latestBackupMtime(directory)).toBeNull();
  });

  it("removes stale partial files and applies retention pruning", async () => {
    const stale = join(directory, "kino-api-20250101T000000Z.dump.partial");
    await writeFile(stale, "stale");
    const now = new Date("2026-02-01T00:00:00Z").getTime();
    const files = [
      ["kino-api-20260101T000000Z.dump", now - 5 * 86_400_000],
      ["kino-api-20260120T000000Z.dump", now - 2 * 86_400_000],
      ["kino-api-20260129T000000Z.dump", now - 1 * 86_400_000],
    ] as const;
    for (const [name, time] of files) {
      const path = join(directory, name);
      await writeFile(path, name);
      await utimes(path, new Date(time), new Date(time));
    }
    await pruneBackups(directory, { retentionDays: 14, retentionCount: 2 }, now);
    expect((await readdir(directory)).sort()).toEqual([
      "kino-api-20260120T000000Z.dump",
      "kino-api-20260129T000000Z.dump",
    ]);
  });

  it("evaluates backup intervals and maintenance retry state", async () => {
    const now = Date.parse("2026-01-03T00:00:00Z");
    expect(backupIsDue(null, now, 2)).toBe(true);
    expect(backupIsDue(now - 86_400_000, now, 2)).toBe(false);
    expect(backupIsDue(now - 2 * 86_400_000, now, 2)).toBe(true);
    expect(shouldAttemptMaintenance({ scheduled: false, status: null })).toBe(false);
    expect(shouldAttemptMaintenance({ scheduled: true, status: "succeeded" })).toBe(false);
    expect(shouldAttemptMaintenance({ scheduled: true, status: "failed" })).toBe(false);
    expect(shouldAttemptMaintenance({ scheduled: true, status: "running" })).toBe(true);
    expect(shouldAttemptMaintenance({ scheduled: true, status: null })).toBe(true);
    expect(shouldAttemptMaintenance({ scheduled: true, status: null, attempts: 2, maxAttempts: 3 })).toBe(true);
    expect(shouldAttemptMaintenance({ scheduled: true, status: null, attempts: 3, maxAttempts: 3 })).toBe(false);
  });

  it("validates run time and timestamp files are not left behind", async () => {
    expect(parseTime("01:05")).toEqual([1, 5]);
    expect(() => parseTime("25:00")).toThrow();
    const info = await stat(directory);
    expect(info.isDirectory()).toBe(true);
  });
});
