import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TitleRow } from "../lib/types";

const dbMock = vi.hoisted(() => ({
  queries: [] as Array<{ sql: string; values: unknown[] }>,
  query: vi.fn(async (sql: string, values: unknown[] = []) => {
    dbMock.queries.push({ sql: String(sql), values });
    const text = String(sql).replace(/\s+/g, " ").toLowerCase();
    if (text.includes("select kp_images,kp_status")) {
      return { rows: [{ kp_images: null, kp_status: null }], rowCount: 1 };
    }
    if (text.includes("select omdb_ratings, omdb_status")) {
      return { rows: [{ omdb_ratings: null, omdb_status: null, updated_at: null }], rowCount: 1 };
    }
    if (text.includes("reserve_provider_request")) {
      return { rows: [{ result: "ok" }], rowCount: 1 };
    }
    if (text.includes("acquire_provider_token")) {
      return { rows: [{ wait_seconds: 0 }], rowCount: 1 };
    }
    if (text.includes("provider_rate_limits")) {
      return { rows: [{ requests: 1, window_started_at: new Date().toISOString() }], rowCount: 1 };
    }
    if (text.includes("provider_key_state")) {
      return { rows: [], rowCount: 0 };
    }
    return { rows: [], rowCount: 0 };
  }),
  withClient: vi.fn(),
}));
vi.mock("../lib/db", () => ({
  query: dbMock.query,
  withClient: dbMock.withClient,
  queryPrepared: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));
vi.mock("../lib/imdb", () => ({ resolveImdbId: vi.fn(async () => null) }));
vi.mock("../lib/shared-cache", () => ({
  tryAcquireAdvisoryLockDetailed: vi.fn(async () => ({ status: "acquired", session: { unlock: async () => undefined, end: async () => undefined } })),
}));
vi.mock("../lib/cache-metrics", () => ({ recordCacheMetric: vi.fn() }));

process.env.LAZY_CACHE_ENABLED = "true";
process.env.OMDB_API_KEY = "omdb-secret-key";
process.env.OMDB_API_BASE = "https://omdb.test";
process.env.OMDB_COOLDOWN_MINUTES = "60";
process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS = "24";
process.env.OMDB_LAZY_DAILY_LIMIT = "200";
process.env.KP_API_KEY = "kp-secret-key";
process.env.KP_API_BASE = "https://kp.test";
process.env.LAZY_CACHE_TIMEOUT_MS = "15000";
process.env.LAZY_ENRICH_TIMEOUT_MS = "2000";
process.env.INTRODB_API_KEYS = "";
process.env.INTRODB_API_BASE = "https://introdb.test";

const { enrichTitleOmdb, enrichTitleImages, enrichTitleOmdbDetailed, enrichTitleImagesDetailed, omdbRateLimitExpired } = await import("../lib/lazy-cache");

function omdbRow(overrides: Partial<TitleRow> = {}): TitleRow {
  return {
    id: 550,
    media_type: "movie",
    imdb_id: "tt0137523",
    omdb_ratings: null,
    omdb_status: null,
    updated_at: "2026-01-01T00:00:00.000Z",
    ...overrides,
  } as unknown as TitleRow;
}

function imageRow(overrides: Partial<TitleRow> = {}): TitleRow {
  return {
    id: 550,
    media_type: "movie",
    kp_id: 345,
    kp_status: null,
    kp_images: null,
    mapping_status: null,
    ...overrides,
  } as unknown as TitleRow;
}

function providerKeyCalls() {
  return dbMock.queries.filter((call) => call.sql.includes("INSERT INTO provider_key_state"));
}

function titleUpdates(pattern: RegExp) {
  return dbMock.queries.filter((call) => pattern.test(call.sql));
}

beforeEach(() => {
  dbMock.queries = [];
  dbMock.query.mockClear();
  vi.unstubAllGlobals();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("OMDb provider failures", () => {
  it("honours Retry-After on 429 and marks the title rate_limited", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", {
      status: 429,
      headers: { "Retry-After": "120" },
    })));
    const result = await enrichTitleOmdb(omdbRow());
    expect(result.omdb_status).toBeNull();
    const cooldown = providerKeyCalls();
    expect(cooldown).toHaveLength(1);
    expect(cooldown[0].values.slice(1, 4)).toEqual([expect.any(String), 120, "rate_limited"]);
    expect(titleUpdates(/omdb_status='rate_limited'/)).toHaveLength(1);
  });

  it("distinguishes 401/403 auth failures from rate limits", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));
    await enrichTitleOmdb(omdbRow());
    const cooldown = providerKeyCalls();
    expect(cooldown).toHaveLength(1);
    expect(cooldown[0].values.slice(2, 4)).toEqual([3600, "unauthorized"]);
    expect(titleUpdates(/omdb_status='error'/)).toHaveLength(1);
    expect(titleUpdates(/omdb_status='rate_limited'/)).toHaveLength(0);
  });

  it("classifies 402 as payment required with a cooldown", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 402 })));
    await enrichTitleOmdb(omdbRow());
    const cooldown = providerKeyCalls();
    expect(cooldown[0].values.slice(2, 4)).toEqual([3600, "payment_required"]);
    expect(titleUpdates(/omdb_status='rate_limited'/)).toHaveLength(1);
  });

  it("does not leak the API key in failure logs", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new Error("request failed https://omdb.test/?apikey=omdb-secret-key&i=tt1");
    }));
    await enrichTitleOmdb(omdbRow());
    const serialized = warn.mock.calls.map((call) => call.join(" ")).join("\n");
    expect(serialized).not.toContain("omdb-secret-key");
  });
});

describe("Kinopoisk image provider failures", () => {
  it("sets a retry-after cooldown on 429", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", {
      status: 429,
      headers: { "Retry-After": "30" },
    })));
    await enrichTitleImages(imageRow());
    const cooldown = providerKeyCalls();
    expect(cooldown).toHaveLength(1);
    expect(cooldown[0].values[0]).toBe("kinopoisk");
    expect(cooldown[0].values.slice(2, 4)).toEqual([30, "rate_limited"]);
    expect(titleUpdates(/kp_status=\$1/)).toHaveLength(1);
  });

  it("uses a distinct cooldown status for 401/403", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 403 })));
    await enrichTitleImages(imageRow());
    const cooldown = providerKeyCalls();
    expect(cooldown[0].values.slice(2, 4)).toEqual([3600, "forbidden"]);
  });
});

describe("title enrichment degradation status", () => {
  it("reports degraded when OMDb or Kinopoisk fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
    const omdb = await enrichTitleOmdbDetailed(omdbRow());
    expect(omdb.status).toBe("degraded");
    const images = await enrichTitleImagesDetailed(imageRow());
    expect(images.status).toBe("degraded");
  });

  it("reports ok when OMDb returns ratings", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      Response: "True",
      Ratings: [{ Source: "Rotten Tomatoes", Value: "79%" }],
    }), { status: 200, headers: { "content-type": "application/json" } })));
    const result = await enrichTitleOmdbDetailed(omdbRow());
    expect(result.status).toBe("ok");
    expect(result.row.omdb_ratings).toEqual([{ Source: "Rotten Tomatoes", Value: "79%" }]);
  });

  it("reports skipped when enrichment is not configured or already complete", async () => {
    const result = await enrichTitleOmdbDetailed(omdbRow({
      omdb_ratings: [{ Source: "Rotten Tomatoes", Value: "79%" }],
      omdb_status: "done",
    }));
    expect(result.status).toBe("skipped");
    const images = await enrichTitleImagesDetailed(imageRow({
      mapping_status: "conflict",
    }));
    expect(images.status).toBe("skipped");
  });
});

describe("dynamic lazy-cache configuration", () => {
  it("reloads OMDb cooldown hours and enabled flag without re-importing", async () => {
    const before = process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS;
    const updatedAt = new Date(Date.now() - 2 * 3_600_000);
    try {
      process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS = "24";
      expect(omdbRateLimitExpired(updatedAt)).toBe(false);
      process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS = "1";
      expect(omdbRateLimitExpired(updatedAt)).toBe(true);
    } finally {
      if (before === undefined) delete process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS;
      else process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS = before;
    }

    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ Response: "True", Ratings: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const enabledBefore = process.env.LAZY_CACHE_ENABLED;
    try {
      process.env.LAZY_CACHE_ENABLED = "false";
      const disabled = await enrichTitleOmdbDetailed(omdbRow());
      expect(disabled.status).toBe("skipped");
      expect(fetchMock).not.toHaveBeenCalled();
      process.env.LAZY_CACHE_ENABLED = "true";
      const enabled = await enrichTitleOmdbDetailed(omdbRow());
      expect(enabled.status).toBe("ok");
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      if (enabledBefore === undefined) delete process.env.LAZY_CACHE_ENABLED;
      else process.env.LAZY_CACHE_ENABLED = enabledBefore;
    }
  });
});
