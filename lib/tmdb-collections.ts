import { hasCyrillic } from "./localization";

export type TmdbCardType = "movie" | "tv";

export interface TmdbListDefinition {
  path: string;
  defaultType: TmdbCardType | "all";
}

export const TMDB_LISTS: Record<string, TmdbListDefinition> = {
  "trending-all-day": { path: "trending/all/day", defaultType: "all" },
  "trending-all-week": { path: "trending/all/week", defaultType: "all" },
  "trending-movie-day": { path: "trending/movie/day", defaultType: "movie" },
  "trending-movie-week": { path: "trending/movie/week", defaultType: "movie" },
  "trending-tv-day": { path: "trending/tv/day", defaultType: "tv" },
  "trending-tv-week": { path: "trending/tv/week", defaultType: "tv" },
  "popular-movies": { path: "movie/popular", defaultType: "movie" },
  "top-rated-movies": { path: "movie/top_rated", defaultType: "movie" },
  "now-playing-movies": { path: "movie/now_playing", defaultType: "movie" },
  "upcoming-movies": { path: "movie/upcoming", defaultType: "movie" },
  "popular-tv": { path: "tv/popular", defaultType: "tv" },
  "top-rated-tv": { path: "tv/top_rated", defaultType: "tv" },
  "on-the-air-tv": { path: "tv/on_the_air", defaultType: "tv" },
  "airing-today-tv": { path: "tv/airing_today", defaultType: "tv" },
};

export function resolveTmdbList(value: string): { alias: string; path: string; defaultType: TmdbCardType | "all" } | null {
  const alias = value.trim().toLowerCase();
  if (!Object.prototype.hasOwnProperty.call(TMDB_LISTS, alias)) return null;
  return { alias, ...TMDB_LISTS[alias] };
}

export function tmdbCollectionAlias(id: number): string {
  return `tmdb-collection-${id}`;
}

export function parseTmdbCollectionId(value: string): number | null {
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export interface TmdbCard {
  id: { tmdb: number; imdb: string | null; kinopoisk: number | null };
  type: TmdbCardType;
  title: { ru?: string; en?: string; original: string | null };
  year: number | null;
  releaseDate: string | null;
  ratings: { tmdb: number | null; imdb: number | null; kinopoisk: number | null };
  poster: string | null;
  backdrop: string | null;
  description: string | null;
}

export interface TmdbCollectionPayload {
  data: TmdbCard[];
  meta: Record<string, unknown>;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function positiveInt(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0
    ? value
    : typeof value === "string" && /^\d+$/.test(value) && Number(value) > 0
      ? Number(value)
      : null;
}

function positiveNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}

export function validDate(value: unknown): string | null {
  const raw = text(value);
  if (!raw) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:$|[T ])/.exec(raw);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  const date = new Date(0);
  date.setUTCHours(0, 0, 0, 0);
  date.setUTCFullYear(year, month - 1, day);
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
    return null;
  }
  return `${match[1]}-${match[2]}-${match[3]}`;
}

export function tmdbImageUrl(value: unknown, imageBase = "https://image.tmdb.org/t/p/original"): string | null {
  const path = text(value);
  if (!path) return null;
  if (/^https?:\/\//i.test(path)) return path;
  if (!path.startsWith("/")) return null;
  return `${imageBase.replace(/\/+$/, "")}${path}`;
}

function titleBlock(title: string | null, original: string | null): TmdbCard["title"] {
  const result: TmdbCard["title"] = { original: original ?? title };
  if (title) {
    if (hasCyrillic(title)) result.ru = title;
    else result.en = title;
  }
  return result;
}

function cardFromTmdb(
  item: Record<string, unknown>,
  type: TmdbCardType,
  imageBase: string,
  originalKey: string,
  dateKey: string,
): TmdbCard | null {
  const tmdbId = positiveInt(item.id);
  if (!tmdbId) return null;
  const title = text(item.title) ?? text(item.name) ?? text(item.original_title) ?? text(item.original_name);
  const original = text(item[originalKey]) ?? text(item.original_title) ?? text(item.original_name);
  const releaseDate = validDate(item[dateKey]) ?? validDate(item.release_date) ?? validDate(item.first_air_date);
  const year = releaseDate ? Number(releaseDate.slice(0, 4)) : null;
  return {
    id: { tmdb: tmdbId, imdb: null, kinopoisk: null },
    type,
    title: titleBlock(title, original),
    year: year && year > 0 ? year : null,
    releaseDate,
    ratings: {
      tmdb: positiveNumber(item.vote_average),
      imdb: null,
      kinopoisk: null,
    },
    poster: tmdbImageUrl(item.poster_path, imageBase),
    backdrop: tmdbImageUrl(item.backdrop_path, imageBase),
    description: text(item.overview),
  };
}

export function tmdbListCard(
  item: Record<string, unknown>,
  fallbackType: TmdbCardType | "all",
  imageBase = "https://image.tmdb.org/t/p/original",
): TmdbCard | null {
  const rawType = item.media_type === "movie" || item.media_type === "tv"
    ? item.media_type
    : fallbackType === "movie" || fallbackType === "tv"
      ? fallbackType
      : null;
  if (!rawType) return null;
  return cardFromTmdb(
    item,
    rawType,
    imageBase,
    rawType === "movie" ? "original_title" : "original_name",
    rawType === "movie" ? "release_date" : "first_air_date",
  );
}

export function tmdbCollectionCard(
  item: Record<string, unknown>,
  imageBase = "https://image.tmdb.org/t/p/original",
): TmdbCard | null {
  return cardFromTmdb(item, "movie", imageBase, "original_title", "release_date");
}

export function buildTmdbCollectionPayload(
  payload: Record<string, unknown>,
  imageBase = "https://image.tmdb.org/t/p/original",
): TmdbCollectionPayload | null {
  const collectionId = positiveInt(payload.id);
  if (!collectionId) return null;
  const rawParts = Array.isArray(payload.parts) ? payload.parts : [];
  const data: TmdbCard[] = [];
  const seen = new Set<number>();
  for (const raw of rawParts) {
    if (!raw || typeof raw !== "object") continue;
    const card = tmdbCollectionCard(raw as Record<string, unknown>, imageBase);
    if (!card || seen.has(card.id.tmdb)) continue;
    seen.add(card.id.tmdb);
    data.push(card);
  }
  const meta: Record<string, unknown> = {
    collection: tmdbCollectionAlias(collectionId),
    collectionId,
    source: "tmdb",
    name: text(payload.name) ?? `Collection ${collectionId}`,
    page: 1,
    count: data.length,
    total: data.length,
    totalPages: 1,
  };
  const overview = text(payload.overview);
  if (overview) meta.overview = overview;
  const poster = tmdbImageUrl(payload.poster_path, imageBase);
  if (poster) meta.poster = poster;
  const backdrop = tmdbImageUrl(payload.backdrop_path, imageBase);
  if (backdrop) meta.backdrop = backdrop;
  return { data, meta };
}

export interface TmdbLocalOverlay {
  kinopoisk: number | null;
  imdb: string | null;
  title: { ru?: string; en?: string; original?: string | null };
  description: string | null;
  year: number | null;
  releaseDate: string | null;
  ratings: { tmdb: number | null; imdb: number | null; kinopoisk: number | null };
  poster: string | null;
  backdrop: string | null;
}

export function mergeTmdbCard(card: TmdbCard, local: TmdbLocalOverlay): TmdbCard {
  const title = {
    ...(local.title.ru ? { ru: local.title.ru } : card.title.ru ? { ru: card.title.ru } : {}),
    ...(local.title.en ? { en: local.title.en } : card.title.en ? { en: card.title.en } : {}),
    original: local.title.original ?? card.title.original,
  };
  return {
    id: {
      tmdb: card.id.tmdb,
      imdb: local.imdb ?? card.id.imdb,
      kinopoisk: local.kinopoisk ?? card.id.kinopoisk,
    },
    type: card.type,
    title,
    year: local.year ?? card.year,
    releaseDate: local.releaseDate ?? card.releaseDate,
    ratings: {
      tmdb: local.ratings.tmdb ?? card.ratings.tmdb,
      imdb: local.ratings.imdb ?? card.ratings.imdb,
      kinopoisk: local.ratings.kinopoisk ?? card.ratings.kinopoisk,
    },
    poster: local.poster ?? card.poster,
    backdrop: local.backdrop ?? card.backdrop,
    description: local.description ?? card.description,
  };
}
