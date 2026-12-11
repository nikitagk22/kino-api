import { describe, expect, it } from "vitest";
import {
  decodeRecommendationCache,
  encodeRecommendationCache,
  isLegacyRecommendationCache,
  mergeCachedRecommendationResources,
} from "../lib/recommendation-cache";

describe("recommendation cache codec", () => {
  it("round-trips ordered movie and tv recommendations", () => {
    const payload = encodeRecommendationCache([
      { id: 550, type: "movie", score: 11.8341 },
      { id: 1399, type: "tv", score: 7.5 },
    ]);

    expect(payload).toEqual({ v: 1, r: [550, 0, 11.8341, 1399, 1, 7.5] });
    expect(decodeRecommendationCache(payload)).toEqual([
      { id: 550, type: "movie", score: 11.8341 },
      { id: 1399, type: "tv", score: 7.5 },
    ]);
  });

  it("rounds scores to four decimals", () => {
    const payload = encodeRecommendationCache([{ id: 1, type: "movie", score: 1.23456 }]);

    expect(payload.r).toEqual([1, 0, 1.2346]);
    expect(decodeRecommendationCache(payload)).toEqual([{ id: 1, type: "movie", score: 1.2346 }]);
  });

  it("supports an empty cache", () => {
    expect(encodeRecommendationCache([])).toEqual({ v: 1, r: [] });
    expect(decodeRecommendationCache({ v: 1, r: [] })).toEqual([]);
  });

  it("rejects payloads with an unknown format or invalid triples", () => {
    expect(decodeRecommendationCache(null)).toBeNull();
    expect(decodeRecommendationCache({ v: 2, r: [] })).toBeNull();
    expect(decodeRecommendationCache({ v: 1, r: [1, 0] })).toBeNull();
    expect(decodeRecommendationCache({ v: 1, r: [0, 0, 1] })).toBeNull();
    expect(decodeRecommendationCache({ v: 1, r: [1, 2, 1] })).toBeNull();
    expect(decodeRecommendationCache({ v: 1, r: [1, 0, "1"] })).toBeNull();
    expect(decodeRecommendationCache({ v: 1, r: [1, 0, Number.NaN] })).toBeNull();
  });

  it("rejects invalid values when encoding", () => {
    expect(() => encodeRecommendationCache([{ id: 0, type: "movie", score: 1 }])).toThrow();
    expect(() => encodeRecommendationCache([{ id: 1, type: "anime" as never, score: 1 }])).toThrow();
    expect(() => encodeRecommendationCache([{ id: 1, type: "movie", score: Number.NaN }])).toThrow();
  });

  it("distinguishes legacy full-card payloads from compact ones", () => {
    expect(isLegacyRecommendationCache({ data: [], meta: { count: 0 } })).toBe(true);
    expect(isLegacyRecommendationCache({ v: 1, r: [] })).toBe(false);
    expect(isLegacyRecommendationCache([])).toBe(false);
    expect(isLegacyRecommendationCache(null)).toBe(false);
  });
});

describe("mergeCachedRecommendationResources", () => {
  it("preserves cached order, attaches scores and skips missing titles", () => {
    const resources = new Map<string, { title: string }>([
      ["550:movie", { title: "Fight Club" }],
      ["1399:tv", { title: "Game of Thrones" }],
    ]);

    expect(mergeCachedRecommendationResources([
      { id: 1399, type: "tv", score: 9.1 },
      { id: 404, type: "movie", score: 8.2 },
      { id: 550, type: "movie", score: 7.3 },
    ], resources)).toEqual([
      { title: "Game of Thrones", recommendationScore: 9.1 },
      { title: "Fight Club", recommendationScore: 7.3 },
    ]);
  });
});
