import { readFileSync } from "node:fs";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
  isRecentRelease,
  kinopoiskImages,
  omdbRateLimitExpired,
  parseIntroDbSegment,
  providerDataFromEntries,
  shouldSkipIntroDb,
} from "../lib/lazy-cache";
import { emptySkipFlags } from "../lib/skip-markers";
import type { TitleRow } from "../lib/types";

type FakeRow = Record<string, unknown>;
type FakeResult = { rows: FakeRow[]; rowCount: number };

const dbMock = vi.hoisted(() => {
  const state = {
    titleImdb: null as string | null,
    imdbRow: null as FakeRow | null,
    skipTimestamp: null as FakeRow | null,
    providerRows: [] as FakeRow[],
    cutRows: [] as FakeRow[],
    updates: [] as unknown[][],
    locked: false,
  };

  function respond(sql: string, values: unknown[] = []): FakeResult {
    const text = String(sql).replace(/\s+/g, " ").trim().toLowerCase();
    if (text.includes("pg_try_advisory_lock")) return { rows: [{ locked: state.locked }], rowCount: 1 };
    if (text.includes("pg_advisory_unlock")) return { rows: [], rowCount: 0 };
    if (text.includes("update titles")) {
      state.updates.push(values);
      return { rows: [], rowCount: 1 };
    }
    if (text.includes("insert into provider_rate_limits")) {
      return { rows: [{ requests: 1, window_started_at: new Date().toISOString() }], rowCount: 1 };
    }
    if (text.includes("acquire_provider_token")) return { rows: [{ wait_seconds: 0 }], rowCount: 1 };
    if (text.includes("imdb_checked_at") && text.includes("from titles")) {
      return { rows: state.imdbRow ? [state.imdbRow] : [], rowCount: state.imdbRow ? 1 : 0 };
    }
    if (text.startsWith("select imdb_id from titles")) {
      return { rows: [{ imdb_id: state.titleImdb }], rowCount: 1 };
    }
    if (text.includes("from skip_timestamps st")) {
      return { rows: state.skipTimestamp ? [state.skipTimestamp] : [], rowCount: state.skipTimestamp ? 1 : 0 };
    }
    if (text.includes("from skip_timestamp_providers p")) {
      return { rows: state.providerRows, rowCount: state.providerRows.length };
    }
    if (text.includes("from skip_timestamp_cuts")) {
      return { rows: state.cutRows, rowCount: state.cutRows.length };
    }
    if (text.includes("provider_key_state")) {
      // Preserve the in-process key rotation fallback the unit tests exercise
      // when the shared key-state table is unreachable.
      throw new Error("provider_key_state unavailable in unit tests");
    }
    return { rows: [], rowCount: 0 };
  }

  const query = vi.fn(async (sql: string, values: unknown[] = []) => respond(sql, values));
  const withClient = vi.fn(async (
    handler: (client: { query: (sql: string, values?: unknown[]) => Promise<FakeResult> }) => Promise<unknown>,
  ) => handler({ query: async (sql: string, values: unknown[] = []) => respond(sql, values) }));

  return { state, query, withClient, respond };
});

vi.mock("../lib/db", () => ({
  query: dbMock.query,
  withClient: dbMock.withClient,
  queryPrepared: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));

const imdbMock = vi.hoisted(() => ({ resolveImdbId: vi.fn() }));
vi.mock("../lib/imdb", () => ({ resolveImdbId: imdbMock.resolveImdbId }));

const lockMock = vi.hoisted(() => ({
  acquired: 0,
  tryAcquireAdvisoryLockDetailed: vi.fn(),
}));
vi.mock("../lib/shared-cache", () => ({
  tryAcquireAdvisoryLockDetailed: (...args: unknown[]) => lockMock.tryAcquireAdvisoryLockDetailed(...args),
}));

function restoreEnv(name: string, value: string | undefined) {
  if (value === undefined) delete process.env[name];
  else process.env[name] = value;
}

function skipTimestampRow(overrides: FakeRow = {}): FakeRow {
  return {
    introStart: 80,
    introEnd: 170,
    recapStart: null,
    recapEnd: null,
    creditsStart: 1300,
    creditsEnd: 1400,
    previewStart: null,
    previewEnd: null,
    source: "theintrodb",
    updatedAt: new Date(),
    durationMs: null,
    runtime: null,
    variants: [],
    noIntro: null,
    noRecap: null,
    noCredits: null,
    noPreview: null,
    ...overrides,
  };
}

beforeEach(() => {
  dbMock.state.titleImdb = null;
  dbMock.state.imdbRow = null;
  dbMock.state.skipTimestamp = null;
  dbMock.state.providerRows = [];
  dbMock.state.cutRows = [];
  dbMock.state.updates = [];
  dbMock.state.locked = false;
  dbMock.query.mockClear();
  dbMock.withClient.mockClear();
  lockMock.tryAcquireAdvisoryLockDetailed.mockReset();
  lockMock.tryAcquireAdvisoryLockDetailed.mockImplementation(async () => {
    lockMock.acquired += 1;
    return dbMock.state.locked
      ? { status: "acquired", session: { unlock: async () => undefined, end: async () => undefined } }
      : { status: "busy" };
  });
  imdbMock.resolveImdbId.mockReset();
  imdbMock.resolveImdbId.mockResolvedValue("tt1234567");
});

describe("lazy cache provider contracts", () => {
  it("stores the same Kinopoisk image object as pg_crawler", () => {
    expect(kinopoiskImages({
      posterUrl: "https://example.test/poster.jpg",
      posterUrlPreview: "https://example.test/preview.jpg",
      coverUrl: "https://example.test/cover.jpg",
      logoUrl: "https://example.test/logo.png",
    })).toEqual({
      poster: "https://example.test/poster.jpg",
      poster_preview: "https://example.test/preview.jpg",
      cover: "https://example.test/cover.jpg",
      logo: "https://example.test/logo.png",
    });
  });

  it("does not store invalid or placeholder Kinopoisk images", () => {
    expect(kinopoiskImages({
      posterUrl: "poster",
      posterUrlPreview: "https://example.test/no-poster.png",
      coverUrl: "",
      logoUrl: null,
    })).toEqual({ poster: null, poster_preview: null, cover: null, logo: null });
  });

  it("parses IntroDB milliseconds like pg_crawler", () => {
    const payload = { intro: [{ start_ms: 12_500, end_ms: 84_250 }] };
    expect(parseIntroDbSegment(payload, "intro")).toEqual([12.5, 84.25]);
  });

  it("distinguishes a missing IntroDB start from an explicit null start", () => {
    expect(parseIntroDbSegment({ credits: [{}] }, "credits")).toEqual([null, null]);
    expect(parseIntroDbSegment({ credits: [{ start_ms: null, end_ms: 90_000 }] }, "credits")).toEqual([0, 90]);
    expect(parseIntroDbSegment({ credits: [] }, "credits")).toEqual([null, null]);
  });

  it("identifies recent releases correctly", () => {
    const currentYear = new Date().getFullYear();
    expect(isRecentRelease(null, currentYear)).toBe(true);
    expect(isRecentRelease(null, currentYear + 1)).toBe(true);
    expect(isRecentRelease(null, currentYear - 2)).toBe(false);

    const tenDaysAgo = new Date(Date.now() - 10 * 86_400_000).toISOString().slice(0, 10);
    expect(isRecentRelease(tenDaysAgo, 2010)).toBe(true);

    const hundredDaysAgo = new Date(Date.now() - 100 * 86_400_000).toISOString().slice(0, 10);
    expect(isRecentRelease(hundredDaysAgo, 2010)).toBe(false);
  });

  it("applies negative cache TTL to not_found entries", () => {
    expect(shouldSkipIntroDb(null)).toBe(false);
    expect(shouldSkipIntroDb({ status: null, updatedAt: null })).toBe(false);
    expect(shouldSkipIntroDb({ status: "done", updatedAt: new Date() })).toBe(false);
    expect(shouldSkipIntroDb({ status: "ignored", updatedAt: new Date() })).toBe(true);
    expect(shouldSkipIntroDb({ status: "processing", updatedAt: new Date() })).toBe(true);

    const currentYear = new Date().getFullYear();

    // Recent release checked 1 hour ago -> should skip (cache hit, negative TTL active)
    const checkedOneHourAgo = new Date(Date.now() - 3_600_000);
    expect(shouldSkipIntroDb({
      status: "not_found",
      updatedAt: checkedOneHourAgo,
      year: currentYear,
    })).toBe(true);

    // Recent release checked 3 days ago (> 48h TTL) -> should NOT skip (retry!)
    const checkedThreeDaysAgo = new Date(Date.now() - 3 * 86_400_000);
    expect(shouldSkipIntroDb({
      status: "not_found",
      updatedAt: checkedThreeDaysAgo,
      year: currentYear,
    })).toBe(false);

    // Old release checked 10 days ago (< 30d TTL) -> should skip
    const checkedTenDaysAgo = new Date(Date.now() - 10 * 86_400_000);
    expect(shouldSkipIntroDb({
      status: "not_found",
      updatedAt: checkedTenDaysAgo,
      year: 2015,
      releaseDate: "2015-05-01",
    })).toBe(true);

    // Old release checked 35 days ago (> 30d TTL) -> should NOT skip (retry!)
    const checkedThirtyFiveDaysAgo = new Date(Date.now() - 35 * 86_400_000);
    expect(shouldSkipIntroDb({
      status: "not_found",
      updatedAt: checkedThirtyFiveDaysAgo,
      year: 2015,
      releaseDate: "2015-05-01",
    })).toBe(false);
  });

  it("parses and rotates multiple IntroDB API keys correctly", async () => {
    const { getIntroDbKeys, getAvailableIntroDbKey, markIntroDbKeyExhausted, resetIntroDbKeyCooldowns } = await import("../lib/lazy-cache");
    const prevKey = process.env.INTRODB_API_KEY;
    const prevKeys = process.env.INTRODB_API_KEYS;

    try {
      resetIntroDbKeyCooldowns();
      process.env.INTRODB_API_KEY = "user_1:key1";
      process.env.INTRODB_API_KEYS = "user_1:key1, user_2:key2, user_3:key3";

      const parsed = getIntroDbKeys();
      expect(parsed).toEqual(["user_1:key1", "user_2:key2", "user_3:key3"]);

      // Rotation round-robin (memory fallback when no database is configured)
      const k1 = await getAvailableIntroDbKey();
      expect(k1).toBe("user_1:key1");
      const k2 = await getAvailableIntroDbKey();
      expect(k2).toBe("user_2:key2");
      const k3 = await getAvailableIntroDbKey();
      expect(k3).toBe("user_3:key3");

      // Mark k1 exhausted -> next call should skip k1 and return k2
      await markIntroDbKeyExhausted("user_1:key1", 3600);
      const afterExhausted = await getAvailableIntroDbKey();
      expect(["user_2:key2", "user_3:key3"]).toContain(afterExhausted);

      // Mark all exhausted
      await markIntroDbKeyExhausted("user_2:key2", 3600);
      await markIntroDbKeyExhausted("user_3:key3", 3600);
      expect(await getAvailableIntroDbKey()).toBeNull();
    } finally {
      process.env.INTRODB_API_KEY = prevKey;
      process.env.INTRODB_API_KEYS = prevKeys;
      resetIntroDbKeyCooldowns();
    }
  });

  it("does not expose stale cuts when a provider reports not_found", () => {
    const [provider] = providerDataFromEntries({
      aniskip: {
        status: "not_found",
        markers: null,
        updatedAt: new Date(),
        cuts: [{
          durationMs: null,
          markers: {
            introStart: 80,
            introEnd: 170,
            recapStart: null,
            recapEnd: null,
            creditsStart: null,
            creditsEnd: null,
            previewStart: null,
            previewEnd: null,
          },
          variants: [],
          flags: emptySkipFlags(),
          confidence: null,
          sourceUpdatedAt: null,
          updatedAt: new Date(),
        }],
      },
    }, ["aniskip"]);

    expect(provider.markers).toBeNull();
    expect(provider.cuts).toEqual([]);
  });
});

describe("OMDb rate limit cooldown", () => {
  it("retries only after the 24 hour cooldown", () => {
    const now = Date.UTC(2026, 11, 2, 12, 0, 0);
    expect(omdbRateLimitExpired(new Date(now - 25 * 3_600_000).toISOString(), now)).toBe(true);
    expect(omdbRateLimitExpired(new Date(now - 1 * 3_600_000).toISOString(), now)).toBe(false);
    expect(omdbRateLimitExpired(null, now)).toBe(true);
    expect(omdbRateLimitExpired("not-a-date", now)).toBe(true);
  });

  it("uses the exact boundary and accepts Date values", () => {
    const now = Date.UTC(2026, 11, 2, 12, 0, 0);
    expect(omdbRateLimitExpired(new Date(now - 24 * 3_600_000), now)).toBe(true);
    expect(omdbRateLimitExpired(new Date(now - 24 * 3_600_000 + 1), now)).toBe(false);
    expect(omdbRateLimitExpired(new Date(now - 24 * 3_600_000 - 1), now)).toBe(true);
  });

  it("stamps the status and never treats rate_limited as terminal", () => {
    const source = readFileSync(new URL("../lib/lazy-cache.ts", import.meta.url), "utf8");
    expect(source).toContain("SET omdb_status='rate_limited', updated_at=NOW()");
    expect(omdbRateLimitExpired(new Date(Date.now() - 25 * 3_600_000))).toBe(true);
    expect(omdbRateLimitExpired(new Date())).toBe(false);
  });

  it("shares the daily OMDb budget with the updater", () => {
    const source = readFileSync(new URL("../lib/lazy-cache.ts", import.meta.url), "utf8");
    expect(source).toContain("OMDB_LAZY_DAILY_LIMIT");
    expect(source).toContain('reserveProviderRequest("omdb:lazy"');
    expect(source).toContain('markProviderKeyCooldown("omdb"');
  });
});

describe("local-first skip marker lookups", () => {
  let getOrFetchSkipMarkers: typeof import("../lib/lazy-cache").getOrFetchSkipMarkers;
  const envBefore = {
    resolver: process.env.ENABLE_IMDB_RESOLVER,
    lazyCache: process.env.LAZY_CACHE_ENABLED,
    introdbKey: process.env.INTRODB_API_KEY,
    introdbKeys: process.env.INTRODB_API_KEYS,
    skipdb: process.env.ENABLE_SKIPDB,
  };

  beforeAll(async () => {
    process.env.ENABLE_IMDB_RESOLVER = "true";
    process.env.LAZY_CACHE_ENABLED = "true";
    process.env.INTRODB_API_KEY = "";
    process.env.INTRODB_API_KEYS = "";
    delete process.env.ENABLE_SKIPDB;
    vi.resetModules();
    ({ getOrFetchSkipMarkers } = await import("../lib/lazy-cache"));
  });

  afterAll(() => {
    restoreEnv("ENABLE_IMDB_RESOLVER", envBefore.resolver);
    restoreEnv("LAZY_CACHE_ENABLED", envBefore.lazyCache);
    restoreEnv("INTRODB_API_KEY", envBefore.introdbKey);
    restoreEnv("INTRODB_API_KEYS", envBefore.introdbKeys);
    restoreEnv("ENABLE_SKIPDB", envBefore.skipdb);
  });

  it("returns a fresh cached result without resolving a missing IMDb id", async () => {
    dbMock.state.titleImdb = null;
    dbMock.state.skipTimestamp = skipTimestampRow();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    try {
      const result = await getOrFetchSkipMarkers({ tmdbId: 550, type: "movie" }, { mode: "auto" });

      expect(result.markers).toMatchObject({ introStart: 80, introEnd: 170, creditsStart: 1300, creditsEnd: 1400 });
      expect(result.providers.theintrodb).toBe("done");
      expect(imdbMock.resolveImdbId).not.toHaveBeenCalled();
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("resolves a missing IMDb id only when the local state needs a refresh", async () => {
    dbMock.state.titleImdb = null;
    dbMock.state.skipTimestamp = null;
    dbMock.state.locked = true;
    const fetchMock = vi.fn(async (_input?: RequestInfo | URL) => new Response("", { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      const result = await getOrFetchSkipMarkers({ tmdbId: 603, type: "movie" }, { mode: "auto" });

      expect(imdbMock.resolveImdbId).toHaveBeenCalledTimes(1);
      expect(imdbMock.resolveImdbId).toHaveBeenCalledWith(603, "movie");
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(String(fetchMock.mock.calls[0][0])).toContain("api.introdb.app");
      expect(result.providers.introdb_app).toBe("not_found");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps resolving for an explicit provider that requires IMDb", async () => {
    dbMock.state.titleImdb = null;
    dbMock.state.locked = true;
    const fetchMock = vi.fn(async (_input?: RequestInfo | URL) => new Response("", { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      await getOrFetchSkipMarkers({ tmdbId: 604, type: "movie" }, { mode: "explicit", providers: ["introdb_app"] });

      expect(imdbMock.resolveImdbId).toHaveBeenCalledWith(604, "movie");
      expect(String(fetchMock.mock.calls[0][0])).toContain("api.introdb.app");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("does not resolve IMDb for an explicit provider that does not need it", async () => {
    dbMock.state.titleImdb = null;
    dbMock.state.locked = true;
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    try {
      const result = await getOrFetchSkipMarkers({ tmdbId: 605, type: "movie" }, { mode: "explicit", providers: ["theintrodb"] });

      expect(imdbMock.resolveImdbId).not.toHaveBeenCalled();
      expect(fetchMock).not.toHaveBeenCalled();
      expect(result.providers.theintrodb).toBe("skipped");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("Kinopoisk image enrichment freshness", () => {
  let enrichTitleImages: typeof import("../lib/lazy-cache").enrichTitleImages;
  let kinopoiskDetailsAreRecent: typeof import("../lib/lazy-cache").kinopoiskDetailsAreRecent;
  const envBefore = {
    lazyCache: process.env.LAZY_CACHE_ENABLED,
    kpKey: process.env.KP_API_KEY,
  };

  beforeAll(async () => {
    process.env.LAZY_CACHE_ENABLED = "true";
    vi.resetModules();
    const lazyCache = await import("../lib/lazy-cache");
    enrichTitleImages = lazyCache.enrichTitleImages;
    kinopoiskDetailsAreRecent = lazyCache.kinopoiskDetailsAreRecent;
  });

  afterAll(() => {
    restoreEnv("LAZY_CACHE_ENABLED", envBefore.lazyCache);
    restoreEnv("KP_API_KEY", envBefore.kpKey);
  });

  function titleRow(overrides: Partial<TitleRow>): TitleRow {
    return {
      id: 550,
      media_type: "movie",
      mapping_status: null,
      kp_id: 345,
      kp_status: "done",
      kp_images: null,
      kp_details_checked_at: null,
      ...overrides,
    } as unknown as TitleRow;
  }

  it("returns a recent done card with no images without calling Kinopoisk", async () => {
    process.env.KP_API_KEY = "test-key";
    dbMock.state.locked = true;
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    try {
      const row = titleRow({ kp_details_checked_at: new Date().toISOString() });
      const result = await enrichTitleImages(row);

      expect(result).toBe(row);
      expect(dbMock.withClient).not.toHaveBeenCalled();
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("still tries Kinopoisk when kp_details_checked_at is old or missing", async () => {
    process.env.KP_API_KEY = "test-key";
    dbMock.state.locked = false;
    try {
      const old = titleRow({ kp_details_checked_at: new Date(Date.now() - 91 * 86_400_000).toISOString() });
      await enrichTitleImages(old);
      expect(lockMock.tryAcquireAdvisoryLockDetailed).toHaveBeenCalledTimes(1);
      expect(dbMock.withClient).not.toHaveBeenCalled();

      lockMock.tryAcquireAdvisoryLockDetailed.mockClear();
      const missing = titleRow({ kp_details_checked_at: null });
      await enrichTitleImages(missing);
      expect(lockMock.tryAcquireAdvisoryLockDetailed).toHaveBeenCalledTimes(1);
    } finally {
      delete process.env.KP_API_KEY;
    }
  });

  it("keeps terminal and in-flight statuses on their existing paths", async () => {
    process.env.KP_API_KEY = "test-key";
    dbMock.state.locked = false;
    try {
      lockMock.tryAcquireAdvisoryLockDetailed.mockClear();
      await enrichTitleImages(titleRow({ kp_status: "pending", kp_details_checked_at: new Date().toISOString() }));
      expect(lockMock.tryAcquireAdvisoryLockDetailed).toHaveBeenCalledTimes(1);

      for (const status of ["not_found", "ignored", "processing"]) {
        lockMock.tryAcquireAdvisoryLockDetailed.mockClear();
        const row = titleRow({ kp_status: status, kp_details_checked_at: new Date().toISOString() });
        expect(await enrichTitleImages(row)).toBe(row);
        expect(lockMock.tryAcquireAdvisoryLockDetailed).not.toHaveBeenCalled();
      }
    } finally {
      delete process.env.KP_API_KEY;
    }
  });

  it("uses a 90 day window for recent Kinopoisk details", () => {
    const now = Date.UTC(2026, 11, 10, 12, 0, 0);
    expect(kinopoiskDetailsAreRecent(new Date(now - 89 * 86_400_000).toISOString(), now)).toBe(true);
    expect(kinopoiskDetailsAreRecent(new Date(now - 91 * 86_400_000).toISOString(), now)).toBe(false);
    expect(kinopoiskDetailsAreRecent(new Date(now), now)).toBe(true);
    expect(kinopoiskDetailsAreRecent(null, now)).toBe(false);
    expect(kinopoiskDetailsAreRecent(undefined, now)).toBe(false);
    expect(kinopoiskDetailsAreRecent("not-a-date", now)).toBe(false);
  });
});

describe("IMDb resolver", () => {
  const envBefore = { tmdbKey: process.env.TMDB_API_KEY };

  beforeAll(() => {
    process.env.TMDB_API_KEY = "test-tmdb-key";
  });

  afterAll(() => {
    restoreEnv("TMDB_API_KEY", envBefore.tmdbKey);
  });

  function jsonResponse(data: unknown) {
    return new Response(JSON.stringify(data), { status: 200, headers: { "content-type": "application/json" } });
  }

  function imdbRow(overrides: FakeRow = {}): FakeRow {
    return {
      imdb_id: null,
      imdb_status: null,
      imdb_checked_at: null,
      release_date: "1999-10-15",
      year: 1999,
      status: "Released",
      ...overrides,
    };
  }

  async function resolveImdbId(tmdbId: number, mediaType: "movie" | "tv") {
    const actual = await vi.importActual<typeof import("../lib/imdb")>("../lib/imdb");
    return actual.resolveImdbId(tmdbId, mediaType);
  }

  it("shares one TMDB call between concurrent resolutions", async () => {
    dbMock.state.imdbRow = imdbRow();
    const fetchMock = vi.fn(async () => jsonResponse({ imdb_id: "tt0137523" }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      const results = await Promise.all([resolveImdbId(550, "movie"), resolveImdbId(550, "movie")]);

      expect(results).toEqual(["tt0137523", "tt0137523"]);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(dbMock.state.updates.at(-1)).toEqual([550, "movie", "tt0137523", "done"]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the 30 day negative cache for old titles", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ imdb_id: "tt0137523" }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      dbMock.state.imdbRow = imdbRow({
        imdb_status: "not_found",
        imdb_checked_at: new Date(Date.now() - 10 * 86_400_000),
      });
      expect(await resolveImdbId(551, "movie")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();

      dbMock.state.imdbRow = imdbRow({
        imdb_status: "not_found",
        imdb_checked_at: new Date(Date.now() - 31 * 86_400_000),
      });
      expect(await resolveImdbId(551, "movie")).toBe("tt0137523");
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the 7 day negative cache for recent releases", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ imdb_id: "tt0137523" }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      const recentYear = new Date().getFullYear();
      dbMock.state.imdbRow = imdbRow({
        imdb_status: "not_found",
        imdb_checked_at: new Date(Date.now() - 1 * 86_400_000),
        release_date: null,
        year: recentYear,
      });
      expect(await resolveImdbId(552, "movie")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();

      dbMock.state.imdbRow = imdbRow({
        imdb_status: "not_found",
        imdb_checked_at: new Date(Date.now() - 8 * 86_400_000),
        release_date: null,
        year: recentYear,
      });
      expect(await resolveImdbId(552, "movie")).toBe("tt0137523");
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the 10 minute transient failure cache", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ imdb_id: "tt0137523" }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      dbMock.state.imdbRow = imdbRow({
        imdb_status: "error",
        imdb_checked_at: new Date(Date.now() - 5 * 60_000),
      });
      expect(await resolveImdbId(553, "movie")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();

      dbMock.state.imdbRow = imdbRow({
        imdb_status: "error",
        imdb_checked_at: new Date(Date.now() - 11 * 60_000),
      });
      expect(await resolveImdbId(553, "movie")).toBe("tt0137523");
      expect(fetchMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("rejects a malformed TMDB IMDb id and records not_found", async () => {
    dbMock.state.imdbRow = imdbRow();
    const fetchMock = vi.fn(async () => jsonResponse({ imdb_id: "nm123" }));
    vi.stubGlobal("fetch", fetchMock);

    try {
      expect(await resolveImdbId(554, "movie")).toBeNull();
      expect(dbMock.state.updates.at(-1)).toEqual([554, "movie", null, "not_found"]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("bounds the request-path TMDB wait at 3 seconds", () => {
    const source = readFileSync(new URL("../lib/imdb.ts", import.meta.url), "utf8");
    expect(source).toContain("const TMDB_TIMEOUT_MS = 3_000;");
    expect(source).toContain("AbortSignal.timeout(TMDB_TIMEOUT_MS)");
    expect(source).toContain("inFlightResolutions");
    expect(source).not.toContain("8_000");
  });
});
