import { describe, expect, it } from "vitest";
import { parseView, projectPayload, viewKindForPath } from "../lib/resource-views";

const title = {
  id: { tmdb: 603, kinopoisk: 301, imdb: "tt0133093", shikimori: null, myAnimeList: null },
  type: "movie",
  title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" },
  description: { ru: "Описание", en: "Overview", short: "Коротко" },
  tagline: { ru: "Слоган" },
  release: { year: 1999, date: "1999-03-31", status: "Released", runtimeMinutes: 136, ageRating: "18+" },
  genres: ["фантастика"],
  countries: ["США"],
  ratings: {
    primary: { source: "tmdb", value: 8.2, votes: 100 },
    tmdb: { value: 8.2, votes: 100 },
    kinopoisk: { value: 8.5, votes: 200 },
    imdb: { value: 8.7, votes: 300 },
    shikimori: null,
    myAnimeList: null,
    omdb: [{ Source: "Rotten Tomatoes", Value: "83%" }],
  },
  images: {
    poster: "https://example.test/poster-original.jpg",
    posterW342: "https://example.test/poster-342.jpg",
    backdrop: "https://example.test/backdrop.jpg",
    cover: null,
    logo: null,
    posters: ["https://example.test/gallery.jpg"],
    backdrops: [],
    kinopoisk: { poster: "kp.jpg" },
    stills: [{ url: "https://example.test/still.jpg", previewUrl: null }],
  },
  language: { requested: "ru", title: "ru" },
  voiceovers: ["Дубляж"],
  anime: null,
  updatedAt: "2026-01-01T00:00:00.000Z",
};

describe("compact views", () => {
  it("parses only full and compact", () => {
    expect(parseView(null)).toBe("full");
    expect(parseView("FULL")).toBe("full");
    expect(parseView(" compact ")).toBe("compact");
    for (const value of ["short", "1", "true", "yes", "other"]) {
      expect(parseView(value)).toBe("invalid");
    }
    expect(parseView("")).toBe("full");
  });

  it("supports only the documented paths", () => {
    expect(viewKindForPath(["titles"])).toBe("title-list");
    expect(viewKindForPath(["titles", "batch"])).toBeNull();
    expect(viewKindForPath(["tv", "by", "tmdb", "1399", "seasons", "1", "episodes"])).toBe("episodes");
    expect(viewKindForPath(["tv", "by", "tmdb", "1399", "seasons", "1", "skip-markers"])).toBe("season-markers");
    expect(viewKindForPath(["tv", "by", "tmdb", "1399", "seasons", "1", "episodes", "1", "skip-markers"])).toBe("markers");
    expect(viewKindForPath(["collections", "top250-movies"])).toBe("collection");
  });

  it("creates a compact title card and keeps primary ratings", () => {
    const result = projectPayload({ data: [title], meta: { count: 1 } }, "title-list");
    expect(result.meta.view).toBe("compact");
    expect(result.data[0].title).toEqual(title.title);
    expect(result.data[0].genres).toEqual(["фантастика"]);
    expect(result.data[0].countries).toEqual(["США"]);
    expect(result.data[0].images).toEqual({ poster: title.images.posterW342 });
    expect(result.data[0].ratings.primary).toEqual(title.ratings.primary);
    expect(result.data[0].description).toBeUndefined();
    expect(result.data[0].images.stills).toBeUndefined();
    expect(result.data[0].ratings.imdb).toBeUndefined();
    expect(result.data[0].id).toEqual({ tmdb: 603, kinopoisk: 301, imdb: "tt0133093" });
  });

  it("keeps description and native ratings on the detail card", () => {
    const result = projectPayload({ data: title, meta: { included: [] } }, "title-detail").data;
    expect(result.description).toEqual(title.description);
    expect(result.ratings.imdb).toEqual(title.ratings.imdb);
    expect(result.ratings.omdb).toBeUndefined();
    expect(result.images.stills).toBeUndefined();
    expect(result.images.posterW342).toBe(title.images.posterW342);
    expect(result.voiceovers).toBeUndefined();
    expect(result.language).toBeUndefined();
  });

  it("drops overview fields from seasons and keeps mapping core", () => {
    const payload = {
      data: [{
        season_number: 1, name_ru: "Сезон", name_en: "Season",
        overview_ru: "Длинно", overview_en: "Long", episode_count: 4,
        air_date: "2024-01-01", poster_path: null, kinopoisk_id: 1, myanimelist_id: null,
        anime_mappings: [{ mal_id: 1, episode_offset: 0, scene_names: { season: ["x"] } }],
      }],
      meta: { count: 1 },
    };
    const result = projectPayload(payload, "seasons");
    expect(result.data[0].overview_ru).toBeUndefined();
    expect(result.data[0].anime_mappings[0].scene_names).toBeUndefined();
    expect(result.data[0].anime_mappings[0].mal_id).toBe(1);
    expect(result.meta.view).toBe("compact");
  });

  it("drops provider diagnostics but keeps marker data and meta", () => {
    const payload = {
      data: { introStart: 10, introEnd: 20 },
      providerData: [{ provider: "x" }],
      variants: [{ segment: "intro" }],
      meta: { found: true, status: "found", sources: { intro: "x" } },
    };
    const result = projectPayload(payload, "markers");
    expect(result.data).toEqual(payload.data);
    expect(result.meta).toEqual({ ...payload.meta, view: "compact" });
    expect(result.providerData).toBeUndefined();
    expect(result.variants).toBeUndefined();
  });

  it("keeps only compact fields in season markers", () => {
    const payload = {
      data: [{ episodeNumber: 1, data: { introStart: 1 }, providerData: [{}], variants: [], meta: { found: true } }],
      meta: { count: 1, requested: 1 },
    };
    const result = projectPayload(payload, "season-markers");
    expect(result.data[0]).toEqual({ episodeNumber: 1, data: { introStart: 1 }, meta: { found: true } });
    expect(result.meta).toEqual({ count: 1, requested: 1, view: "compact" });
  });
});
