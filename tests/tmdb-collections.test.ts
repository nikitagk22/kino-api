import { describe, expect, it } from "vitest";
import {
  TMDB_LISTS,
  buildTmdbCollectionPayload,
  mergeTmdbCard,
  parseTmdbCollectionId,
  validDate,
  resolveTmdbList,
  tmdbCollectionAlias,
  tmdbCollectionCard,
  tmdbImageUrl,
  tmdbListCard,
} from "../lib/tmdb-collections";
import { viewKindForPath } from "../lib/resource-views";

describe("TMDB collections", () => {
  it("resolves supported named lists and rejects unknown ones", () => {
    expect(Object.keys(TMDB_LISTS)).toEqual(expect.arrayContaining([
      "trending-all-day",
      "popular-movies",
      "upcoming-movies",
      "on-the-air-tv",
    ]));
    expect(resolveTmdbList("popular-movies")).toEqual({
      alias: "popular-movies",
      path: "movie/popular",
      defaultType: "movie",
    });
    expect(resolveTmdbList("trending-all-day")?.defaultType).toBe("all");
    expect(resolveTmdbList("unknown-list")).toBeNull();
    expect(resolveTmdbList("constructor")).toBeNull();
    expect(resolveTmdbList("__proto__")).toBeNull();
    expect(resolveTmdbList("toString")).toBeNull();
  });

  it("parses numeric collection ids and builds aliases", () => {
    expect(parseTmdbCollectionId("10")).toBe(10);
    expect(parseTmdbCollectionId("0")).toBeNull();
    expect(parseTmdbCollectionId("popular-movies")).toBeNull();
    expect(tmdbCollectionAlias(10)).toBe("tmdb-collection-10");
  });

  it("maps TMDB list items and franchise parts into cards", () => {
    expect(tmdbListCard({
      id: 603,
      media_type: "movie",
      title: "Матрица",
      original_title: "The Matrix",
      release_date: "1999-03-31",
      vote_average: 8.2,
      poster_path: "/poster.jpg",
      overview: "Neo",
    }, "movie", "https://img.test/t/p")).toMatchObject({
      id: { tmdb: 603, imdb: null, kinopoisk: null },
      type: "movie",
      title: { ru: "Матрица", original: "The Matrix" },
      year: 1999,
      releaseDate: "1999-03-31",
      ratings: { tmdb: 8.2, imdb: null, kinopoisk: null },
      poster: "https://img.test/t/p/poster.jpg",
      description: "Neo",
    });
    expect(tmdbListCard({ id: 1, name: "Show", first_air_date: "2024-01-01" }, "tv")).toMatchObject({
      type: "tv",
      title: { en: "Show", original: "Show" },
      year: 2024,
    });
    expect(tmdbCollectionCard({ id: 1, title: "Part", release_date: "2000-01-01" })).toBeTruthy();
    expect(tmdbImageUrl("/x.jpg", "https://img.test/orig/")).toBe("https://img.test/orig/x.jpg");
  });

  it("rejects rolled-over calendar dates", () => {
    expect(validDate("2024-02-29")).toBe("2024-02-29");
    expect(validDate("2026-02-31")).toBeNull();
    expect(validDate("2025-02-29")).toBeNull();
    expect(validDate("2026-13-01")).toBeNull();
    expect(validDate("2026-04-31")).toBeNull();
    expect(validDate("2026-01-00")).toBeNull();
    expect(validDate("not-a-date")).toBeNull();
    const card = tmdbListCard({
      id: 1,
      media_type: "movie",
      title: "Bad date",
      release_date: "2026-02-31",
    }, "movie");
    expect(card?.releaseDate).toBeNull();
    expect(card?.year).toBeNull();
  });

  it("builds an ordered, deduplicated collection payload", () => {
    const built = buildTmdbCollectionPayload({
      id: 10,
      name: "The Matrix Collection",
      overview: "Franchise",
      poster_path: "/collection.jpg",
      parts: [
        { id: 603, title: "Матрица", original_title: "The Matrix", release_date: "1999-03-31" },
        { id: 603, title: "Duplicate" },
        { id: 604, title: "The Matrix Reloaded", original_title: "The Matrix Reloaded" },
      ],
    });
    expect(built).not.toBeNull();
    expect(built!.data.map((card) => card.id.tmdb)).toEqual([603, 604]);
    expect(built!.meta).toMatchObject({
      collection: "tmdb-collection-10",
      collectionId: 10,
      source: "tmdb",
      name: "The Matrix Collection",
      count: 2,
      total: 2,
      totalPages: 1,
    });
  });

  it("overlays canonical local ids, titles and ratings without losing fallbacks", () => {
    const card = tmdbListCard({
      id: 603,
      title: "The Matrix",
      original_title: "The Matrix",
      release_date: "1999-03-31",
      vote_average: 8.0,
    }, "movie")!;
    const merged = mergeTmdbCard(card, {
      kinopoisk: 301,
      imdb: "tt0133093",
      title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" },
      description: "Описание",
      year: 1999,
      releaseDate: "1999-03-31",
      ratings: { tmdb: 8.2, imdb: 8.7, kinopoisk: 8.5 },
      poster: "https://local/poster.jpg",
      backdrop: null,
    });
    expect(merged.id).toEqual({ tmdb: 603, kinopoisk: 301, imdb: "tt0133093" });
    expect(merged.title.ru).toBe("Матрица");
    expect(merged.ratings).toEqual({ tmdb: 8.2, imdb: 8.7, kinopoisk: 8.5 });
    expect(merged.poster).toBe("https://local/poster.jpg");
    expect(merged.description).toBe("Описание");
  });

  it("classifies TMDB collection routes as collection views", () => {
    expect(viewKindForPath(["collections", "tmdb", "603"])).toBe("collection");
    expect(viewKindForPath(["collections", "kinopoisk", "301"])).toBe("collection");
    expect(viewKindForPath(["collections", "tmdb", "lists", "popular-movies"])).toBe("collection");
    expect(viewKindForPath(["collections", "top250-movies"])).toBe("collection");
  });
});
