import { beforeEach, describe, expect, it, vi } from "vitest";

const dbMock = vi.hoisted(() => ({
  query: vi.fn(async (..._args: unknown[]) => ({ rows: [], rowCount: 0 })),
}));
vi.mock("../lib/db", () => ({ query: dbMock.query }));

const onceSpy = vi.spyOn(process, "once");
const metrics = await import("../lib/metrics");
const { flushMetrics, recordApiMetric } = metrics;

beforeEach(async () => {
  dbMock.query.mockReset();
  dbMock.query.mockResolvedValue({ rows: [], rowCount: 0 });
  // Drain anything left by previous cases.
  await flushMetrics();
  dbMock.query.mockReset();
  dbMock.query.mockResolvedValue({ rows: [], rowCount: 0 });
});

describe("metrics flush resilience", () => {
  it("registers a SIGTERM flush hook", () => {
    expect(onceSpy.mock.calls.some(([event]) => event === "SIGTERM")).toBe(true);
  });

  it("buckets metrics by the request timestamp instead of flush time", async () => {
    const timestamp = Date.UTC(2025, 0, 2, 3, 45, 12);
    recordApiMetric({ keyPrefix: "test", endpoint: "/api/v1/titles", status: 200, durationMs: 12, timestamp });
    await flushMetrics();
    expect(dbMock.query).toHaveBeenCalledTimes(1);
    const callValues = dbMock.query.mock.calls[0][1] as unknown[][];
    const bucketHours = callValues[0] as string[];
    const expected = new Date(timestamp);
    expected.setMinutes(0, 0, 0);
    expect(bucketHours).toEqual([expected.toISOString()]);
    expect(bucketHours[0]).not.toBe(new Date(new Date().setMinutes(0, 0, 0)).toISOString());
  });

  it("re-queues a failed batch and retries it on the next flush", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    dbMock.query.mockRejectedValueOnce(new Error("db down"));
    recordApiMetric({ keyPrefix: "retry", endpoint: "/api/v1/stats", status: 503, durationMs: 5, timestamp: Date.UTC(2025, 0, 1, 1) });
    await flushMetrics();
    expect(dbMock.query).toHaveBeenCalledTimes(1);
    expect(warn).toHaveBeenCalled();

    dbMock.query.mockResolvedValueOnce({ rows: [], rowCount: 0 });
    await flushMetrics();
    expect(dbMock.query).toHaveBeenCalledTimes(2);
    expect(dbMock.query.mock.calls[1][1]).toEqual(dbMock.query.mock.calls[0][1]);
    warn.mockRestore();
  });

  it("aggregates multiple items in one batch with max duration", async () => {
    const timestamp = Date.UTC(2025, 0, 3, 4, 10);
    recordApiMetric({ keyPrefix: "agg", endpoint: "/api/v1/titles", status: 200, durationMs: 10, timestamp });
    recordApiMetric({ keyPrefix: "agg", endpoint: "/api/v1/titles", status: 200, durationMs: 30, timestamp });
    await flushMetrics();
    const values = dbMock.query.mock.calls[0][1] as unknown[][];
    expect(values[4]).toEqual([2]);
    expect(values[5]).toEqual([40]);
    expect(values[6]).toEqual([30]);
  });
});
