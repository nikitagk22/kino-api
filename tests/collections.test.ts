import { describe, expect, it } from "vitest";
import { applyExternalCollectionIds, applyLocalCollectionIds, collectionCard, collectionPayloadMeta, resolveCollection } from "../lib/collections";

describe("Kinopoisk collections", () => {
  it("accepts the documented aliases and rejects unknown ones", () => {
    expect(resolveCollection("top250-movies")).toEqual({ alias: "top250-movies", type: "TOP_250_MOVIES" });
    expect(resolveCollection("top250-tv")).toEqual({ alias: "top250-tv", type: "TOP_250_TV_SHOWS" });
    expect(resolveCollection("popular-movies")).toEqual({ alias: "popular-movies", type: "TOP_POPULAR_MOVIES" });
    expect(resolveCollection("popular-tv")).toEqual({ alias: "popular-tv", type: "POPULAR_SERIES" });
    expect(resolveCollection("popular")).toEqual({ alias: "popular", type: "TOP_POPULAR_ALL" });
    expect(resolveCollection("unknown")).toBeNull();
    expect(resolveCollection("constructor")).toBeNull();
    expect(resolveCollection("__proto__")).toBeNull();
    expect(resolveCollection("toString")).toBeNull();
  });

  it("turns a Kinopoisk collection item into a compact card", () => {
    expect(collectionCard({
      kinopoiskId: 301,
      imdbId: "tt0133093",
      nameRu: "Матрица",
      nameEn: "The Matrix",
      nameOriginal: "The Matrix",
      year: 1999,
      type: "FILM",
      ratingKinopoisk: 8.5,
      ratingImdb: 8.7,
      posterUrl: "https://example.test/poster.jpg",
      description: "Описание",
    })).toEqual({
      id: { kinopoisk: 301, imdb: "tt0133093", tmdb: null },
      type: "movie",
      title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" },
      year: 1999,
      ratings: { kinopoisk: 8.5, imdb: 8.7 },
      poster: "https://example.test/poster.jpg",
      description: "Описание",
    });
  });

  it("maps TV types and skips items without a Kinopoisk id", () => {
    expect(collectionCard({ kinopoiskId: 1, type: "TV_SERIES", nameRu: "Сериал" })?.type).toBe("tv");
    expect(collectionCard({ kinopoiskId: 1, type: "MINI_SERIES", nameRu: "Мини-сериал" })?.type).toBe("tv");
    expect(collectionCard({ kinopoiskId: 1, type: "UNKNOWN", nameRu: "Неизвестно" })).toBeNull();
    expect(collectionCard({ type: "FILM", nameRu: "Без id" })).toBeNull();
  });

  it("prefers the canonical local IMDb id over Kinopoisk's wrong id", () => {
    const item = collectionCard({
      kinopoiskId: 725190,
      imdbId: "tt2654430",
      nameRu: "Одержимость",
      nameOriginal: "Whiplash",
      year: 2013,
      type: "FILM",
    });
    expect(item).not.toBeNull();
    applyLocalCollectionIds(item!, { id: 244786, imdb_id: "tt2582802" });
    expect(item!.id).toEqual({ kinopoisk: 725190, imdb: "tt2582802", tmdb: 244786 });
  });

  it("hides an unverified external IMDb id", () => {
    const item = collectionCard({
      kinopoiskId: 725190,
      imdbId: "tt2654430",
      nameRu: "Одержимость",
      nameOriginal: "Whiplash",
      year: 2013,
      type: "FILM",
    });
    expect(item).not.toBeNull();
    applyExternalCollectionIds(item!, { imdb_id: null, tmdb_id: null, status: "invalid" });
    expect(item!.id.imdb).toBeNull();
    applyExternalCollectionIds(item!, { imdb_id: "tt2582802", tmdb_id: 244786, status: "verified" });
    expect(item!.id).toEqual({ kinopoisk: 725190, imdb: "tt2582802", tmdb: 244786 });
  });

  it("marks a stored collection page with its fetch time and stale flag", () => {
    const payload = {
      data: [{ id: { kinopoisk: 301 } }],
      meta: { collection: "top250-movies", page: 1, count: 1 },
    };
    expect(collectionPayloadMeta(payload, "2026-12-04T07:29:18.000Z", false)).toEqual({
      data: payload.data,
      meta: {
        collection: "top250-movies",
        page: 1,
        count: 1,
        fetchedAt: "2026-12-04T07:29:18.000Z",
      },
    });
    expect(collectionPayloadMeta(payload, new Date("2026-12-04T07:29:18.000Z"), true).meta).toMatchObject({
      fetchedAt: "2026-12-04T07:29:18.000Z",
      stale: true,
    });
  });
});
