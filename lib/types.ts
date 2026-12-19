import { hasCyrillic, localizeCountry, localizeCountryCode, localizeGenre, type RequestLocale, type Locale } from "./localization";

export type MediaType = "movie" | "tv";

export interface TitleRow {
  id: number;
  media_type: MediaType;
  title_ru: string | null;
  title_en: string | null;
  original_title: string | null;
  overview_ru: string | null;
  overview_en: string | null;
  tagline_ru: string | null;
  tagline_en: string | null;
  short_description_ru: string | null;
  year: number | null;
  release_date: string | null;
  runtime: number | null;
  genres_ru: string | null;
  countries_ru: string | null;
  country_codes: string[] | null;
  age_rating: string | null;
  rating_tmdb: number | null;
  votes_tmdb: number | null;
  rating_kp: number | null;
  votes_kp: number | null;
  rating_imdb: number | null;
  votes_imdb: number | null;
  tmdb_poster_path: string | null;
  tmdb_backdrop_path: string | null;
  apbugall_poster_path: string | null;
  cover_url: string | null;
  logo_url: string | null;
  tmdb_posters: string[] | null;
  tmdb_backdrops: string[] | null;
  kp_images: Record<string, unknown> | null;
  kp_stills: Array<{ url: string; previewUrl: string | null }> | null;
  budget: string | null;
  revenue: string | null;
  popularity: number | null;
  voiceovers: string[] | null;
  trailer_key_ru: string | null;
  trailer_key_en: string | null;
  kp_id: number | null;
  kp_year: number | null;
  kp_release_date: string | null;
  kp_status: string | null;
  mapping_status: string | null;
  mapping_conflict: string | null;
  imdb_id: string | null;
  status: string | null;
  updated_at: string;
  shikimori_id: number | null;
  myanimelist_id: number | null;
  rating_shikimori: number | null;
  rating_mal: number | null;
  anime_genres_ru: string | null;
  anime_studios: string | null;
  omdb_ratings: Array<{ Source: string; Value: string }> | null;
  omdb_status: string | null;
  rating_mpaa?: string | null;
  kp_age_rating?: string | null;
  has_imax?: boolean | null;
  has_3d?: boolean | null;
  editor_annotation?: string | null;
  production_status?: string | null;
  start_year?: number | null;
  end_year?: number | null;
  completed?: boolean | null;
  reviews_count?: number | null;
  rating_good_review?: number | null;
  rating_good_review_votes?: number | null;
  rating_rf_critics?: number | null;
  votes_rf_critics?: number | null;
  kp_hd_id?: string | null;
  kp_premiere_world?: string | null;
  kp_premiere_ru?: string | null;
  kp_premiere_digital?: string | null;
  kp_premiere_dvd?: string | null;
  kp_premiere_bluray?: string | null;
  kp_distributors?: Array<{ name: string; role: string }> | null;
  kp_details_checked_at?: string | null;
  tmdb_release_dates?: Record<string, string | null> | null;
  tmdb_release_dates_at?: string | null;
  tmdb_collection?: { id: number; name: string; poster?: string | null; backdrop?: string | null } | null;
  production_companies?: Array<{ id: number; name: string; logo?: string; originCountry?: string }> | null;
  networks?: Array<{ id: number; name: string; logo?: string; originCountry?: string }> | null;
  spoken_languages?: Array<{ code: string; name: string; englishName?: string }> | null;
  original_language?: string | null;
  keywords?: Array<{ id: number; name: string }> | null;
  creators?: Array<{ id: number; name: string; profile?: string }> | null;
  tvdb_id?: number | null;
  tvmaze_id?: number | null;
  tmdb_artwork?: TmdbArtwork | null;
}

export interface TmdbArtworkItem {
  url: string;
  language?: string | null;
  votes?: number;
  width?: number;
  height?: number;
}

export interface TmdbArtwork {
  posters?: TmdbArtworkItem[];
  backdrops?: TmdbArtworkItem[];
  logos?: TmdbArtworkItem[];
}

const ASCII_TITLE_RE = /^[\x20-\x7E]+$/;
const MAX_STILLS = 20;
const STILL_PATH_RE = /\/get-kinopoisk-image\/([^/]+)\/([^/]+)\//i;

function stillKey(url: string): string {
  const match = url.match(STILL_PATH_RE);
  return match ? `${match[1]}/${match[2]}` : url;
}

function normalizeStills(value: TitleRow["kp_stills"]): Array<{ url: string; previewUrl: string | null }> {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const result: Array<{ url: string; previewUrl: string | null }> = [];
  for (const item of value) {
    const url = item?.url?.trim();
    if (!url) continue;
    const key = stillKey(url);
    if (seen.has(key)) continue;
    seen.add(key);
    result.push({
      url,
      previewUrl: typeof item.previewUrl === "string" && item.previewUrl.trim() ? item.previewUrl : null,
    });
    if (result.length >= MAX_STILLS) break;
  }
  return result;
}

function actualRussianTitle(row: TitleRow): string | null {
  const value = row.title_ru?.trim() || null;
  if (!value) return null;
  if (hasCyrillic(value)) return value;
  const english = row.title_en?.trim() || null;
  const original = row.original_title?.trim() || null;
  const normalized = value.toLocaleLowerCase("ru");
  if (english && normalized === english.toLocaleLowerCase("ru")) return null;
  if (original && normalized === original.toLocaleLowerCase("ru")) return null;
  // Keep legacy Latin alternative titles such as "1+1"; hide other scripts.
  return ASCII_TITLE_RE.test(value) ? value : null;
}

function actualRussianOverview(row: TitleRow): string | null {
  const value = row.overview_ru?.trim() || null;
  return value && hasCyrillic(value) ? value : null;
}

function actualRussianTagline(row: TitleRow): string | null {
  const value = row.tagline_ru?.trim() || null;
  return value && hasCyrillic(value) ? value : null;
}

function actualEnglish(value: string | null): string | null {
  const text = value?.trim() || null;
  return text && !hasCyrillic(text) ? text : null;
}

function actualImdbId(value: string | null): string | null {
  const text = value?.trim() || null;
  return text && /^tt\d{5,12}$/.test(text) ? text : null;
}

/**
 * Build a TMDB poster URL for the requested size. The database has stored
 * both bare file paths and already-expanded `image.tmdb.org` URLs over time,
 * so accept both instead of concatenating a second origin onto a full URL.
 */
function tmdbImageVariant(value: string | null | undefined, size: string): string | null {
  const text = value?.trim() || null;
  if (!text) return null;
  if (/^https?:\/\//i.test(text)) {
    return text.replace(/\/t\/p\/[^/]+\//i, `/t/p/${size}/`);
  }
  return `https://image.tmdb.org/t/p/${size}${text.startsWith("/") ? text : `/${text}`}`;
}

function tmdbPosterVariant(
  value: string | null | undefined,
  size: "w342" | "w600_and_h900_bestv2" | "original",
): string | null {
  return tmdbImageVariant(value, size);
}

function positiveId(value: number | string | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

/**
 * Pick artwork matching the request locale with a language fallback chain:
 * requested language -> English -> original language -> neutral -> any.
 * Within one language, the highest TMDB vote_average wins, matching the
 * artwork selection strategy used by mature metadata aggregators.
 */
function pickLocalizedArtwork(
  items: TmdbArtworkItem[] | null | undefined,
  locale: RequestLocale | null,
  originalLanguage?: string | null,
): string | null {
  if (!locale || !Array.isArray(items) || items.length === 0) return null;
  const wanted = [
    locale.language.toLowerCase(),
    "en",
    originalLanguage?.trim().toLowerCase() || null,
    null,
  ];
  for (const language of wanted) {
    const candidates = items.filter((item) => {
      const itemLanguage = item?.language?.trim().toLowerCase() || null;
      if (language === null) return itemLanguage === null || itemLanguage === "xx";
      return itemLanguage === language;
    });
    const best = candidates
      .filter((item) => typeof item?.url === "string" && item.url.trim())
      .sort((left, right) => (right.votes ?? 0) - (left.votes ?? 0) || left.url.localeCompare(right.url))[0];
    if (best) return best.url;
  }
  const any = items
    .filter((item) => typeof item?.url === "string" && item.url.trim())
    .sort((left, right) => (right.votes ?? 0) - (left.votes ?? 0) || left.url.localeCompare(right.url))[0];
  return any?.url ?? null;
}

function rating(value: number | null, votes: number | null) {
  if (value === null || value <= 0) return null;
  if (votes !== null && votes <= 0) return null;
  return { value, votes };
}

interface PickedText {
  language: Locale;
  value: string;
}

function pickText(
  locale: RequestLocale,
  russian: string | null,
  english: string | null,
): PickedText | null {
  const candidates: Array<[Locale, string | null]> = locale.language === "ru"
    ? [["ru", russian], ["en", english]]
    : [["en", english], ["ru", russian]];
  for (const [language, value] of candidates) {
    if (value) return { language, value };
  }
  return null;
}

function positiveNumberString(value: string | null | undefined): string | null {
  const number = Number(value ?? 0);
  return Number.isFinite(number) && number > 0 ? String(number) : null;
}

export function titleResource(row: TitleRow, include: Set<string> = new Set(), locale: RequestLocale | null = null) {
  // Only verified mappings (or legacy rows without a status) may expose a
  // Kinopoisk id.  Pending/unverified candidates stay hidden until the
  // crawler/updater confirms them against IMDb/year/type/title.
  const kpVerified = row.mapping_status === null || row.mapping_status === "verified";
  const kpId = kpVerified ? row.kp_id : null;
  // Alloha-only cards may carry ids >= 15_000_000.  The unofficial KP API
  // cannot refresh them, but the id is still the card's public identifier.
  const kpAvailable = kpId !== null;
  const russianTitle = actualRussianTitle(row);
  const englishTitle = actualEnglish(row.title_en);
  const russianOverview = actualRussianOverview(row);
  const englishOverview = actualEnglish(row.overview_en);
  const russianTagline = actualRussianTagline(row);
  const englishTagline = actualEnglish(row.tagline_en);
  const russianTrailer = row.trailer_key_ru?.trim() || null;
  const englishTrailer = row.trailer_key_en?.trim() || null;
  const shortRussian = row.short_description_ru?.trim() || null;
  const actualShortRussian = shortRussian && hasCyrillic(shortRussian) ? shortRussian : null;

  let title: Record<string, string | null>;
  let description: Record<string, string> | null = null;
  let tagline: Record<string, string> | null = null;
  let trailers: Record<string, string> | null = null;

  if (locale) {
    const pickedTitle = pickText(locale, russianTitle, englishTitle);
    title = {
      ...(pickedTitle ? { [pickedTitle.language]: pickedTitle.value } : {}),
      original: row.original_title,
    };
    const pickedOverview = pickText(locale, russianOverview, englishOverview);
    if (pickedOverview) {
      description = { [pickedOverview.language]: pickedOverview.value };
      if (pickedOverview.language === "ru" && actualShortRussian) description.short = actualShortRussian;
    }
    const pickedTagline = pickText(locale, russianTagline, englishTagline);
    if (pickedTagline) tagline = { [pickedTagline.language]: pickedTagline.value };
    const pickedTrailer = pickText(locale, russianTrailer, englishTrailer);
    if (pickedTrailer) trailers = { [pickedTrailer.language]: pickedTrailer.value };
  } else {
    title = {
      ...(russianTitle ? { ru: russianTitle } : {}),
      ...(englishTitle ? { en: englishTitle } : {}),
      original: row.original_title,
    };
    if (russianOverview || englishOverview || actualShortRussian) {
      description = {
        ...(russianOverview ? { ru: russianOverview } : {}),
        ...(englishOverview ? { en: englishOverview } : {}),
        ...(actualShortRussian ? { short: actualShortRussian } : {}),
      };
    }
    if (russianTagline || englishTagline) {
      tagline = {
        ...(russianTagline ? { ru: russianTagline } : {}),
        ...(englishTagline ? { en: englishTagline } : {}),
      };
    }
    if (russianTrailer || englishTrailer) {
      trailers = {
        ...(russianTrailer ? { ru: russianTrailer } : {}),
        ...(englishTrailer ? { en: englishTrailer } : {}),
      };
    }
  }

  const language = locale
    ? {
        requested: locale.requested,
        ...(title.ru || title.en ? { title: title.ru ? "ru" : "en" } : {}),
        ...(description?.ru || description?.en ? { description: description.ru ? "ru" : "en" } : {}),
        ...(tagline?.ru || tagline?.en ? { tagline: tagline.ru ? "ru" : "en" } : {}),
        ...(trailers?.ru || trailers?.en ? { trailers: trailers.ru ? "ru" : "en" } : {}),
        fallback:
          locale.requested !== locale.language ||
          [title, description, tagline].some((value) =>
            value ? Boolean(value[locale.language]) === false : false,
          ),
      }
    : null;

  const genres = (row.genres_ru ?? "").split(",").map((value) => value.trim()).filter(Boolean)
    .map((value) => localizeGenre(value, locale));
  const countries = row.country_codes?.length
    ? [...new Set(row.country_codes)].map((code) => localizeCountryCode(code, locale))
    : (row.countries_ru ?? "").split(",").map((value) => value.trim()).filter(Boolean)
      .map((value) => localizeCountry(value, locale));
  const kpImages = kpAvailable ? (row.kp_images ?? {}) : {};
  const kpTextImage = (key: string) => {
    const value = kpImages[key];
    return typeof value === "string" && value.trim() ? value : null;
  };

  const tmdbRating = rating(row.rating_tmdb, row.votes_tmdb);
  const imdbRating = rating(row.rating_imdb, row.votes_imdb);
  const kpRating = kpAvailable ? rating(row.rating_kp, row.votes_kp) : null;
  const shikimoriRating = rating(row.rating_shikimori, null);
  const malRating = rating(row.rating_mal, null);
  const primaryRating = tmdbRating
    ? { source: "tmdb" as const, ...tmdbRating }
    : imdbRating
      ? { source: "imdb" as const, ...imdbRating }
      : kpRating
        ? { source: "kinopoisk" as const, ...kpRating }
        : shikimoriRating
          ? { source: "shikimori" as const, ...shikimoriRating }
          : malRating
            ? { source: "myanimelist" as const, ...malRating }
            : null;
  const rfCritics = row.rating_rf_critics != null
    ? { value: Math.round(row.rating_rf_critics * 10) / 100, votes: row.votes_rf_critics ?? 0 }
    : null;
  const goodReview = row.rating_good_review != null
    ? { value: row.rating_good_review, votes: row.rating_good_review_votes ?? 0, scale: 100 }
    : null;

  const tvdbId = positiveId(row.tvdb_id);
  const tvmazeId = positiveId(row.tvmaze_id);
  const artwork = row.tmdb_artwork && typeof row.tmdb_artwork === "object"
    ? row.tmdb_artwork
    : null;
  const localizedPoster = pickLocalizedArtwork(artwork?.posters, locale, row.original_language);
  const localizedBackdrop = pickLocalizedArtwork(artwork?.backdrops, locale, row.original_language);
  const tmdbLogoSource = pickLocalizedArtwork(artwork?.logos, locale, row.original_language)
    ?? artwork?.logos?.find((item) => typeof item?.url === "string" && item.url.trim())?.url
    ?? null;
  const posterSource = localizedPoster ?? row.tmdb_poster_path;
  const backdropSource = localizedBackdrop ?? row.tmdb_backdrop_path;
  const base = {
    id: {
      tmdb: row.id > 0 ? row.id : null,
      kinopoisk: kpId,
      imdb: actualImdbId(row.imdb_id),
      shikimori: row.shikimori_id,
      myAnimeList: row.myanimelist_id,
      ...(tvdbId !== null ? { tvdb: tvdbId } : {}),
      ...(tvmazeId !== null ? { tvmaze: tvmazeId } : {}),
    },
    type: row.media_type,
    title,
    ...(description ? { description } : {}),
    ...(tagline ? { tagline } : {}),
    ...(trailers ? { trailers } : {}),
    ...(language ? { language } : {}),
    release: {
      year: row.year, date: row.release_date, status: row.status, runtimeMinutes: row.runtime, ageRating: row.age_rating,
      ...(row.kp_year != null ? { yearKinopoisk: row.kp_year } : {}),
      ...(row.kp_release_date ? { dateKinopoisk: row.kp_release_date } : {}),
      mpaa: row.rating_mpaa ?? null,
      ageRatingKinopoisk: row.kp_age_rating ?? null,
      hasImax: row.has_imax ?? null,
      has3D: row.has_3d ?? null,
      startYear: row.start_year ?? null,
      endYear: row.end_year ?? null,
      completed: row.completed ?? null,
    },
    genres,
    countries,
    ratings: {
      primary: primaryRating,
      tmdb: tmdbRating,
      kinopoisk: kpRating,
      imdb: imdbRating,
      shikimori: row.rating_shikimori,
      myAnimeList: row.rating_mal,
      rfCritics,
      goodReview,
      reviewsCount: row.reviews_count ?? null,
      omdb: row.omdb_ratings ?? [],
    },
    images: {
      poster: localizedPoster ?? row.tmdb_poster_path ?? row.apbugall_poster_path ?? kpTextImage("poster"),
      posterW342: tmdbPosterVariant(posterSource, "w342"),
      posterW600: tmdbPosterVariant(posterSource, "w600_and_h900_bestv2"),
      posterOriginal: tmdbPosterVariant(posterSource, "original"),
      backdrop: localizedBackdrop ?? row.tmdb_backdrop_path,
      backdropW1280: tmdbImageVariant(backdropSource, "w1280"),
      cover: kpAvailable ? (row.cover_url ?? kpTextImage("cover")) : null,
      logo: kpAvailable ? (row.logo_url ?? kpTextImage("logo")) : null,
      tmdbLogo: tmdbLogoSource,
      tmdbLogoW500: tmdbImageVariant(tmdbLogoSource, "w500"),
      posters: row.tmdb_posters ?? [],
      backdrops: row.tmdb_backdrops ?? [],
      kinopoisk: kpImages,
      stills: normalizeStills(row.kp_stills),
    },
    voiceovers: row.voiceovers ?? [],
    ...(row.original_language ? { originalLanguage: row.original_language } : {}),
    ...(row.production_companies?.length ? { productionCompanies: row.production_companies } : {}),
    ...(row.networks?.length ? { networks: row.networks } : {}),
    ...(row.spoken_languages?.length ? { spokenLanguages: row.spoken_languages } : {}),
    ...(row.keywords?.length ? { keywords: row.keywords } : {}),
    ...(row.creators?.length ? { creators: row.creators } : {}),
    ...(row.tmdb_collection && typeof row.tmdb_collection === "object" && row.tmdb_collection.id
      ? { collection: row.tmdb_collection }
      : {}),
    anime: row.shikimori_id || row.myanimelist_id ? {
      genres: (row.anime_genres_ru ?? "").split(",").map((value) => value.trim()).filter(Boolean)
        .map((value) => localizeGenre(value, locale)),
      studios: row.anime_studios?.split(",").map((value) => value.trim()).filter(Boolean) ?? [],
    } : null,
    updatedAt: row.updated_at,
  };
  return include.has("economics") ? { ...base, economics: { budget: positiveNumberString(row.budget), revenue: positiveNumberString(row.revenue) } } : base;
}

export interface AnimeMappingRow {
  id: number;
  tmdb_id: number;
  media_type: MediaType;
  season_number: number | null;
  episode_offset: number;
  mal_id: number;
  anidb_id: number | null;
  anilist_id: number | null;
  kitsu_id: number | null;
  tvdb_id?: number | null;
}

export interface SceneSeasonTitles {
  season: string[];
  general: string[];
}

export interface AnimeSeasonMapping {
  media_type?: MediaType;
  mal_id: number;
  episode_offset: number;
  anilist_id: number | null;
  anidb_id: number | null;
  kitsu_id?: number | null;
  tvdb_id?: number | null;
  scene_names?: SceneSeasonTitles | null;
}

export interface XemSceneMapping {
  season: number;
  episode: number;
  absolute: number | null;
}

export interface EpisodeExternalNumbering {
  id?: number | null;
  season?: number | null;
  episode?: number | null;
  absolute?: number | null;
}

export type AnimeFillerType = "manga_canon" | "anime_canon" | "mixed" | "filler";

export interface AnimeEpisodeMappingInfo {
  mal_id: number | null;
  mal_episode_number: number | null;
  episode_offset: number;
  anilist_id: number | null;
  anidb_id: number | null;
  tvdb_id: number | null;
  scene?: XemSceneMapping | null;
  scene_names?: SceneSeasonTitles | null;
  filler_type?: AnimeFillerType | null;
  is_filler?: boolean;
  anidb?: EpisodeExternalNumbering | null;
  tvdb?: EpisodeExternalNumbering | null;
}

