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
  return /^-?\d+$/.test(value) ? value : null;
}
