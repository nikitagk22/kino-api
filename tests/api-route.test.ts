import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { encodeRecommendationCache } from "../lib/recommendation-cache";

const dbMock = vi.hoisted(() => ({
  query: vi.fn(async (_sql: string, _values: unknown[] = []) => ({ rows: [] as unknown[], rowCount: 0 })),
  queryPrepared: vi.fn(async (_name: string, _sql: string, _values: unknown[] = []) => ({ rows: [] as unknown[], rowCount: 0 })),
  withClient: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));

const cacheMock = vi.hoisted(() => {
  type Entry = { payload: unknown; expiresAt: number; ttl: number };
  const store = new Map<string, Entry>();
  return {
    store,
    read: vi.fn(async <T>(key: string, namespace: string): Promise<T | null> => {
      const entry = store.get(`${namespace}:${key}`);
      if (!entry || entry.expiresAt <= Date.now()) return null;
      return entry.payload as T;
    }),
    readAny: vi.fn(async <T>(key: string, namespace: string): Promise<T | null> => {
      const entry = store.get(`${namespace}:${key}`);
      return entry ? entry.payload as T : null;
    }),
    readEntry: vi.fn(async <T>(key: string, namespace: string) => {
      const entry = store.get(`${namespace}:${key}`);
      if (!entry) return null;
      return { payload: entry.payload as T, expiresAt: new Date(entry.expiresAt), stale: entry.expiresAt <= Date.now() };
    }),
    write: vi.fn(async (key: string, namespace: string, payload: unknown, ttlSeconds: number) => {
      store.set(`${namespace}:${key}`, { payload, ttl: ttlSeconds, expiresAt: Date.now() + ttlSeconds * 1000 });
    }),
    singleflight: vi.fn(async <T>(_key: string, loader: () => Promise<T>) => loader()),
  };
});

const rateLimitMock = vi.hoisted(() => ({
  checkIpRateLimit: vi.fn(async () => ({ allowed: true, limit: 8, remaining: 7, retryAfter: 0, banned: false })),
}));

const lazyMock = vi.hoisted(() => ({
  enrichTitleImagesDetailed: vi.fn(async (row: unknown) => ({ row, status: "skipped" })),
  enrichTitleOmdbDetailed: vi.fn(async (row: unknown) => ({ row, status: "skipped" })),
  getOrFetchSkipMarkers: vi.fn(),
  getSeasonSkipMarkers: vi.fn(),
  parseSkipProviders: vi.fn(() => ({ mode: "auto", providers: [] })),
  resolveSkipEpisode: vi.fn(async (_tmdbId: number, season: number, episode: number) => ({ season, episode, virtual: false })),
  acquireDistributedQuota: vi.fn(async () => true),
  lazyCacheEnabled: vi.fn(() => false),
}));

const quotaMock = vi.hoisted(() => ({
  acquireDistributedQuota: vi.fn(async () => true),
}));

const providerMock = vi.hoisted(() => {
  class ProviderRequestError extends Error {
    constructor(
      public readonly provider: string,
      message: string,
      public readonly status = 0,
      public readonly retryAfterMs: number | null = null,
    ) {
      super(message);
      this.name = "ProviderRequestError";
    }
  }
  return {
    ProviderRequestError,
    providerRequest: vi.fn(async () => ({ status: 200, ok: true, headers: new Headers(), body: "{}" })),
  };
});

vi.mock("../lib/db", () => dbMock);
vi.mock("../lib/database-sync", () => ({
  applySync: vi.fn(),
  syncAuthorized: vi.fn(() => true),
  syncManifest: vi.fn(),
  syncSchema: vi.fn(),
}));
vi.mock("../lib/http", async () => {
  const actual = await vi.importActual<typeof import("../lib/http")>("../lib/http");
  return { ...actual, authorize: vi.fn(async () => true) };
});
vi.mock("../lib/rate-limit", () => rateLimitMock);
vi.mock("../lib/memoize", () => ({
  memoizeAsync: vi.fn(async <T>(_key: string, _ttl: number, loader: () => Promise<T>) => loader()),
}));
vi.mock("../lib/lazy-cache", () => lazyMock);
vi.mock("../lib/shared-cache", async () => {
  const actual = await vi.importActual<typeof import("../lib/shared-cache")>("../lib/shared-cache");
  return {
    ...actual,
    readSharedCache: cacheMock.read,
    readSharedCacheAny: cacheMock.readAny,
    readSharedCacheEntry: cacheMock.readEntry,
    writeSharedCache: cacheMock.write,
    withSharedSingleflight: cacheMock.singleflight,
  };
});
vi.mock("../lib/provider-http", () => providerMock);
vi.mock("../lib/provider-quota", () => quotaMock);

const route = await import("../app/api/v1/[...path]/route");
const { GET, POST } = route;

type RouteInit = { headers?: Record<string, string> };

function request(path: string, init: RouteInit = {}) {
  return new NextRequest(`http://localhost/api/v1/${path}`, {
    headers: { authorization: "Bearer test-master-key", ...(init.headers ?? {}) },
  });
}

async function callGet(path: string, init: RouteInit = {}) {
  const url = new URL(`http://localhost/api/v1/${path}`);
  const requestPath = url.pathname.replace(/^\/api\/v1\/?/, "").split("/").filter(Boolean);
  return GET(request(`${requestPath.join("/")}${url.search}`, init), { params: Promise.resolve({ path: requestPath }) });
}

async function callPost(path: string, body: unknown, init: RouteInit = {}) {
  const url = new URL(`http://localhost/api/v1/${path}`);
  const requestPath = url.pathname.replace(/^\/api\/v1\/?/, "").split("/").filter(Boolean);
  const req = new NextRequest(`http://localhost/${path}`, {
    method: "POST",
    body: JSON.stringify(body),
    headers: { "content-type": "application/json", authorization: "Bearer test-master-key", ...(init.headers ?? {}) },
  });
  return POST(req, { params: Promise.resolve({ path: requestPath }) });
}

beforeEach(() => {
  process.env.API_KEYS = "test-master-key";
  cacheMock.store.clear();
  dbMock.query.mockReset();
  dbMock.query.mockResolvedValue({ rows: [], rowCount: 0 });
  dbMock.queryPrepared.mockReset();
  dbMock.queryPrepared.mockResolvedValue({ rows: [], rowCount: 0 });
  lazyMock.enrichTitleImagesDetailed.mockClear();
  lazyMock.enrichTitleImagesDetailed.mockImplementation(async (row: unknown) => ({ row, status: "skipped" }));
  lazyMock.enrichTitleOmdbDetailed.mockClear();
  lazyMock.enrichTitleOmdbDetailed.mockImplementation(async (row: unknown) => ({ row, status: "skipped" }));
  lazyMock.acquireDistributedQuota.mockClear();
  lazyMock.acquireDistributedQuota.mockResolvedValue(true);
  cacheMock.write.mockClear();
  providerMock.providerRequest.mockReset();
  providerMock.providerRequest.mockResolvedValue({ status: 200, ok: true, headers: new Headers(), body: "{}" });
  quotaMock.acquireDistributedQuota.mockReset();
  quotaMock.acquireDistributedQuota.mockResolvedValue(true);
});

describe("changes cursor precision", () => {
  it("preserves microsecond timestamps through the cursor", () => {
    const cursor = route.encodeCursor({
      updatedAt: "2026-01-01T10:00:00.123456Z",
      id: 550,
      type: "movie",
    });
    expect(route.decodeCursor(cursor)).toEqual({
      updatedAt: "2026-01-01T10:00:00.123456Z",
      id: 550,
      type: "movie",
    });
    expect(route.isValidIsoTimestamp("2026-01-01T10:00:00.123456+03:00")).toBe(true);
    expect(route.isValidIsoTimestamp("2026-02-31T10:00:00Z")).toBe(false);
    expect(route.isValidIsoTimestamp("not-a-date")).toBe(false);
  });

  it("returns microsecond updated_at values and feeds the exact cursor back to SQL", async () => {
    const rows = [
      { id: 10, media_type: "movie", updated_at: "2026-01-01T10:00:00.000100Z", kp_id: 1 },
      { id: 11, media_type: "movie", updated_at: "2026-01-01T10:00:00.000200Z", kp_id: 2 },
      { id: 12, media_type: "movie", updated_at: "2026-01-01T10:00:00.000300Z", kp_id: 3 },
    ];
    dbMock.query.mockResolvedValueOnce({ rows, rowCount: rows.length });
    const first = await callGet("changes?limit=2");
    expect(first.status).toBe(200);
    const payload = await first.json();
    expect(payload.data[1].updatedAt).toBe("2026-01-01T10:00:00.000200Z");
    const sql = String(dbMock.query.mock.calls[0][0]);
    expect(sql).toContain("to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')");
    expect(payload.meta.nextCursor).toBeTruthy();
    expect(route.decodeCursor(payload.meta.nextCursor)).toEqual({
      updatedAt: "2026-01-01T10:00:00.000200Z",
      id: 11,
      type: "movie",
    });

    dbMock.query.mockResolvedValueOnce({ rows: [rows[2]], rowCount: 1 });
    const second = await callGet(`changes?limit=2&cursor=${encodeURIComponent(payload.meta.nextCursor)}`);
    expect(second.status).toBe(200);
    expect(dbMock.query.mock.calls[1][1]?.[0]).toBe("2026-01-01T10:00:00.000200Z");
  });

  it("accepts microsecond since and rejects invalid calendar dates", async () => {
    const ok = await callGet("changes?since=2026-01-01T10:00:00.123456Z");
    expect(ok.status).toBe(200);
    expect(dbMock.query.mock.calls[0][1]?.[0]).toBe("2026-01-01T10:00:00.123456Z");
    const bad = await callGet("changes?since=2026-02-31T10:00:00Z");
    expect(bad.status).toBe(400);
  });
});

function titleRowFixture(overrides: Record<string, unknown> = {}) {
  return {
    id: 550,
    media_type: "movie",
    title_ru: "Бойцовский клуб",
    title_en: "Fight Club",
    original_title: "Fight Club",
    overview_ru: null,
    overview_en: null,
    tagline_ru: null,
    tagline_en: null,
    short_description_ru: null,
    year: 1999,
    release_date: "1999-10-15",
    runtime: 139,
    genres_ru: "драма",
    countries_ru: "США",
    country_codes: ["US"],
    age_rating: "18+",
    rating_tmdb: 8.4,
    votes_tmdb: 100,
    rating_kp: null,
    votes_kp: null,
    rating_imdb: null,
    votes_imdb: null,
    tmdb_poster_path: "/poster.jpg",
    tmdb_backdrop_path: null,
    apbugall_poster_path: null,
    cover_url: null,
    logo_url: null,
    tmdb_posters: null,
    tmdb_backdrops: null,
    kp_images: null,
    kp_stills: null,
    budget: null,
    revenue: null,
    popularity: 10,
    voiceovers: [],
    trailer_key_ru: null,
    trailer_key_en: null,
    kp_id: 361,
    kp_year: null,
    kp_release_date: null,
    kp_status: "done",
    mapping_status: "verified",
    mapping_conflict: null,
    imdb_id: "tt0137523",
    status: "Released",
    updated_at: "2026-01-01T00:00:00.000Z",
    shikimori_id: null,
    myanimelist_id: null,
    rating_shikimori: null,
    rating_mal: null,
    anime_genres_ru: null,
    anime_studios: null,
    omdb_ratings: null,
    omdb_status: null,
    ...overrides,
  };
}

describe("title card degraded enrichment caching", () => {
  it("caches a degraded title response with a short TTL", async () => {
    dbMock.queryPrepared.mockResolvedValueOnce({ rows: [titleRowFixture()], rowCount: 1 });
    lazyMock.enrichTitleOmdbDetailed.mockImplementation(async (row: unknown) => ({ row, status: "degraded" }));
    const response = await callGet("titles/by/tmdb/550?type=movie");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.meta.degraded).toBe(true);
    expect(cacheMock.write).toHaveBeenCalledTimes(1);
    expect(cacheMock.write.mock.calls[0][3]).toBe(60);
  });

  it("caches a complete title response for the full TTL", async () => {
    dbMock.queryPrepared.mockResolvedValueOnce({ rows: [titleRowFixture()], rowCount: 1 });
    lazyMock.enrichTitleOmdbDetailed.mockImplementation(async (row: unknown) => ({
      row: { ...(row as object), omdb_status: "done" },
      status: "ok",
    }));
    const response = await callGet("titles/by/tmdb/550?type=movie");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.meta).not.toHaveProperty("degraded");
    expect(cacheMock.write.mock.calls[0][3]).toBe(21600);
  });
});

describe("Kinopoisk mapping status filtering", () => {
  it("does not resolve a title through an unverified or conflicting kp_id", async () => {
    dbMock.query.mockImplementationOnce(async (sql: string) => {
      if (!String(sql).includes("(i.mapping_status IS NULL OR i.mapping_status = 'verified')")) {
        return { rows: [{ id: 550, media_type: "movie", imdb_id: "tt0137523" }], rowCount: 1 };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("titles/by/kinopoisk/361");
    expect(response.status).toBe(404);
    expect(String(dbMock.query.mock.calls[0][0])).toContain("mapping_status");
  });

  it("filters unverified kp_ids when enriching relation ids", async () => {
    dbMock.query.mockImplementation(async (sql: string, values: unknown[] = []) => {
      const text = String(sql);
      if (text.includes("SELECT i.id,i.media_type,i.imdb_id FROM titles i") && text.includes("WHERE i.id=$1")) {
        return { rows: [{ id: 550, media_type: "movie", imdb_id: "tt0137523" }], rowCount: 1 };
      }
      if (text.includes("SELECT id, media_type, kp_id, budget, revenue")) {
        return { rows: [{
          id: 550, media_type: "movie", kp_id: 361, budget: null, revenue: null,
          kp_premiere_world: null, kp_premiere_ru: null, kp_premiere_digital: null,
          kp_premiere_dvd: null, kp_premiere_bluray: null, kp_distributors: null,
          tmdb_release_dates: null, mapping_status: "verified",
          trailer_key_ru: null, trailer_key_en: null,
        }], rowCount: 1 };
      }
      if (text.includes("FROM title_kp_rich")) {
        return { rows: [{ item_id: 550, media_type: "movie", kp_id: 361, facts: null, awards: null, box_office: null, distributions: null, relations: [{ kinopoiskId: 999, nameRu: "Other", nameEn: null, nameOriginal: null, posterUrl: null, posterUrlPreview: null, relationType: "SEQUEL" }], videos: null, staff: null, staff_total: 0, updated_at: "2026-01-01T00:00:00.000Z" }], rowCount: 1 };
      }
      if (text.includes("FROM titles i") && text.includes("i.kp_id = ANY(")) {
        if (!text.includes("mapping_status IS NULL OR") || !values.length) return { rows: [], rowCount: 0 };
        return { rows: [{ kp_id: 999, id: 777, imdb_id: "tt9999999" }], rowCount: 1 };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("titles/by/tmdb/550/relations?type=movie");
    expect(response.status).toBe(200);
    const relationQuery = dbMock.query.mock.calls.find(([sql]) => String(sql).includes("i.kp_id = ANY("));
    expect(String(relationQuery?.[0])).toContain("mapping_status IS NULL OR");
    const payload = await response.json();
    expect(payload.data[0]).toMatchObject({ tmdbId: 777, imdbId: "tt9999999" });
  });
});

describe("collection local mapping filter", () => {
  it("does not link collection cards to unverified kp rows", async () => {
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("FROM kp_collections")) {
        return { rows: [{
          payload: {
            data: [{ id: { kinopoisk: 301, imdb: "tt0133093", tmdb: null }, type: "movie", title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" }, year: 1999, ratings: { kinopoisk: 8.5, imdb: 8.7 }, poster: null, description: null }],
            meta: { collection: "top250-movies", page: 1, count: 1 },
          },
          fetched_at: "2026-01-01T00:00:00.000Z",
          recent_error: false,
        }], rowCount: 1 };
      }
      if (text.includes("FROM titles") && text.includes("kp_id = ANY")) return { rows: [], rowCount: 0 };
      if (text.includes("FROM kp_external_ids")) return { rows: [], rowCount: 0 };
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("collections/top250-movies");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data[0].id).toEqual({ kinopoisk: 301, imdb: null, tmdb: null });
    const localQuery = dbMock.query.mock.calls.find(([sql]) => String(sql).includes("kp_id = ANY"));
    expect(String(localQuery?.[0])).toContain("mapping_status IS NULL OR i.mapping_status = 'verified'");
  });
});

describe("rare genre validation", () => {
  it("returns an empty page for an unknown genre without running sample SQL", async () => {
    const response = await callGet("titles?genre=unknown-random-genre");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data).toEqual([]);
    expect(payload.meta.hasNext).toBe(false);
    expect(dbMock.query).not.toHaveBeenCalled();
  });
});

describe("changes 304 response headers", () => {
  it("keeps CORS and Vary headers on not-modified responses", async () => {
    const rows = [{ id: 1, media_type: "movie", updated_at: "2026-01-01T10:00:00.000001Z", kp_id: 1 }];
    dbMock.query.mockResolvedValue({ rows, rowCount: rows.length });
    const first = await callGet("changes?limit=10");
    expect(first.status).toBe(200);
    const etag = first.headers.get("etag");
    expect(etag).toBeTruthy();
    const second = await callGet("changes?limit=10", { headers: { "if-none-match": etag! } });
    expect(second.status).toBe(304);
    expect(second.headers.get("access-control-allow-origin")).toBe("*");
    expect(second.headers.get("vary")).toContain("Accept-Language");
    expect(second.headers.get("access-control-expose-headers")).toContain("X-Request-Id");
  });
});

describe("TMDB list negative cache", () => {
  it("caches a 404 negative result instead of refetching TMDB", async () => {
    providerMock.providerRequest.mockResolvedValue({
      status: 404,
      ok: false,
      headers: new Headers(),
      body: "",
    });
    const first = await callGet("collections/tmdb/lists/trending-all-day");
    expect(first.status).toBe(404);
    const second = await callGet("collections/tmdb/lists/trending-all-day");
    expect(second.status).toBe(404);
    expect(providerMock.providerRequest).toHaveBeenCalledTimes(1);
    expect(cacheMock.write).toHaveBeenCalledWith(
      "list:trending-all-day:ru-RU:1",
      "tmdb-collection",
      expect.objectContaining({ __kino_cache_negative__: true }),
      300,
    );
  });
});

describe("catalog stats freshness", () => {
  function statsRow(updatedAt: string) {
    return {
      movies: "100", shows: "20", seasons: "30", episodes: "300", people: "40", markers: "5",
      updated_at: updatedAt,
    };
  }

  it("serves a fresh catalog_stats row", async () => {
    dbMock.query.mockResolvedValueOnce({ rows: [statsRow(new Date().toISOString())], rowCount: 1 });
    const response = await callGet("stats");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data.movies).toBe(100);
    expect(payload.meta).toMatchObject({ stale: false, source: "catalog_stats" });
  });

  it("falls back to live counts when catalog_stats is stale", async () => {
    const old = new Date(Date.now() - 2 * 3600_000).toISOString();
    dbMock.query
      .mockResolvedValueOnce({ rows: [statsRow(old)], rowCount: 1 })
      .mockResolvedValueOnce({ rows: [{
        movies: "101", shows: "21", seasons: "31", episodes: "301", people: "41", markers: "6",
      }], rowCount: 1 });
    const response = await callGet("stats");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data.movies).toBe(101);
    expect(payload.meta).toMatchObject({ stale: false, source: "live", fallback: true, catalogStatsUpdatedAt: old });
  });

  it("keeps serving the stale row with meta.stale when fallback fails", async () => {
    const old = new Date(Date.now() - 2 * 3600_000).toISOString();
    dbMock.query
      .mockResolvedValueOnce({ rows: [statsRow(old)], rowCount: 1 })
      .mockRejectedValueOnce(new Error("count failed"));
    const response = await callGet("stats");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data.movies).toBe(100);
    expect(payload.meta).toMatchObject({ stale: true, source: "catalog_stats", updatedAt: old });
  });
});

describe("people prefix query", () => {
  it("uses index-friendly lower(name) range predicates instead of OR LIKE", async () => {
    dbMock.query.mockResolvedValueOnce({
      rows: [{ id: 1, name_ru: "Иван", name_en: "Ivan" }],
      rowCount: 1,
    });
    const response = await callGet("people?q=Ив&limit=10&page=1");
    expect(response.status).toBe(200);
    const sql = String(dbMock.query.mock.calls[0][0]);
    expect(sql).toContain("lower(name_ru) >= lower($1)");
    expect(sql).toContain("lower(name_en) >= lower($1)");
    expect(sql).not.toContain("LIKE");
    expect(dbMock.query.mock.calls[0][1]).toEqual(["Ив", 11, 0]);
  });
});

describe("similar and recommendations partial links", () => {
  it("returns 404 for a missing target title", async () => {
    dbMock.query.mockResolvedValueOnce({ rows: [], rowCount: 0 });
    const response = await callGet("titles/movie/999999/similar");
    expect(response.status).toBe(404);
  });

  it("keeps 1-2 valid TMDB links instead of discarding them", async () => {
    dbMock.query.mockImplementation(async (sql: string, values: unknown[] = []) => {
      const text = String(sql);
      if (text.includes("SELECT 1 AS exists FROM titles")) {
        return { rows: [{ exists: 1 }], rowCount: 1 };
      }
      if (text.includes("FROM title_tmdb_links")) {
        return { rows: [{ ids: [101, 102] }], rowCount: 1 };
      }
      if (text.includes("WHERE (i.id, i.media_type) IN") && values.length === 4 && values[0] === 101) {
        return {
          rows: [
            titleRowFixture({ id: 101, title_ru: "Первый", title_en: "First" }),
            titleRowFixture({ id: 102, title_ru: "Второй", title_en: "Second" }),
          ],
          rowCount: 2,
        };
      }
      if (text.includes("recommendation_score") || text.includes("recommendation_features")) {
        return { rows: [], rowCount: 0 };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("titles/movie/550/similar");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data).toHaveLength(2);
    expect(payload.meta).toMatchObject({ count: 2, source: "tmdb" });
  });
});

describe("recommendation cache freshness", () => {
  function recommendationState(staleAgeSeconds: number) {
    return {
      target_updated_at: "2026-01-01T00:00:00.000Z",
      cache_target_updated_at: "2025-12-31T00:00:00.000Z",
      is_fresh: false,
      is_not_expired: true,
      stale_age_seconds: staleAgeSeconds,
      payload: encodeRecommendationCache([{ id: 550, type: "movie", score: 5 }]),
    };
  }

  function mockRecommendationDb(state: ReturnType<typeof recommendationState>) {
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("SELECT 1 AS exists FROM titles")) return { rows: [{ exists: 1 }], rowCount: 1 };
      if (text.includes("FROM title_tmdb_links")) return { rows: [{ ids: [] }], rowCount: 1 };
      if (text.includes("LEFT JOIN recommendation_cache")) return { rows: [state], rowCount: 1 };
      if (text.includes("WHERE (i.id,i.media_type) IN") && text.includes("i.tmdb_status='done'")) {
        return { rows: [titleRowFixture({ id: 550 })], rowCount: 1 };
      }
      if (text.includes("WITH target_people")) return { rows: [], rowCount: 0 };
      if (text.includes("recommendation_features")) {
        return { rows: [{ ...titleRowFixture({ id: 777, title_ru: "Новый" }), recommendation_score: 9 }], rowCount: 1 };
      }
      if (text.includes("INSERT INTO recommendation_cache")) return { rows: [], rowCount: 0 };
      if (text.includes("recommendation_cache_valid=TRUE")) return { rows: [], rowCount: 0 };
      return { rows: [], rowCount: 0 };
    });
  }

  it("serves a mildly stale cache and refreshes it in the background", async () => {
    mockRecommendationDb(recommendationState(10));
    const response = await callGet("titles/movie/550/similar");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data[0].id.tmdb).toBe(550);
    expect(payload.data[0].recommendationScore).toBe(5);
    await new Promise((resolve) => setTimeout(resolve, 25));
    const insert = dbMock.query.mock.calls.find(([sql]) => String(sql).includes("INSERT INTO recommendation_cache"));
    expect(insert).toBeDefined();
    expect(String((insert![1] as unknown[])[3])).toContain("777");
  });

  it("rebuilds synchronously once stale cache exceeds the stale window", async () => {
    mockRecommendationDb(recommendationState(999_999));
    const response = await callGet("titles/movie/550/recommendations");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data[0].id.tmdb).toBe(777);
    expect(payload.data[0].recommendationScore).toBe(9);
  });
});

describe("unified tmdb_status visibility filters", () => {
  it("filters failed and pending cards out of direct title lookups", async () => {
    dbMock.queryPrepared.mockImplementationOnce(async (_name: string, sql: string) => {
      if (!String(sql).includes("i.tmdb_status IN ('done', 'ignored')")) {
        return { rows: [titleRowFixture({ tmdb_status: "pending" })], rowCount: 1 };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("titles/by/tmdb/550?type=movie");
    expect(response.status).toBe(404);
    expect(String(dbMock.queryPrepared.mock.calls[0][1])).toContain("i.tmdb_status IN ('done', 'ignored')");
    expect(cacheMock.write).not.toHaveBeenCalled();
  });
});

describe("POST /titles/batch validation and credits", () => {
  it("returns 400 instead of 503 when items contain null", async () => {
    const response = await callPost("titles/batch", { items: [null] });
    expect(response.status).toBe(400);
    const payload = await response.json();
    expect(payload.error.code).toBe("INVALID_REQUEST");
  });

  it("rejects negative numeric identifiers", async () => {
    const response = await callPost("titles/batch", { items: [{ source: "tmdb", id: "-550", type: "movie" }] });
    expect(response.status).toBe(400);
  });

  it("caps TMDB credits and fills missing cards from KP staff", async () => {
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("WITH input(idx,source")) {
        return {
          rows: [
            { idx: 0, id: 550, media_type: "movie", imdb_id: "tt0137523", popularity: 10 },
            { idx: 1, id: 551, media_type: "movie", imdb_id: null, popularity: 5 },
          ],
          rowCount: 2,
        };
      }
      if (text.includes("row_number() OVER") && text.includes("q.rn <= 40")) {
        return {
          rows: [{
            movie_id: 550, media_type: "movie", id: 819, name_ru: "Эдвард Нортон", name_en: "Edward Norton",
            profile_path: null, birth_date: null, profession: "actor", character_ru: null, character_en: "Narrator",
            order_index: 0, source: "tmdb",
          }],
          rowCount: 1,
        };
      }
      if (text.includes("FROM title_kp_rich r") && text.includes("SELECT r.item_id AS movie_id")) {
        return {
          rows: [{
            movie_id: 551, media_type: "movie",
            staff: [{ staffId: 37859, nameRu: "Леонардо ДиКаприо", nameEn: "Leonardo DiCaprio", professionKey: "ACTOR", description: "Cobb" }],
          }],
          rowCount: 1,
        };
      }
      if (text.includes("FROM titles i") && text.includes("(i.id,i.media_type) IN")) {
        return {
          rows: [
            titleRowFixture({ id: 550 }),
            titleRowFixture({ id: 551, kp_id: 301, imdb_id: null }),
          ],
          rowCount: 2,
        };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callPost("titles/batch?include=credits", {
      items: [
        { source: "tmdb", id: "550", type: "movie" },
        { source: "kinopoisk", id: "301", type: "movie" },
      ],
    });
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data[0].credits).toHaveLength(1);
    expect(payload.data[0].credits[0]).toMatchObject({ id: 819, name_ru: "Эдвард Нортон" });
    expect(payload.data[1].credits).toHaveLength(1);
    expect(payload.data[1].credits[0]).toMatchObject({ id: -37859, source: "kinopoisk", kinopoiskId: 37859 });
    const creditsSql = dbMock.query.mock.calls.find(([sql]) => String(sql).includes("q.rn <= 40"));
    expect(String(creditsSql?.[0])).toContain("row_number() OVER");
  });
});

describe("Kinopoisk person negative cache, local data and quota", () => {
  it("caches 404 responses and does not hit the provider again", async () => {
    providerMock.providerRequest.mockResolvedValue({ status: 404, ok: false, headers: new Headers(), body: "" });
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("FROM kp_persons")) return { rows: [], rowCount: 0 };
      if (text.includes("FROM cast_crew") && text.includes("kinopoisk_id")) return { rows: [], rowCount: 0 };
      return { rows: [], rowCount: 0 };
    });
    const first = await callGet("people/by/kinopoisk/999");
    expect(first.status).toBe(404);
    expect(cacheMock.write).toHaveBeenCalledWith(
      "person:999",
      "kp-person",
      { notFound: true },
      86400,
    );
    const second = await callGet("people/by/kinopoisk/999");
    expect(second.status).toBe(404);
    expect(providerMock.providerRequest).toHaveBeenCalledTimes(1);
  });

  it("serves local cast_crew data without calling Kinopoisk", async () => {
    providerMock.providerRequest.mockClear();
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("FROM kp_persons")) return { rows: [], rowCount: 0 };
      if (text.includes("FROM cast_crew") && text.includes("kinopoisk_id")) {
        return {
          rows: [{
            id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: "/brad.jpg",
            birth_date: "1963-12-18", death_date: null, place_of_birth: "Shawnee", known_for_department: "Acting",
          }],
          rowCount: 1,
        };
      }
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("people/by/kinopoisk/25584");
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.data.id.kinopoisk).toBe(25584);
    expect(payload.data.name).toEqual({ ru: "Брэд Питт", en: "Brad Pitt" });
    expect(payload.meta).toMatchObject({ source: "kinopoisk", cached: true, local: true });
    expect(providerMock.providerRequest).not.toHaveBeenCalled();
  });

  it("returns unavailable with Retry-After when the quota is exhausted", async () => {
    quotaMock.acquireDistributedQuota.mockResolvedValueOnce(false);
    providerMock.providerRequest.mockClear();
    dbMock.query.mockImplementation(async (sql: string) => {
      const text = String(sql);
      if (text.includes("FROM kp_persons")) return { rows: [], rowCount: 0 };
      if (text.includes("FROM cast_crew") && text.includes("kinopoisk_id")) return { rows: [], rowCount: 0 };
      return { rows: [], rowCount: 0 };
    });
    const response = await callGet("people/by/kinopoisk/12345");
    expect(response.status).toBe(503);
    expect(response.headers.get("retry-after")).toBe("1");
    expect(providerMock.providerRequest).not.toHaveBeenCalled();
    expect(quotaMock.acquireDistributedQuota).toHaveBeenCalledWith("kinopoisk", 15, expect.any(Object));
  });
});
