import { beforeEach, describe, expect, it, vi } from "vitest";

const dbMock = vi.hoisted(() => ({
  query: vi.fn(async (_sql: string, _values: unknown[] = []) => ({ rows: [] as unknown[], rowCount: 0 })),
}));
vi.mock("../lib/db", () => ({ query: dbMock.query }));

const {
  acquireDistributedQuota,
  acquireProviderToken,
  acquireProviderTokenWithRetryAfter,
} = await import("../lib/provider-quota");

beforeEach(() => {
  dbMock.query.mockReset();
});

describe("provider token acquisition", () => {
  it("returns false at the deadline instead of proceeding after 120 attempts", async () => {
    dbMock.query.mockResolvedValue({ rows: [{ wait_seconds: 1 }], rowCount: 1 });
    const started = Date.now();
    const result = await acquireProviderTokenWithRetryAfter("tmdb", 15, 15, { timeoutMs: 30 });
    expect(result.acquired).toBe(false);
    expect(result.retryAfterSec).toBeGreaterThanOrEqual(1);
    expect(Date.now() - started).toBeLessThan(500);
    expect(dbMock.query).toHaveBeenCalledTimes(1);
  });

  it("waits for a refill and reports success", async () => {
    dbMock.query
      .mockResolvedValueOnce({ rows: [{ wait_seconds: 0.01 }], rowCount: 1 })
      .mockResolvedValueOnce({ rows: [{ wait_seconds: 0 }], rowCount: 1 });
    const gained = await acquireProviderToken("tmdb", 15, 15, { timeoutMs: 500 });
    expect(gained).toBe(true);
    expect(dbMock.query).toHaveBeenCalledTimes(2);
  });

  it("stops immediately for an aborted signal", async () => {
    const controller = new AbortController();
    controller.abort();
    const gained = await acquireProviderToken("tmdb", 15, 15, { timeoutMs: 5_000, signal: controller.signal });
    expect(gained).toBe(false);
    expect(dbMock.query).not.toHaveBeenCalled();
  });

  it("does not wait for a refill that would exceed the deadline", async () => {
    dbMock.query.mockResolvedValue({ rows: [{ wait_seconds: 5 }], rowCount: 1 });
    const result = await acquireProviderTokenWithRetryAfter("skipdb_api", 2, 2, { timeoutMs: 50 });
    expect(result).toEqual({ acquired: false, retryAfterSec: 5 });
  });
});

describe("distributed quota", () => {
  it("grants a slot within the limit", async () => {
    dbMock.query.mockResolvedValue({
      rows: [{ requests: 3, window_started_at: new Date().toISOString() }],
      rowCount: 1,
    });
    await expect(acquireDistributedQuota("kinopoisk", 15, { timeoutMs: 100 })).resolves.toBe(true);
  });

  it("gives up at the deadline instead of looping forever", async () => {
    dbMock.query.mockResolvedValue({
      rows: [{ requests: 16, window_started_at: new Date().toISOString() }],
      rowCount: 1,
    });
    const started = Date.now();
    await expect(acquireDistributedQuota("kinopoisk", 15, { timeoutMs: 30 })).resolves.toBe(false);
    expect(Date.now() - started).toBeLessThan(500);
    expect(dbMock.query.mock.calls.length).toBeLessThan(5);
  });

  it("honours an aborted signal before querying", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(acquireDistributedQuota("kinopoisk", 15, { signal: controller.signal })).resolves.toBe(false);
    expect(dbMock.query).not.toHaveBeenCalled();
  });
});
