import { describe, expect, it } from "vitest";
import { extractKeyPrefix, normalizeEndpoint } from "../lib/metrics";

describe("metrics endpoint normalization", () => {
  it("normalizes title endpoints", () => {
    expect(normalizeEndpoint(["titles", "search"])).toBe("/api/v1/titles/search");
    expect(normalizeEndpoint(["titles", "batch"])).toBe("/api/v1/titles/batch");
    expect(normalizeEndpoint(["titles", "by", "imdb", "tt0137523"])).toBe("/api/v1/titles/by/imdb");
    expect(normalizeEndpoint(["titles", "by", "tmdb", "550", "similar"])).toBe("/api/v1/titles/similar");
    expect(normalizeEndpoint(["titles", "by", "tmdb", "550", "credits"])).toBe("/api/v1/titles/credits");
    expect(normalizeEndpoint(["titles"])).toBe("/api/v1/titles");
  });

  it("normalizes tv and anime endpoints", () => {
    expect(normalizeEndpoint(["tv", "by", "imdb", "tt0944947", "seasons", "1", "episodes"])).toBe("/api/v1/tv/episodes");
    expect(normalizeEndpoint(["anime", "mappings", "by", "tmdb", "123542"])).toBe("/api/v1/anime/mappings");
    expect(normalizeEndpoint(["anime", "mappings", "by", "tmdb", "123542", "episodes"])).toBe("/api/v1/anime/episodes");
  });

  it("normalizes catalog, search and stats", () => {
    expect(normalizeEndpoint(["catalog", "genres"])).toBe("/api/v1/catalog");
    expect(normalizeEndpoint(["search", "suggest"])).toBe("/api/v1/search/suggest");
    expect(normalizeEndpoint(["search"])).toBe("/api/v1/search");
    expect(normalizeEndpoint(["stats"])).toBe("/api/v1/stats");
    expect(normalizeEndpoint(["changes"])).toBe("/api/v1/changes");
    expect(normalizeEndpoint([])).toBe("/api/v1");
  });
});

describe("metrics key prefix extraction", () => {
  it("extracts kino_live prefix", () => {
    expect(extractKeyPrefix("kino_live_Xr2y6Wlq_AbCdEf1234567890")).toBe("kino_live_Xr2y6Wlq");
    expect(extractKeyPrefix("kino_live_E4E0qH3N1OsU_yEa35n3sAyX")).toBe("kino_live_E4E0qH3N");
    expect(extractKeyPrefix("KinoAPIabcdefghijklmnopqrstuvwxyz")).toBe("KinoAPIabcdefghijk");
  });

  it("falls back to system or anonymous", () => {
    expect(extractKeyPrefix("")).toBe("anonymous");
    expect(extractKeyPrefix(null)).toBe("anonymous");
    expect(extractKeyPrefix(undefined)).toBe("anonymous");
    expect(extractKeyPrefix("my-custom-sync-key")).toBe("system");
  });
});
