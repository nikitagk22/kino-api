import { describe, expect, it } from "vitest";
import { countryCodeForName, genreNamesForDb, hasCyrillic, isKnownGenre, localizeCountry, localizeCountryCode, localizeGenre, localeKey, normalizeLocale, parseAcceptLanguage } from "../lib/localization";
import { titleResource, type TitleRow } from "../lib/types";

const EN = { requested: "en", language: "en" as const };
const RU = { requested: "ru", language: "ru" as const };

function row(overrides: Partial<TitleRow> = {}): TitleRow {
  return {
    id: 1,
    media_type: "tv",
    title_ru: "Русское название",
    title_en: "English Title",
    original_title: "Original Title",
    overview_ru: "Русское описание",
    overview_en: "English overview",
    tagline_ru: "Русский слоган",
    tagline_en: "English tagline",
    short_description_ru: "Короткое описание",
    year: 2021,
    release_date: "2021-01-01",
    runtime: 60,
    genres_ru: "драма, комедия",
    countries_ru: "США, Китай",
    country_codes: null,
    age_rating: "18+",
    rating_tmdb: 8,
    votes_tmdb: 100,
    rating_kp: 7,
    votes_kp: 100,
    rating_imdb: 8,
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
    budget: null,
    revenue: null,
    popularity: 10,
    voiceovers: [],
    trailer_key_ru: "ru-trailer",
    trailer_key_en: "en-trailer",
    kp_id: null,
    kp_year: null,
    kp_release_date: null,
    kp_status: null,
    mapping_status: null,
    mapping_conflict: null,
    imdb_id: null,
    status: "Returning Series",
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

describe("parseAcceptLanguage", () => {
  it("prefers the first supported weighted language", () => {
    expect(parseAcceptLanguage("ru-RU,ru;q=0.9,en;q=0.8")).toEqual(RU);
    expect(parseAcceptLanguage("en-US,en;q=0.9,ru;q=0.8")).toEqual(EN);
  });

  it("falls back to English for an unsupported language and normalizes the locale", () => {
    expect(parseAcceptLanguage("fr-FR,fr;q=0.9,en;q=0.8")).toEqual({
      requested: "en",
      language: "en",
    });
    expect(parseAcceptLanguage("de-DE", "fr")).toEqual({ requested: "en", language: "en" });
  });

  it("bounds cache keys for 100 arbitrary Accept-Language headers", () => {
    const languages = ["fr", "de", "es", "ja", "zh", "pt", "it", "ko", "ar", "tr"];
    const keys = new Set<string>();
    for (let index = 0; index < 100; index += 1) {
      const language = languages[index % languages.length];
      const header = `${language}-${index};q=0.9,en;q=0.5`;
      keys.add(localeKey(parseAcceptLanguage(header)));
    }
    expect(keys.size).toBeLessThanOrEqual(2);
    expect(keys.has("en:en")).toBe(true);
    expect(localeKey(null)).toBe("multi");
    expect(localeKey(normalizeLocale({ requested: "xx", language: "ru" }))).toBe("ru:ru");
    expect(localeKey({ requested: "constructor", language: "en" })).toBe("en:en");
  });

  it("keeps the legacy both-language mode for missing or wildcard headers", () => {
    expect(parseAcceptLanguage(null)).toBeNull();
    expect(parseAcceptLanguage("*")).toBeNull();
  });

  it("supports an explicit lang override", () => {
    expect(parseAcceptLanguage("en-US", "ru")).toEqual(RU);
  });
});

describe("localization dictionaries", () => {
  it("translates genres and leaves Russian untouched for Russian", () => {
    expect(localizeGenre("драма", EN)).toBe("Drama");
    expect(localizeGenre("Реалити-шоу", EN)).toBe("Reality");
    expect(localizeGenre("драма", RU)).toBe("драма");
    expect(localizeGenre("unknown genre", EN)).toBe("unknown genre");
  });

  it("translates common countries and keeps unknown values", () => {
    expect(localizeCountry("США", EN)).toBe("United States of America");
    expect(localizeCountry("Китай", EN)).toBe("China");
    expect(localizeCountry("Россия", EN)).toBe("Russia");
    expect(localizeCountry("США", RU)).toBe("США");
    expect(localizeCountry("Неизвестная страна", EN)).toBe("Неизвестная страна");
  });

  it("normalizes legacy English country names for Russian", () => {
    expect(localizeCountry("Czechoslovakia", RU)).toBe("Чехословакия");
    expect(localizeCountry("Malaysia", RU)).toBe("Малайзия");
    expect(localizeCountry("Latvia", RU)).toBe("Латвия");
    expect(localizeCountry("Czechoslovakia", EN)).toBe("Czechoslovakia");
  });

  it("uses ISO country codes instead of legacy names", () => {
    expect(localizeCountryCode("US", EN)).toBe("United States of America");
    expect(localizeCountryCode("US", RU)).toBe("США");
    expect(localizeCountryCode("KR", RU)).toBe("Южная Корея");
    expect(localizeCountryCode("CS", RU)).toBe("Чехословакия");
    expect(localizeCountryCode("DD", RU)).toBe("Германия (ГДР)");
    expect(localizeCountryCode("XK", EN)).toBe("Kosovo");
    expect(localizeCountryCode("ZZ", EN)).toBe("ZZ");
  });

  it("maps localized country names back to ISO codes for filters", () => {
    expect(countryCodeForName("Гуам", RU)).toBe("GU");
    expect(countryCodeForName("Guam", EN)).toBe("GU");
    expect(countryCodeForName("Чехословакия", RU)).toBe("CS");
    expect(countryCodeForName("United States of America", EN)).toBe("US");
    expect(countryCodeForName("US", RU)).toBe("US");
    expect(countryCodeForName("jp", EN)).toBe("JP");
    expect(countryCodeForName("ZZ", RU)).toBeNull();
    expect(countryCodeForName("Неизвестная страна", RU)).toBeNull();
  });

  it("recognizes only known genres for list filters", () => {
    expect(isKnownGenre("драма")).toBe(true);
    expect(isKnownGenre("Drama")).toBe(true);
    expect(isKnownGenre("Reality")).toBe(true);
    expect(isKnownGenre("unknown genre")).toBe(false);
    expect(isKnownGenre("constructor")).toBe(false);
    expect(isKnownGenre("__proto__")).toBe(false);
    expect(isKnownGenre("")).toBe(false);
  });

  it("maps localized genre names back to database values for filters", () => {
    expect(genreNamesForDb("Drama")).toEqual(["драма"]);
    expect(genreNamesForDb("Драма")).toEqual(["драма"]);
    expect(genreNamesForDb("Action & Adventure")).toEqual(["боевик и приключения"]);
    expect(genreNamesForDb("Reality").sort()).toEqual(["реалити-шоу", "реальное тв"].sort());
    expect(genreNamesForDb("Неизвестный жанр")).toEqual(["неизвестный жанр"]);
  });
});

describe("titleResource localization", () => {
  it("does not expose an English fallback as title.ru in legacy mode", () => {
    const resource = titleResource(row({ title_ru: "English Title", overview_ru: "English overview" })) as any;
    expect(resource.title.ru).toBeUndefined();
    expect(resource.title.en).toBe("English Title");
    expect(resource.description.ru).toBeUndefined();
    expect(resource.description.en).toBe("English overview");
  });

  it("exposes Kinopoisk year and date separately from TMDB", () => {
    const resource = titleResource(row({
      year: 2016,
      release_date: "2016-05-16",
      kp_year: 2015,
      kp_release_date: "2015-03-16",
    })) as any;
    expect(resource.release).toMatchObject({
      year: 2016,
      date: "2016-05-16",
      yearKinopoisk: 2015,
      dateKinopoisk: "2015-03-16",
    });
  });

  it("exposes a primary rating with TMDB, IMDb and Kinopoisk fallbacks", () => {
    const imdb = titleResource(row({
      rating_tmdb: null,
      votes_tmdb: null,
      rating_imdb: 7.5,
      votes_imdb: 50,
      rating_kp: 8.2,
      votes_kp: 200,
      kp_id: 14420707,
      mapping_status: "verified",
    })) as any;
    expect(imdb.ratings.primary).toEqual({ source: "imdb", value: 7.5, votes: 50 });

    const tmdb = titleResource(row({
      rating_tmdb: 7.9,
      votes_tmdb: 10,
      rating_imdb: 7.5,
      votes_imdb: 50,
      kp_id: 14420707,
      mapping_status: "verified",
    })) as any;
    expect(tmdb.ratings.primary).toEqual({ source: "tmdb", value: 7.9, votes: 10 });

    const kp = titleResource(row({
      rating_tmdb: null,
      votes_tmdb: null,
      rating_imdb: null,
      votes_imdb: null,
      rating_kp: 8.2,
      votes_kp: 200,
      kp_id: 14420707,
      mapping_status: "verified",
    })) as any;
    expect(kp.ratings.primary).toEqual({ source: "kinopoisk", value: 8.2, votes: 200 });
  });

  it("falls back to Shikimori/MyAnimeList and hides unverified Kinopoisk", () => {
    const shikimori = titleResource(row({
      rating_tmdb: null, votes_tmdb: null,
      rating_imdb: null, votes_imdb: null,
      rating_kp: null, votes_kp: null, kp_id: null,
      rating_shikimori: 8.1, rating_mal: null,
    })) as any;
    expect(shikimori.ratings.primary).toEqual({ source: "shikimori", value: 8.1, votes: null });

    const mal = titleResource(row({
      rating_tmdb: null, votes_tmdb: null,
      rating_imdb: null, votes_imdb: null,
      rating_kp: null, votes_kp: null, kp_id: null,
      rating_shikimori: null, rating_mal: 7.6,
    })) as any;
    expect(mal.ratings.primary).toEqual({ source: "myanimelist", value: 7.6, votes: null });

    const none = titleResource(row({
      rating_tmdb: null, votes_tmdb: null,
      rating_imdb: null, votes_imdb: null,
      rating_kp: null, votes_kp: null, kp_id: null,
      rating_shikimori: null, rating_mal: null,
    })) as any;
    expect(none.ratings.primary).toBeNull();

    const unverified = titleResource(row({
      rating_tmdb: null, votes_tmdb: null,
      rating_imdb: null, votes_imdb: null,
      rating_kp: 8.2, votes_kp: 200, kp_id: 14420707,
      rating_shikimori: null, rating_mal: null,
      mapping_status: "conflict",
    })) as any;
    expect(unverified.ratings.primary).toBeNull();
    expect(unverified.ratings.kinopoisk).toBeNull();
  });

  it("exposes full TMDB poster URLs in multiple sizes", () => {
    const resource = titleResource(row({ tmdb_poster_path: "/poster.jpg" })) as any;
    expect(resource.images.poster).toBe("/poster.jpg");
    expect(resource.images.posterW342).toBe("https://image.tmdb.org/t/p/w342/poster.jpg");
    expect(resource.images.posterOriginal).toBe("https://image.tmdb.org/t/p/original/poster.jpg");
  });

  it("rebuilds poster variants when the database stores a full TMDB URL", () => {
    const resource = titleResource(row({
      tmdb_poster_path: "https://image.tmdb.org/t/p/original/poster.jpg",
    })) as any;
    expect(resource.images.poster).toBe("https://image.tmdb.org/t/p/original/poster.jpg");
    expect(resource.images.posterW342).toBe("https://image.tmdb.org/t/p/w342/poster.jpg");
    expect(resource.images.posterOriginal).toBe("https://image.tmdb.org/t/p/original/poster.jpg");
  });

  it("returns null TMDB poster variants when no TMDB poster exists", () => {
    const resource = titleResource(row({
      tmdb_poster_path: null,
      apbugall_poster_path: "/fallback.jpg",
    })) as any;
    expect(resource.images.poster).toBe("/fallback.jpg");
    expect(resource.images.posterW342).toBeNull();
    expect(resource.images.posterOriginal).toBeNull();
  });

  it("keeps Kinopoisk stills in a separate images.stills section", () => {
    const still = {
      url: "https://example.test/still.jpg",
      previewUrl: "https://example.test/still-300.jpg",
    };
    const resource = titleResource(row({
      kp_id: 301,
      mapping_status: "verified",
      kp_images: { poster: "https://example.test/kp-poster.jpg" },
      kp_stills: [still],
      tmdb_posters: ["/tmdb-poster.jpg"],
    })) as any;
    expect(resource.images.stills).toEqual([still]);
    expect(resource.images.posters).toEqual(["/tmdb-poster.jpg"]);
    expect(resource.images.kinopoisk).toEqual({ poster: "https://example.test/kp-poster.jpg" });
    expect(resource.images.poster).toBe("https://example.test/kp-poster.jpg");
    expect(resource.images.poster).not.toBe(still.url);
  });

  it("deduplicates CDN variants and caps stills at twenty", () => {
    const stills = Array.from({ length: 25 }, (_, index) => ({
      url: index === 1
        ? "https://avatars.example/get-kinopoisk-image/1600647/frame-0/300x"
        : `https://cdn.example/get-kinopoisk-image/1600647/frame-${index}/orig`,
      previewUrl: null,
    }));
    const resource = titleResource(row({ kp_stills: stills })) as any;
    expect(resource.images.stills).toHaveLength(20);
    expect(resource.images.stills[0].url).toContain("/frame-0/");
    expect(resource.images.stills[1].url).toContain("/frame-2/");
  });

  it("falls back to a Kinopoisk poster when TMDB has none", () => {
    const resource = titleResource(row({
      kp_id: 14420707,
      mapping_status: "verified",
      tmdb_poster_path: null,
      apbugall_poster_path: null,
      kp_images: {
        poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/14420707.jpg",
        cover: "https://example.test/cover.jpg",
      },
    })) as any;
    expect(resource.images.poster).toBe("https://kinopoiskapiunofficial.tech/images/posters/kp/14420707.jpg");
    expect(resource.images.cover).toBe("https://example.test/cover.jpg");
  });

  it("does not expose a malformed IMDb id", () => {
    const resource = titleResource(row({ imdb_id: "Apollyon" })) as any;
    expect(resource.id.imdb).toBeNull();
  });

  it("omits zero-value and zero-vote ratings", () => {
    const resource = titleResource(row({
      rating_tmdb: 0,
      votes_tmdb: 0,
      rating_kp: 7.5,
      votes_kp: 0,
      rating_imdb: 8.1,
      votes_imdb: 0,
    })) as any;
    expect(resource.ratings.tmdb).toBeNull();
    expect(resource.ratings.kinopoisk).toBeNull();
    expect(resource.ratings.imdb).toBeNull();
  });

  it("prefers ISO country codes over legacy country names", () => {
    const resource = titleResource(row({
      countries_ru: "Czechoslovakia, США",
      country_codes: ["CS", "US"],
    }), new Set(), RU) as any;
    expect(resource.countries).toEqual(["Чехословакия", "США"]);
  });

  it("preserves a legacy Latin alternative title that differs from English/original", () => {
    const resource = titleResource(row({
      title_ru: "1+1",
      title_en: "The Intouchables",
      original_title: "Intouchables",
    })) as any;
    expect(resource.title.ru).toBe("1+1");
    expect(resource.title.en).toBe("The Intouchables");
  });

  it("hides a non-Latin alternative title", () => {
    const resource = titleResource(row({
      title_ru: "哆啦A梦",
      title_en: "Doraemon",
      original_title: "ドラえもん",
    })) as any;
    expect(resource.title.ru).toBeUndefined();
    expect(resource.title.en).toBe("Doraemon");
  });

  it("does not label an original-language title as English", () => {
    const resource = titleResource(row({
      title_ru: "Всё, что считается",
      title_en: "",
      original_title: "Alles was zählt",
    }), new Set(), EN) as any;
    expect(resource.title).toEqual({ ru: "Всё, что считается", original: "Alles was zählt" });
    expect(resource.language).toMatchObject({ requested: "en", title: "ru", fallback: true });
  });

  it("does not label an original-language title as English in legacy mode", () => {
    const resource = titleResource(row({
      title_ru: "Всё, что считается",
      title_en: "",
      original_title: "Alles was zählt",
    })) as any;
    expect(resource.title).toEqual({ ru: "Всё, что считается", original: "Alles was zählt" });
  });

  it("does not mark a response as fallback only because the trailer is Russian", () => {
    const resource = titleResource(row({
      trailer_key_ru: "ru-trailer",
      trailer_key_en: "",
    }), new Set(), EN) as any;
    expect(resource.trailers).toEqual({ ru: "ru-trailer" });
    expect(resource.language).toMatchObject({
      requested: "en",
      title: "en",
      description: "en",
      tagline: "en",
      trailers: "ru",
      fallback: false,
    });
  });

  it("does not label a Russian fallback as English", () => {
    const resource = titleResource(row({
      title_en: "Русское название",
      overview_en: "Русское описание",
      tagline_en: "Русский слоган",
    }), new Set(), EN) as any;
    expect(resource.title).toEqual({ ru: "Русское название", original: "Original Title" });
    expect(resource.description).toEqual({ ru: "Русское описание", short: "Короткое описание" });
    expect(resource.tagline).toEqual({ ru: "Русский слоган" });
    expect(resource.language).toMatchObject({
      requested: "en",
      title: "ru",
      description: "ru",
      tagline: "ru",
      fallback: true,
    });
  });

  it("omits empty tagline and short fields", () => {
    const resource = titleResource(row({
      tagline_ru: "",
      tagline_en: "",
      short_description_ru: "",
      overview_ru: "",
      overview_en: "English overview",
    })) as any;
    expect(resource.tagline).toBeUndefined();
    expect(resource.description.short).toBeUndefined();
  });

  it("returns one language branch and fallback metadata", () => {
    const resource = titleResource(row({ overview_ru: "" }), new Set(), RU) as any;
    expect(resource.title).toEqual({ ru: "Русское название", original: "Original Title" });
    expect(resource.description).toEqual({ en: "English overview" });
    expect(resource.language).toMatchObject({
      requested: "ru",
      title: "ru",
      description: "en",
      fallback: true,
    });
    expect(resource.genres).toEqual(["драма", "комедия"]);
  });

  it("localizes genres and countries for English", () => {
    const resource = titleResource(row(), new Set(), EN) as any;
    expect(resource.title.en).toBe("English Title");
    expect(resource.title.ru).toBeUndefined();
    expect(resource.genres).toEqual(["Drama", "Comedy"]);
    expect(resource.countries).toEqual(["United States of America", "China"]);
    expect(resource.language).toMatchObject({ requested: "en", title: "en", fallback: false });
  });

  it("detects Cyrillic text", () => {
    expect(hasCyrillic("Русский")).toBe(true);
    expect(hasCyrillic("English")).toBe(false);
  });
});
