import { describe, expect, it } from "vitest";
import { titleResource, type TitleRow } from "../lib/types";

function row(overrides: Partial<TitleRow> = {}): TitleRow {
  return {
    id: 603,
    media_type: "movie",
    title_ru: "Матрица",
    title_en: "The Matrix",
    original_title: "The Matrix",
    overview_ru: "Описание",
    overview_en: "Overview",
    tagline_ru: null,
    tagline_en: null,
    short_description_ru: null,
    year: 1999,
    release_date: "1999-03-31",
    runtime: 136,
    genres_ru: "фантастика",
    countries_ru: "США",
    country_codes: ["US"],
    age_rating: "18+",
    rating_tmdb: 8.2,
    votes_tmdb: 100,
    rating_kp: null,
    votes_kp: null,
    rating_imdb: null,
    votes_imdb: null,
    tmdb_poster_path: "/poster.jpg",
    tmdb_backdrop_path: "/backdrop.jpg",
    apbugall_poster_path: null,
    cover_url: null,
    logo_url: null,
    tmdb_posters: [],
    tmdb_backdrops: [],
    kp_images: null,
    kp_stills: null,
    budget: null,
    revenue: null,
    popularity: 100,
    voiceovers: null,
    trailer_key_ru: null,
    trailer_key_en: null,
    kp_id: null,
    kp_year: null,
    kp_release_date: null,
    kp_status: null,
    mapping_status: "verified",
    mapping_conflict: null,
    imdb_id: "tt0133093",
    status: "Released",
    updated_at: "2026-12-19T00:00:00.000Z",
    shikimori_id: null,
    myanimelist_id: null,
    rating_shikimori: null,
    rating_mal: null,
    anime_genres_ru: null,
    anime_studios: null,
    omdb_ratings: null,
    omdb_status: null,
    original_language: "en",
    ...overrides,
  } as TitleRow;
}

describe("external IDs and localized TMDB artwork", () => {
  it("exposes verified tdvb/tvmaze ids without changing legacy id shape when absent", () => {
    const plain = titleResource(row()) as any;
    expect(plain.id).toEqual({
      tmdb: 603, kinopoisk: null, imdb: "tt0133093", shikimori: null, myAnimeList: null,
    });
    const withIds = titleResource(row({
      tvdb_id: "2344" as unknown as number,
      tvmaze_id: 123,
    })) as any;
    expect(withIds.id).toMatchObject({ tvdb: 2344, tvmaze: 123 });
  });

  it("selects localized artwork by locale, then English, original language, neutral, any and votes", () => {
    const artwork = {
      posters: [
        { url: "https://image.tmdb.org/t/p/original/neutral.jpg", language: null, votes: 8 },
        { url: "https://image.tmdb.org/t/p/original/en-low.jpg", language: "en", votes: 5 },
        { url: "https://image.tmdb.org/t/p/original/en-high.jpg", language: "en", votes: 9 },
        { url: "https://image.tmdb.org/t/p/original/fr.jpg", language: "fr", votes: 10 },
      ],
      backdrops: [{ url: "https://image.tmdb.org/t/p/original/backdrop-en.jpg", language: "en", votes: 7 }],
      logos: [{ url: "https://image.tmdb.org/t/p/original/logo-en.png", language: "en", votes: 6 }],
    };
    const ru = titleResource(row({ tmdb_artwork: artwork }), new Set(), { requested: "ru", language: "ru" }) as any;
    expect(ru.images.poster).toBe("https://image.tmdb.org/t/p/original/en-high.jpg");
    expect(ru.images.posterW342).toBe("https://image.tmdb.org/t/p/w342/en-high.jpg");
    expect(ru.images.posterW600).toBe("https://image.tmdb.org/t/p/w600_and_h900_bestv2/en-high.jpg");
    expect(ru.images.backdrop).toBe("https://image.tmdb.org/t/p/original/backdrop-en.jpg");
    expect(ru.images.backdropW1280).toBe("https://image.tmdb.org/t/p/w1280/backdrop-en.jpg");
    expect(ru.images.tmdbLogo).toBe("https://image.tmdb.org/t/p/original/logo-en.png");
    expect(ru.images.tmdbLogoW500).toBe("https://image.tmdb.org/t/p/w500/logo-en.png");

    const ruWithRussian = titleResource(row({
      tmdb_artwork: {
        ...artwork,
        posters: [{ url: "https://image.tmdb.org/t/p/original/ru.jpg", language: "ru", votes: 4 }, ...artwork.posters],
      },
    }), new Set(), { requested: "ru", language: "ru" }) as any;
    expect(ruWithRussian.images.poster).toBe("https://image.tmdb.org/t/p/original/ru.jpg");

    const noMatch = titleResource(row({
      original_language: "ja",
      tmdb_artwork: { posters: [{ url: "https://image.tmdb.org/t/p/original/neutral.jpg", language: null, votes: 8 }] },
    }), new Set(), { requested: "ru", language: "ru" }) as any;
    expect(noMatch.images.poster).toBe("https://image.tmdb.org/t/p/original/neutral.jpg");
  });

  it("falls back to the legacy poster when localized artwork is absent", () => {
    const resource = titleResource(row(), new Set(), { requested: "en", language: "en" }) as any;
    expect(resource.images.poster).toBe("/poster.jpg");
    expect(resource.images.posterW342).toBe("https://image.tmdb.org/t/p/w342/poster.jpg");
    expect(resource.images.tmdbLogo).toBeNull();
    expect(resource.images.tmdbLogoW500).toBeNull();
  });
});

import { GET as getOpenApi } from "../app/openapi.json/route";

describe("OpenAPI external identifiers and artwork", () => {
  it("documents tvdb and tvmaze sources and the new artwork fields", async () => {
    const document = await getOpenApi().json();
    const byId = document.paths["/api/v1/titles/by/{source}/{id}"].get;
    const source = byId.parameters.find((item: { name: string }) => item.name === "source");
    expect(source.schema.enum).toEqual(["tmdb", "kinopoisk", "imdb", "shikimori", "myanimelist", "tvdb", "tvmaze", "anidb", "anilist"]);
    const content = byId.responses["200"].content["application/json"];
    const example = content.examples ? content.examples.default.value.data : content.example.data;
    expect(example.id.tvdb).toBe(247);
    expect(example.images.posterW600).toContain("/w600_and_h900_bestv2/");
    expect(example.images).toHaveProperty("backdropW1280");
    expect(example.images).toHaveProperty("tmdbLogo");
    expect(example.images).toHaveProperty("tmdbLogoW500");
    const batch = document.paths["/api/v1/titles/batch"].post.requestBody.content["application/json"].schema;
    expect(batch.properties.items.items.properties.source.enum).toContain("tvmaze");
  });
});
