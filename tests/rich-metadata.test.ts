import { describe, expect, it } from "vitest";
import {
  boxOfficeForTitle,
  boxOfficeSummary,
  attachLocalRelationIds,
  capActorCredits,
  cleanFactText,
  dedupeVideos,
  filterRelations,
  kpStaffPosterUrl,
  MAX_ACTOR_CREDITS,
  mergeStaffAndCredits,
  parseKpPerson,
  personResource,
  premieresForTitle,
  relationCounts,
  richMetadataForTitle,
  type KpRelation,
  type RichMetadataRow,
} from "../lib/rich-metadata";
import { titleResource, type TitleRow } from "../lib/types";

const relations: KpRelation[] = [
  { kinopoiskId: 1, nameRu: "Сиквел", nameEn: "Sequel", nameOriginal: "Sequel", posterUrl: null, posterUrlPreview: null, relationType: "SEQUEL" },
  { kinopoiskId: 2, nameRu: "Похожий", nameEn: "Similar", nameOriginal: "Similar", posterUrl: null, posterUrlPreview: null, relationType: "SIMILAR" },
  { kinopoiskId: 3, nameRu: "Ещё сиквел", nameEn: "Sequel 2", nameOriginal: "Sequel 2", posterUrl: null, posterUrlPreview: null, relationType: "SEQUEL" },
];

function rich(overrides: Partial<RichMetadataRow> = {}): RichMetadataRow {
  return {
    item_id: 1,
    media_type: "movie",
    kp_id: 447301,
    facts: [{ text: "Факт", type: "FACT", spoiler: false }],
    awards: [{ name: "Оскар", nominationName: "Лучший фильм", year: 2011, win: true, imageUrl: null, persons: [] }],
    box_office: [{ type: "BUDGET", amount: 160000000, currencyCode: "USD", name: "US Dollar", symbol: "$" }],
    distributions: [],
    relations,
    videos: [{ url: "https://widgets.kinopoisk.ru/discovery/trailer/1", name: "Трейлер", site: "KINOPOISK_WIDGET" }],
    staff: [{ staffId: 37859, nameRu: "Леонардо ДиКаприо", nameEn: "Leonardo DiCaprio", description: "Cobb", posterUrl: null, professionText: "Актеры", professionKey: "ACTOR" }],
    staff_total: 118,
    updated_at: "2026-12-05T00:00:00.000Z",
    ...overrides,
  };
}

const row = {
  budget: "160000000",
  revenue: "839030630",
  kp_premiere_world: "2010-07-08",
  kp_premiere_ru: "2010-07-22",
  kp_premiere_digital: "2020-08-13",
  kp_premiere_dvd: "2010-12-07",
  kp_premiere_bluray: "2010-12-07",
  kp_distributors: [{ name: "Юниверсал Пикчерс Рус", role: "DVD" }],
  tmdb_release_dates: null,
} as unknown as TitleRow;

describe("rich Kinopoisk metadata", () => {
  it("strips tags and decodes common entities from facts", () => {
    expect(cleanFactText("<a href=\"/name/1/\">Леонардо</a> сказал &laquo;да&raquo; &amp; ушёл.")).toBe(
      "Леонардо сказал «да» & ушёл.",
    );
    expect(cleanFactText("<a href=\"/name/1/\">Гордон-Левитт</a>.")).toBe("Гордон-Левитт.");
  });

  it("counts and filters relations by type", () => {
    expect(relationCounts(relations)).toEqual({ SEQUEL: 2, SIMILAR: 1 });
    expect(filterRelations(relations, "sequel", 10).map((item) => item.kinopoiskId)).toEqual([1, 3]);
    expect(filterRelations(relations, null, 2)).toHaveLength(2);
  });

  it("returns premiere dates and distributors", () => {
    expect(premieresForTitle(row)).toMatchObject({
      world: "2010-07-08",
      russia: "2010-07-22",
      digital: "2020-08-13",
      dvd: "2010-12-07",
      bluray: "2010-12-07",
    });
    expect(premieresForTitle(row).distributors).toEqual([{ name: "Юниверсал Пикчерс Рус", role: "DVD" }]);
  });

  it("falls back to TMDB release dates only when Kinopoisk has none", () => {
    const tmdbRow = {
      ...row,
      kp_premiere_world: null,
      kp_premiere_ru: null,
      kp_premiere_digital: null,
      kp_premiere_dvd: null,
      kp_premiere_bluray: null,
      kp_distributors: [],
      tmdb_release_dates: {
        world: "1999-09-10",
        theatrical: "1999-10-15",
        russia: "1999-11-25",
        digital: "2000-06-01",
        physical: "2000-05-23",
      },
    } as unknown as TitleRow;
    const premieres = premieresForTitle(tmdbRow);
    expect(premieres).toMatchObject({
      world: "1999-09-10",
      russia: "1999-11-25",
      digital: "2000-06-01",
      physical: "2000-05-23",
      dvd: null,
      bluray: null,
      sources: { world: "tmdb", russia: "tmdb", digital: "tmdb", physical: "tmdb" },
    });
    expect(premieres.tmdb).toMatchObject({ theatrical: "1999-10-15", physical: "2000-05-23" });
  });

  it("keeps Kinopoisk values when TMDB also has dates", () => {
    const mixed = {
      ...row,
      tmdb_release_dates: { world: "2000-01-01", russia: "2000-01-02", digital: "2000-01-03" },
    } as unknown as TitleRow;
    expect(premieresForTitle(mixed)).toMatchObject({
      world: "2010-07-08",
      russia: "2010-07-22",
      digital: "2020-08-13",
      sources: { world: "kinopoisk", russia: "kinopoisk", digital: "kinopoisk" },
    });
  });

  it("hides Kinopoisk premieres for conflict mappings but keeps TMDB", () => {
    const conflict = {
      ...row,
      mapping_status: "conflict",
      tmdb_release_dates: { world: "2010-07-08", digital: "2020-08-13" },
    } as unknown as TitleRow;
    const premieres = premieresForTitle(conflict);
    expect(premieres).toMatchObject({
      world: "2010-07-08",
      digital: "2020-08-13",
      dvd: null,
      bluray: null,
      distributors: [],
      sources: { world: "tmdb", digital: "tmdb", dvd: null },
    });
  });

  it("adds canonical TMDB and IMDb ids to relations", () => {
    const relation = {
      kinopoiskId: 301,
      nameRu: "Матрица",
      nameEn: "The Matrix",
      nameOriginal: "The Matrix",
      posterUrl: null,
      posterUrlPreview: null,
      relationType: "SEQUEL",
    };
    const enriched = attachLocalRelationIds(
      [relation],
      new Map([[301, { id: 603, imdb_id: "tt0133093" }]]),
    );
    expect(enriched[0]).toMatchObject({ tmdbId: 603, imdbId: "tt0133093" });
    expect(enriched[0].kinopoiskId).toBe(301);
  });

  it("hides the generic KP trailer when TMDB already has a trailer", () => {
    const videos = [
      { url: "https://widgets.kinopoisk.ru/discovery/trailer/1", name: "Трейлер", site: "KINOPOISK_WIDGET" },
      { url: "https://widgets.kinopoisk.ru/discovery/trailer/2", name: "Трейлер №2", site: "KINOPOISK_WIDGET" },
      { url: "https://widgets.kinopoisk.ru/discovery/trailer/3", name: "Французский трейлер", site: "KINOPOISK_WIDGET" },
    ];
    expect(dedupeVideos(videos, true).map((video) => video.name)).toEqual(["Трейлер №2", "Французский трейлер"]);
    expect(dedupeVideos(videos, false)).toHaveLength(3);
  });

  it("summarises box office", () => {
    expect(boxOfficeSummary(rich().box_office)).toMatchObject({
      budget: 160000000,
      revenue: null,
      currency: "USD",
    });
  });

  it("synthesises TMDB budget and revenue when Kinopoisk box office is empty", () => {
    const fallback = boxOfficeForTitle(
      { budget: "26289250", revenue: "0" } as TitleRow,
      null,
    );
    expect(fallback).toMatchObject({ budget: 26289250, revenue: null, currency: "USD", source: "tmdb" });
    expect(fallback.items).toEqual([
      { type: "BUDGET", amount: 26289250, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "tmdb" },
    ]);
    expect(boxOfficeForTitle({ budget: "0", revenue: "0" } as TitleRow, null)).toMatchObject({
      budget: null,
      revenue: null,
      currency: null,
      items: [],
      source: null,
    });
  });

  it("merges Kinopoisk staff with TMDB credits without mixing ids", () => {
    const merged = mergeStaffAndCredits(rich().staff, [
      { id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: null, birth_date: null, profession: "actor", character_ru: null, character_en: "Tyler Durden", order_index: 1 },
      { id: 37859, name_ru: "Леонардо ДиКаприо", name_en: "Leonardo DiCaprio", profile_path: null, birth_date: null, profession: "actor", character_ru: null, character_en: "Cobb", order_index: 0 },
    ]);
    expect(merged).toHaveLength(2);
    expect(merged[0]).toMatchObject({ staffId: 37859, source: "kinopoisk" });
    expect(merged[0].posterUrl).toBe("https://st.kp.yandex.net/images/actor_iphone/iphone360_37859.jpg");
    expect(merged[1]).toMatchObject({ staffId: null, tmdbId: 287, source: "tmdb", professionKey: "ACTOR" });
  });

  it("derives Kinopoisk staff poster urls", () => {
    expect(kpStaffPosterUrl(37859)).toBe("https://st.kp.yandex.net/images/actor_iphone/iphone360_37859.jpg");
    expect(kpStaffPosterUrl(null)).toBeNull();
  });

  it("adds TMDB actors to include=staff and keeps the KP total", () => {
    const result = richMetadataForTitle(row, rich(), new Set(["staff"]), [
      { id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: null, birth_date: null, profession: "actor", character_ru: null, character_en: "Tyler Durden", order_index: 1 },
    ]);
    expect((result.staff as unknown[]).length).toBe(2);
    expect(result.staffTotal).toBe(119);
  });

  it("normalises zero economics to null", () => {
    const zeroRow = { ...row, budget: "0", revenue: "0" } as unknown as TitleRow;
    const result = richMetadataForTitle(zeroRow, null, new Set(["economics"]));
    expect(result.economics).toMatchObject({ budget: null, revenue: null, boxOffice: [] });
  });

  it("adds only requested include blocks", () => {
    const factsOnly = richMetadataForTitle(row, rich(), new Set(["facts"]));
    expect(factsOnly).toEqual({ facts: [{ text: "Факт", type: "FACT", spoiler: false }] });
    expect(factsOnly).not.toHaveProperty("awards");

    const all = richMetadataForTitle(row, rich(), new Set(["facts", "awards", "economics", "premieres", "relations", "videos", "staff"]));
    expect(all.economics).toMatchObject({ budget: "160000000", revenue: "839030630" });
    expect((all.economics as { boxOffice: unknown[] }).boxOffice).toHaveLength(1);
    expect(all.relationCounts).toEqual({ SEQUEL: 2, SIMILAR: 1 });
    expect(all.staffTotal).toBe(118);
  });

  it("returns empty rich blocks when the row is not enriched yet", () => {
    const result = richMetadataForTitle(row, null, new Set(["facts", "awards", "relations", "videos", "staff"]));
    expect(result.facts).toEqual([]);
    expect(result.awards).toEqual([]);
    expect(result.relations).toEqual([]);
    expect(result.relationCounts).toEqual({});
    expect(result.videos).toEqual([]);
    expect(result.staff).toEqual([]);
    expect(result.staffTotal).toBe(0);
  });

  it("exposes MPAA, IMAX/3D and Kinopoisk critics in the title resource", () => {
    const resource = titleResource({
      id: 27205,
      media_type: "movie",
      title_ru: "Начало",
      title_en: "Inception",
      original_title: "Inception",
      overview_ru: "Описание",
      overview_en: null,
      tagline_ru: null,
      tagline_en: null,
      short_description_ru: null,
      year: 2010,
      release_date: "2010-07-22",
      runtime: 148,
      genres_ru: "фантастика",
      countries_ru: "США",
      country_codes: null,
      age_rating: "18+",
      rating_tmdb: 8.3,
      votes_tmdb: 40000,
      rating_kp: 8.7,
      votes_kp: 100,
      rating_imdb: 8.8,
      votes_imdb: 100,
      tmdb_poster_path: null,
      tmdb_backdrop_path: null,
      apbugall_poster_path: null,
      cover_url: null,
      logo_url: null,
      tmdb_posters: null,
      tmdb_backdrops: null,
      kp_images: null,
      kp_stills: null,
      budget: "160000000",
      revenue: "839030630",
      popularity: 1,
      voiceovers: [],
      trailer_key_ru: null,
      trailer_key_en: null,
      kp_id: 447301,
      kp_year: 2010,
      kp_release_date: "2010-07-22",
      kp_status: "done",
      mapping_status: "verified",
      mapping_conflict: null,
      imdb_id: "tt1375666",
      status: null,
      updated_at: "2026-12-05T00:00:00.000Z",
      shikimori_id: null,
      myanimelist_id: null,
      rating_shikimori: null,
      rating_mal: null,
      anime_genres_ru: null,
      anime_studios: null,
      omdb_ratings: null,
      omdb_status: null,
      rating_mpaa: "PG-13",
      kp_age_rating: "18+",
      has_imax: true,
      has_3d: false,
      start_year: 2010,
      end_year: 2010,
      completed: true,
      reviews_count: 1692,
      rating_good_review: 85,
      rating_good_review_votes: 1344,
      rating_rf_critics: 81,
      votes_rf_critics: 21,
    }, new Set(["economics"])) as any;
    expect(resource.release).toMatchObject({
      mpaa: "PG-13",
      ageRatingKinopoisk: "18+",
      hasImax: true,
      has3D: false,
      completed: true,
    });
    expect(resource.ratings.rfCritics).toEqual({ value: 8.1, votes: 21 });
    expect(resource.ratings.goodReview).toEqual({ value: 85, votes: 1344, scale: 100 });
    expect(resource.ratings.reviewsCount).toBe(1692);
  });

  it("parses a Kinopoisk person profile and its filmography", () => {
    const person = parseKpPerson({
      personId: 37859,
      nameRu: "Леонардо ДиКаприо",
      nameEn: "Leonardo DiCaprio",
      sex: "Мужской",
      growth: 183,
      birthday: "1974-11-11T00:00:00Z",
      age: 51,
      birthplace: "Лос-Анджелес, США",
      spouses: [{ personId: 1, name: "Кэмерон Диаз", children: 2 }],
      hasAwards: 5,
      profession: "Актер, Продюсер",
      facts: ["<b>Факт</b>"],
      films: [{ filmId: 447301, nameRu: "Начало", nameEn: "Inception", year: 2010, rating: 8.7, professionKey: "ACTOR" }],
    });
    expect(person).toMatchObject({
      kp_person_id: 37859,
      name_ru: "Леонардо ДиКаприо",
      name_en: "Leonardo DiCaprio",
      growth: 183,
      birthday: "1974-11-11",
      has_awards: 5,
    });
    expect(person?.facts).toEqual(["Факт"]);
    expect(person?.films[0]).toMatchObject({ filmId: 447301, nameRu: "Начало", year: 2010 });
    const resource = personResource(person!);
    expect(resource.id.kinopoisk).toBe(37859);
    expect(resource.name).toEqual({ ru: "Леонардо ДиКаприо", en: "Leonardo DiCaprio" });
  });

  it("rejects a person payload without a Kinopoisk id", () => {
    expect(parseKpPerson({ nameRu: "Без ID" })).toBeNull();
    expect(parseKpPerson(null)).toBeNull();
  });

  it("caps merged staff to 40 actors but keeps crew", () => {
    const actors = Array.from({ length: 50 }, (_, index) => ({
      staffId: index + 1,
      tmdbId: null,
      nameRu: `Актер ${index + 1}`,
      nameEn: null,
      description: null,
      posterUrl: null,
      professionText: "Актеры",
      professionKey: "ACTOR",
      source: "kinopoisk" as const,
    }));
    const director = {
      staffId: 9001,
      tmdbId: null,
      nameRu: "Режиссер",
      nameEn: null,
      description: null,
      posterUrl: null,
      professionText: "Режиссеры",
      professionKey: "DIRECTOR",
      source: "kinopoisk" as const,
    };
    const capped = capActorCredits([...actors, director]);
    expect(MAX_ACTOR_CREDITS).toBe(40);
    expect(capped.filter((person) => person.professionKey === "ACTOR")).toHaveLength(40);
    expect(capped.some((person) => person.professionKey === "DIRECTOR")).toBe(true);
  });
});
