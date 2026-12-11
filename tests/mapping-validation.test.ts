import { describe, expect, it } from "vitest";
import { titleResource, type TitleRow } from "../lib/types";

function row(overrides: Partial<TitleRow>): TitleRow {
  return {
    id: 557,
    media_type: "movie",
    title_ru: "Человек-паук",
    title_en: "Spider-Man",
    original_title: "Spider-Man",
    overview_ru: null,
    overview_en: null,
    tagline_ru: null,
    tagline_en: null,
    short_description_ru: null,
    year: 2002,
    release_date: "2002-05-01",
    runtime: 121,
    genres_ru: null,
    countries_ru: null,
    country_codes: null,
    age_rating: null,
    rating_tmdb: 7.4,
    votes_tmdb: 1000,
    rating_kp: 7.8,
    votes_kp: 1000,
    rating_imdb: 7.4,
    votes_imdb: 1000,
    tmdb_poster_path: null,
    tmdb_backdrop_path: null,
    apbugall_poster_path: null,
    cover_url: "https://kp.example/cover.jpg",
    logo_url: null,
    tmdb_posters: [],
    tmdb_backdrops: [],
    kp_images: { poster: "https://kp.example/poster.jpg" },
    kp_stills: null,
    budget: null,
    revenue: null,
    popularity: 10,
    voiceovers: [],
    trailer_key_ru: null,
    trailer_key_en: null,
    kp_id: 397463,
    kp_year: null,
    kp_release_date: null,
    kp_status: "done",
    mapping_status: "conflict",
    mapping_conflict: "imdb_mismatch",
    imdb_id: "tt0145487",
    status: "Released",
    updated_at: "2026-11-08T00:00:00.000Z",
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

describe("titleResource mapping integrity", () => {
  it("hides a rejected Kinopoisk mapping", () => {
    const resource = titleResource(row({ mapping_status: "conflict" }));
    expect(resource.id.kinopoisk).toBeNull();
    expect(resource.ratings.kinopoisk).toBeNull();
    expect(resource.images.kinopoisk).toEqual({});
    expect(resource.images.cover).toBeNull();
  });

  it("hides stale Kinopoisk ratings when the id is missing", () => {
    const resource = titleResource(row({
      kp_id: null,
      kp_status: "pending",
      mapping_status: null,
      rating_kp: 7.5,
      votes_kp: 0,
      cover_url: "https://kp.example/cover.jpg",
    }));
    expect(resource.ratings.kinopoisk).toBeNull();
    expect(resource.images.cover).toBeNull();
    expect(resource.images.kinopoisk).toEqual({});
  });

  it("hides a pending/unverified Kinopoisk mapping", () => {
    const resource = titleResource(row({ mapping_status: "unverified" }));
    expect(resource.id.kinopoisk).toBeNull();
    expect(resource.ratings.kinopoisk).toBeNull();
  });

  it("keeps a verified Kinopoisk mapping", () => {
    const resource = titleResource(row({ mapping_status: "verified" }));
    expect(resource.id.kinopoisk).toBe(397463);
    expect(resource.ratings.kinopoisk).toEqual({ value: 7.8, votes: 1000 });
    expect(resource.images.kinopoisk).toEqual({ poster: "https://kp.example/poster.jpg" });
  });

  it("keeps legacy rows without mapping_status visible", () => {
    const resource = titleResource(row({ mapping_status: null }));
    expect(resource.id.kinopoisk).toBe(397463);
  });

  it("exposes Alloha-only Kinopoisk ids >= 15M", () => {
    const resource = titleResource(row({ kp_id: 15_000_000, mapping_status: "verified" }));
    expect(resource.id.kinopoisk).toBe(15_000_000);
    // Stored KP fields keep working for the internal card.
    expect(resource.ratings.kinopoisk).toEqual({ value: 7.8, votes: 1000 });
    expect(resource.images.kinopoisk).toEqual({ poster: "https://kp.example/poster.jpg" });
  });

  it("keeps valid Kinopoisk ids on KP-only negative technical cards", () => {
    const resource = titleResource(row({ id: -12345, kp_id: 447301, mapping_status: "verified" }));
    expect(resource.id).toMatchObject({ tmdb: null, kinopoisk: 447301 });
    expect(resource.ratings.kinopoisk).toEqual({ value: 7.8, votes: 1000 });
    expect(resource.images.cover).toBe("https://kp.example/cover.jpg");
  });
});
