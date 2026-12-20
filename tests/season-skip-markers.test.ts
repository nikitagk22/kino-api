import { beforeEach, describe, expect, it, vi } from "vitest";

const dbMock = vi.hoisted(() => ({
  calls: [] as Array<{ sql: string; values: unknown[] }>,
  query: vi.fn(async (sql: string, values: unknown[] = []) => {
    const text = String(sql).replace(/\s+/g, " ").trim();
    dbMock.calls.push({ sql: text, values });
    if (text.includes("FROM episodes e JOIN seasons s") && text.includes("ORDER BY e.episode_number")) {
      const count = Number(values[1]) === 2 ? 150 : 50;
      return {
        rows: Array.from({ length: count }, (_, index) => ({ episode_number: index + 1 })),
        rowCount: count,
      };
    }
    if (text.startsWith("SELECT imdb_id FROM titles")) {
      return { rows: [{ imdb_id: null }], rowCount: 1 };
    }
    if (text.includes("FROM skip_timestamps st")) {
      if (values[0] === 1003) {
        return {
          rows: [{
            season_number: 1, episode_number: 2,
            introStart: 80, introEnd: 170,
            recapStart: null, recapEnd: null, creditsStart: null, creditsEnd: null,
            previewStart: null, previewEnd: null,
            source: "theintrodb", updatedAt: new Date(), durationMs: null, runtime: null,
            variants: [], noIntro: null, noRecap: null, noCredits: null, noPreview: null,
          }],
          rowCount: 1,
        };
      }
      return { rows: [], rowCount: 0 };
    }
    if (text.includes("FROM skip_timestamp_providers p")) return { rows: [], rowCount: 0 };
    if (text.includes("FROM skip_timestamp_cuts c")) return { rows: [], rowCount: 0 };
    if (text.includes("JOIN titles im ON im.id=s.tmdb_id")) return { rows: [], rowCount: 0 };
    if (text.includes("FROM skipdb_sync_state")) return { rows: [], rowCount: 0 };
    return { rows: [], rowCount: 0 };
  }),
}));
vi.mock("../lib/db", () => ({
  query: dbMock.query,
  withClient: vi.fn(),
  queryPrepared: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));
vi.mock("../lib/shared-cache", () => ({
  tryAcquireAdvisoryLockDetailed: vi.fn(async () => ({ status: "acquired", session: { unlock: async () => undefined, end: async () => undefined } })),
}));

const { getSeasonSkipMarkers } = await import("../lib/lazy-cache");

beforeEach(() => {
  dbMock.calls = [];
  dbMock.query.mockClear();
});

describe("season skip markers batch loading", () => {
  it("loads state for all episodes with O(1) queries", async () => {
    const ten = await getSeasonSkipMarkers(1001, 1, { mode: { mode: "auto" }, limit: 10 });
    expect(ten.items).toHaveLength(10);
    const tenQueries = dbMock.query.mock.calls.length;
    expect(tenQueries).toBeLessThanOrEqual(7);

    dbMock.calls = [];
    dbMock.query.mockClear();
    const fifty = await getSeasonSkipMarkers(1002, 1, { mode: { mode: "auto" }, limit: 50 });
    expect(fifty.items).toHaveLength(50);
    expect(dbMock.query.mock.calls.length).toBe(tenQueries);
  });

  it("maps batched rows back to the right episode", async () => {
    const result = await getSeasonSkipMarkers(1003, 1, { mode: { mode: "auto" }, episodes: [1, 2, 3] });
    expect(result.items[1].markers).toMatchObject({ introStart: 80, introEnd: 170 });
    expect(result.items[0].markers).toBeNull();
    expect(result.meta).toMatchObject({ count: 3, requested: 3, refreshed: false });
  });

  it("caps the default response size", async () => {
    const result = await getSeasonSkipMarkers(1004, 2, { mode: { mode: "auto" } });
    expect(result.meta.requested).toBe(150);
    expect(result.meta.count).toBe(100);
    expect(result.items).toHaveLength(100);
  });
});
