import { beforeEach, describe, expect, it, vi } from "vitest";

const pgState = vi.hoisted(() => ({
  connectFails: false,
  lockResults: [] as boolean[],
  defaultLock: true,
  lockCalls: 0,
  unlockCalls: 0,
  connectCalls: 0,
  endCalls: 0,
  events: [] as string[],
}));

vi.mock("pg", () => {
  class FakeClient {
    on() { return this; }
    async connect() {
      pgState.connectCalls += 1;
      if (pgState.connectFails) throw new Error("connect failed");
    }
    async query(sql: string) {
      if (sql.includes("pg_try_advisory_lock")) {
        pgState.lockCalls += 1;
        const locked = pgState.lockResults.length > 0 ? pgState.lockResults.shift()! : pgState.defaultLock;
        pgState.events.push(`try:${locked}`);
        return { rows: [{ locked }] };
      }
      if (sql.includes("pg_advisory_unlock")) {
        pgState.unlockCalls += 1;
        pgState.events.push("unlock");
        return { rows: [{}] };
      }
      return { rows: [] };
    }
    async end() {
      pgState.endCalls += 1;
      pgState.events.push("end");
    }
  }
  return { Client: FakeClient };
});

const dbMock = vi.hoisted(() => ({
  query: vi.fn(async (..._args: unknown[]) => ({ rows: [], rowCount: 0 })),
  withClient: vi.fn(async () => { throw new Error("main pool must not be used for the lock"); }),
}));
vi.mock("../lib/db", () => dbMock);
vi.mock("../lib/cache-metrics", () => ({ recordCacheMetric: vi.fn() }));

const { withSharedSingleflight } = await import("../lib/shared-cache");

beforeEach(() => {
  pgState.connectFails = false;
  pgState.lockResults = [];
  pgState.defaultLock = true;
  pgState.lockCalls = 0;
  pgState.unlockCalls = 0;
  pgState.connectCalls = 0;
  pgState.endCalls = 0;
  pgState.events = [];
  dbMock.query.mockClear();
  dbMock.withClient.mockClear();
  process.env.DATABASE_URL = "postgresql://user:pass@localhost:5432/test";
});

describe("withSharedSingleflight", () => {
  it("uses a dedicated lock connection without holding a raw pool client", async () => {
    const loader = vi.fn(async () => {
      pgState.events.push("loader");
      await dbMock.query("SELECT 1");
      return { value: 42 };
    });
    const result = await withSharedSingleflight("title:movie:550", loader);
    expect(result).toEqual({ value: 42 });
    expect(loader).toHaveBeenCalledTimes(1);
    expect(dbMock.withClient).not.toHaveBeenCalled();
    expect(pgState.connectCalls).toBe(1);
    expect(pgState.lockCalls).toBe(1);
    expect(pgState.unlockCalls).toBe(1);
    expect(pgState.endCalls).toBe(1);
    expect(pgState.events).toEqual(["try:true", "loader", "unlock", "end"]);
  });

  it("shares one in-process load between concurrent callers for the same key", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const loader = vi.fn(async () => {
      await gate;
      return "loaded";
    });
    const first = withSharedSingleflight("same-key", loader);
    const second = withSharedSingleflight("same-key", loader);
    release();
    expect(await Promise.all([first, second])).toEqual(["loaded", "loaded"]);
    expect(loader).toHaveBeenCalledTimes(1);
    expect(pgState.lockCalls).toBe(1);
    expect(pgState.unlockCalls).toBe(1);
  });

  it("retries a busy advisory lock before running the loader", async () => {
    pgState.lockResults = [false, false, true];
    const loader = vi.fn(async () => "ok");
    const result = await withSharedSingleflight("busy-key", loader, { retryDelayMs: 5, waitTimeoutMs: 500 });
    expect(result).toBe("ok");
    expect(pgState.lockCalls).toBe(3);
    expect(pgState.unlockCalls).toBe(1);
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it("falls back to local singleflight when the lock connection is unavailable", async () => {
    pgState.connectFails = true;
    const loader = vi.fn(async () => "fallback");
    const first = withSharedSingleflight("offline-key", loader);
    const second = withSharedSingleflight("offline-key", loader);
    expect(await Promise.all([first, second])).toEqual(["fallback", "fallback"]);
    expect(loader).toHaveBeenCalledTimes(1);
    expect(pgState.lockCalls).toBe(0);
    expect(pgState.unlockCalls).toBe(0);
  });

  it("does not block forever when the lock stays busy", async () => {
    pgState.defaultLock = false;
    const loader = vi.fn(async () => "unlocked");
    const started = Date.now();
    const result = await withSharedSingleflight("always-busy", loader, { retryDelayMs: 5, waitTimeoutMs: 30 });
    expect(result).toBe("unlocked");
    expect(Date.now() - started).toBeLessThan(500);
    expect(pgState.unlockCalls).toBe(0);
    expect(pgState.endCalls).toBe(1);
  });
});
