import { verifiedKinopoiskMappingClause, visibleTmdbStatusClause } from "./title-filters";
import type { MediaType } from "./types";

export type DirectBatchSource = "tmdb" | "kinopoisk" | "imdb" | "shikimori" | "myanimelist" | "tvdb" | "tvmaze";

export interface DirectBatchItem {
  index: number;
  source: DirectBatchSource;
  rawId: string;
  type: MediaType | null;
}

export interface DirectBatchQuery {
  text: string;
  values: unknown[];
}

const SOURCE_COLUMNS: Record<DirectBatchSource, string> = {
  tmdb: "i.id",
  kinopoisk: "i.kp_id",
  imdb: "i.imdb_id",
  shikimori: "i.shikimori_id",
  myanimelist: "i.myanimelist_id",
  tvdb: "i.tvdb_id",
  tvmaze: "i.tvmaze_id",
};

const NUMERIC_SOURCES = new Set<DirectBatchSource>(["tmdb", "kinopoisk", "shikimori", "myanimelist", "tvdb", "tvmaze"]);

/**
 * Resolve the common external identifiers in one query instead of one query
 * per batch item. IMDb aliases and anime-only mappings stay on the existing
 * per-item resolver because they need extra tables.
 */
export function buildDirectBatchQuery(items: readonly DirectBatchItem[]): DirectBatchQuery | null {
  if (!items.length) return null;
  const values: unknown[] = [];
  const tuples = items.map((item) => {
    values.push(item.index, item.source, item.rawId, item.type);
    return `($${values.length - 3}::int,$${values.length - 2}::text,$${values.length - 1}::text,$${values.length}::text)`;
  });

  const sources = [...new Set(items.map((item) => item.source))];
  const branches = sources.map((source) => {
    const idExpression = NUMERIC_SOURCES.has(source)
      ? `inp.raw_id::bigint`
      : `inp.raw_id`;
    const tvOnly = source === "tvmaze" ? " AND i.media_type = 'tv'" : "";
    const mappingOnly = source === "kinopoisk" ? ` AND ${verifiedKinopoiskMappingClause("i")}` : "";
    return `SELECT inp.idx, i.id, i.media_type, i.imdb_id, i.popularity
      FROM input inp
      JOIN titles i
        ON ${SOURCE_COLUMNS[source]} = ${idExpression}
       AND (inp.media_type IS NULL OR i.media_type = inp.media_type)${tvOnly}${mappingOnly}
      WHERE inp.source = '${source}' AND ${visibleTmdbStatusClause("i")}`;
  });

  return {
    text: `WITH input(idx,source,raw_id,media_type) AS (VALUES ${tuples.join(",")}),
      direct AS (
        ${branches.join("\n        UNION ALL\n        ")}
      )
      SELECT DISTINCT ON (idx) idx, id, media_type, imdb_id, popularity
      FROM direct
      ORDER BY idx, popularity DESC NULLS LAST`,
    values,
  };
}

export interface DirectBatchRow {
  idx: number;
  id: number;
  media_type: MediaType;
  imdb_id: string | null;
}

export function isDirectBatchSource(value: string): value is DirectBatchSource {
  return Object.prototype.hasOwnProperty.call(SOURCE_COLUMNS, value);
}

export function directBatchId(source: DirectBatchSource, rawId: string): string | null {
  if (source === "imdb") {
    const value = rawId.trim().toLowerCase();
    return /^tt\d{5,12}$/.test(value) ? value : null;
  }
  const value = source === "kinopoisk" ? rawId.replace(/^kp_?/i, "").trim() : rawId.trim();
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? value : null;
}

export type BatchTitleSource = DirectBatchSource | "anidb" | "anilist";

export interface ParsedBatchItem {
  source: BatchTitleSource;
  rawId: string;
  type: MediaType | null;
}

export type ParseBatchResult =
  | { ok: true; items: ParsedBatchItem[] }
  | { ok: false; message: string };

const ALL_BATCH_SOURCES = new Set<string>([
  "tmdb", "kinopoisk", "imdb", "shikimori", "myanimelist", "tvdb", "tvmaze", "anidb", "anilist",
]);

/** Validate the POST /titles/batch body before touching the database. */
export function parseBatchTitleItems(payload: unknown): ParseBatchResult {
  const rawItems = payload && typeof payload === "object" && !Array.isArray(payload)
    ? (payload as { items?: unknown }).items
    : undefined;
  if (!Array.isArray(rawItems) || rawItems.length < 1 || rawItems.length > 50) {
    return { ok: false, message: "items must contain from 1 to 50 identifiers" };
  }
  const items: ParsedBatchItem[] = [];
  for (const entry of rawItems) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      return { ok: false, message: "Every item must be an object with source and id" };
    }
    const value = entry as Record<string, unknown>;
    if (typeof value.source !== "string") {
      return { ok: false, message: "Every item must contain source and id; type is required for TMDB and optional for other sources" };
    }
    const source = value.source.trim();
    if (!ALL_BATCH_SOURCES.has(source)) {
      return { ok: false, message: "Every item must contain a supported source and id" };
    }
    const rawIdValue = value.id;
    if ((typeof rawIdValue !== "string" && typeof rawIdValue !== "number")
      || (typeof rawIdValue === "number" && !Number.isFinite(rawIdValue))) {
      return { ok: false, message: "Every item must contain source and id; id must be a string or number" };
    }
    const rawId = String(rawIdValue).trim();
    if (!rawId) {
      return { ok: false, message: "Every item must contain source and id" };
    }
    if (isDirectBatchSource(source)) {
      if (directBatchId(source, rawId) === null) {
        return { ok: false, message: `Invalid id for source ${source}` };
      }
    } else {
      const parsed = Number(rawId);
      if (!/^\d+$/.test(rawId) || !Number.isSafeInteger(parsed) || parsed <= 0) {
        return { ok: false, message: `Invalid id for source ${source}` };
      }
    }
    if (value.type !== undefined && value.type !== null && typeof value.type !== "string") {
      return { ok: false, message: "type must be movie or tv" };
    }
    const rawType = value.type == null ? "" : String(value.type).trim();
    const type = rawType ? (rawType === "movie" || rawType === "tv" ? rawType : null) : null;
    if (rawType && !type) {
      return { ok: false, message: "Every item must contain source and id; type is required for TMDB and optional for other sources" };
    }
    if (source === "tmdb" && !type) {
      return { ok: false, message: "Every item must contain source and id; type is required for TMDB and optional for other sources" };
    }
    items.push({ source: source as BatchTitleSource, rawId, type });
  }
  return { ok: true, items };
}

export interface BatchTitleKey {
  id: number;
  media_type: MediaType;
}

export const BATCH_CREDITS_ACTOR_LIMIT = 40;

function batchTupleValues(rows: readonly BatchTitleKey[]): { values: unknown[]; tuples: string[] } {
  const values: unknown[] = [];
  const tuples = rows.map((row) => {
    values.push(row.id, row.media_type);
    return `($${values.length - 1}::bigint,$${values.length}::text)`;
  });
  return { values, tuples };
}

/** One bounded credits query for a batch (actors capped per title). */
export function buildBatchCreditsQuery(rows: readonly BatchTitleKey[]): DirectBatchQuery | null {
  if (!rows.length) return null;
  const { values, tuples } = batchTupleValues(rows);
  return {
    text: `SELECT q.movie_id, q.media_type, q.id, q.name_ru, q.name_en, q.profile_path, q.birth_date,
            q.profession, q.character_ru, q.character_en, q.order_index, q.source
     FROM (
       SELECT mc.movie_id, mc.media_type, mc.profession, mc.character_ru, mc.character_en,
              mc.order_index, mc.person_id,
              p.id, p.name_ru,
              CASE WHEN p.name_en ~ '[А-Яа-яЁё]' THEN NULL ELSE p.name_en END AS name_en,
              p.profile_path, p.birth_date,
              'tmdb' AS source,
              row_number() OVER (
                PARTITION BY mc.movie_id, mc.media_type, mc.profession
                ORDER BY mc.order_index NULLS LAST, mc.person_id
              ) AS rn
       FROM movie_cast mc JOIN cast_crew p ON p.id=mc.person_id
       WHERE (mc.movie_id,mc.media_type) IN (${tuples.join(",")})
     ) q
     WHERE q.profession <> 'actor' OR q.rn <= ${BATCH_CREDITS_ACTOR_LIMIT}
     ORDER BY q.movie_id, q.media_type, q.profession, q.order_index NULLS LAST`,
    values,
  };
}

/** Stored Kinopoisk staff rows used as a fallback when TMDB cast is absent. */
export function buildBatchKinopoiskStaffQuery(rows: readonly BatchTitleKey[]): DirectBatchQuery | null {
  if (!rows.length) return null;
  const { values, tuples } = batchTupleValues(rows);
  return {
    text: `SELECT r.item_id AS movie_id, r.media_type, r.staff
     FROM title_kp_rich r
     JOIN titles i ON i.id=r.item_id AND i.media_type=r.media_type
     WHERE (r.item_id,r.media_type) IN (${tuples.join(",")})
       AND i.kp_id IS NOT NULL
       AND ${verifiedKinopoiskMappingClause("i")}`,
    values,
  };
}
