import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const dbMock = vi.hoisted(() => ({
  query: vi.fn(),
}));

vi.mock("../lib/db", () => ({
  query: dbMock.query,
  withClient: vi.fn(),
  queryPrepared: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));

import { GET } from "../app/health/route";

beforeEach(() => {
  dbMock.query.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("health endpoint", () => {
  it("returns 200 when the database is reachable", async () => {
    dbMock.query.mockResolvedValue({ rows: [{ "?column?": 1 }], rowCount: 1 });
    const response = await GET();
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("no-store");
    await expect(response.json()).resolves.toMatchObject({ status: "ok", database: "ok" });
    expect(dbMock.query).toHaveBeenCalledWith("SELECT 1");
  });

  it("returns 503 when the database query fails", async () => {
    dbMock.query.mockRejectedValue(new Error("connection refused"));
    const response = await GET();
    expect(response.status).toBe(503);
    expect(response.headers.get("cache-control")).toBe("no-store");
    await expect(response.json()).resolves.toMatchObject({ status: "unavailable", database: "error" });
  });

  it("returns 503 when the database check hangs", async () => {
    vi.useFakeTimers();
    dbMock.query.mockReturnValue(new Promise(() => undefined));
    const pending = GET();
    await vi.advanceTimersByTimeAsync(3000);
    const response = await pending;
    expect(response.status).toBe(503);
  });
});
