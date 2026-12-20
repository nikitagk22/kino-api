import type { MediaType } from "./types";

export type CollectionAlias =
  | "top250-movies"
  | "top250-tv"
  | "popular-movies"
  | "popular-tv"
  | "popular";

const COLLECTIONS: Record<CollectionAlias, string> = {
  "top250-movies": "TOP_250_MOVIES",
  "top250-tv": "TOP_250_TV_SHOWS",
  "popular-movies": "TOP_POPULAR_MOVIES",
  "popular-tv": "POPULAR_SERIES",
  "popular": "TOP_POPULAR_ALL",
};

export function resolveCollection(value: string): { alias: CollectionAlias; type: string } | null {
  const alias = value.trim().toLowerCase();
  if (!Object.prototype.hasOwnProperty.call(COLLECTIONS, alias)) return null;
  const typedAlias = alias as CollectionAlias;
  return { alias: typedAlias, type: COLLECTIONS[typedAlias] };
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function number(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function mediaType(value: unknown): MediaType | null {
  if (value === "TV_SERIES" || value === "TV_SHOW" || value === "MINI_SERIES") return "tv";
  if (value === "FILM" || value === "VIDEO") return "movie";
  return null;
}

export interface CollectionCard {
  id: { kinopoisk: number; imdb: string | null; tmdb: number | null };
  type: MediaType;
  title: { ru?: string; en?: string; original: string | null };
  year: number | null;
  ratings: { kinopoisk: number | null; imdb: number | null };
  poster: string | null;
  description: string | null;
}

export interface CollectionPayload {
  data: unknown[];
  meta: Record<string, unknown>;
}

/**
 * Mark a stored collection page with the moment it was fetched. A stale
 * payload keeps the last known rows instead of hiding the collection when
 * Kinopoisk is unavailable.
 */
export function collectionPayloadMeta<T extends CollectionPayload>(
  payload: T,
  fetchedAt: Date | string,
  stale: boolean,
): T {
  const at = fetchedAt instanceof Date ? fetchedAt : new Date(fetchedAt);
  return {
    ...payload,
    meta: {
      ...payload.meta,
      fetchedAt: Number.isNaN(at.getTime()) ? null : at.toISOString(),
      ...(stale ? { stale: true } : {}),
    },
  };
}

export function collectionCard(item: Record<string, unknown>): CollectionCard | null {
  const kpId = number(item.kinopoiskId);
  const type = mediaType(item.type);
  if (!kpId || !type) return null;
  const ru = text(item.nameRu);
  const en = text(item.nameEn);
  const original = text(item.nameOriginal) ?? en ?? ru;
  return {
    id: { kinopoisk: kpId, imdb: text(item.imdbId), tmdb: null },
    type,
    title: { ...(ru ? { ru } : {}), ...(en ? { en } : {}), original },
    year: number(item.year),
    ratings: {
      kinopoisk: number(item.ratingKinopoisk),
      imdb: number(item.ratingImdb),
    },
    poster: text(item.posterUrl),
    description: text(item.description),
  };
}


/**
 * Prefer the canonical TMDB/IMDb ids from our own row over ids supplied by
 * Kinopoisk. Kinopoisk occasionally points imdbId at a short or another
 * edition; the local row has the reviewed canonical id.
 */
export function applyLocalCollectionIds(
  item: CollectionCard,
  row: { id: number; imdb_id: string | null },
): void {
  item.id.tmdb = row.id;
  item.id.imdb = row.imdb_id || null;
}

export interface ExternalCollectionIds {
  imdb_id: string | null;
  tmdb_id: number | null;
  status: string;
}

/**
 * Strict fallback for a Kinopoisk card that has no local row. Only a verified
 * IMDb id is exposed; an unverified Kinopoisk imdbId is never trusted.
 */
export function applyExternalCollectionIds(
  item: CollectionCard,
  row: ExternalCollectionIds | null | undefined,
): void {
  item.id.imdb = row?.status === "verified" && row.imdb_id ? row.imdb_id : null;
  if (row?.tmdb_id) item.id.tmdb = row.tmdb_id;
}
