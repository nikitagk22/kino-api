export const MAX_MIN_VOTES = 10_000_000;

/**
 * Parse the `minVotes` query parameter.
 *
 * Returns `undefined` when the parameter is absent, `null` when it is present
 * but invalid, and the integer value otherwise.
 */
export function parseMinVotes(value: string | null): number | null | undefined {
  if (value === null) return undefined;
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 0 || parsed > MAX_MIN_VOTES) return null;
  return parsed;
}

export const minVotesExpression = "GREATEST(COALESCE(i.votes_tmdb,0), COALESCE(i.votes_imdb,0), COALESCE(i.votes_kp,0))";

export function minVotesExpressionForSort(sort: string | null | undefined): string {
  if (sort === "kinopoisk") return "COALESCE(i.votes_kp,0)";
  if (sort === "imdb") return "COALESCE(i.votes_imdb,0)";
  if (sort === "tmdb") return "COALESCE(i.votes_tmdb,0)";
  return minVotesExpression;
}

export function minVotesClause(parameter: string, sort?: string | null): string {
  return `${minVotesExpressionForSort(sort)} >= ${parameter}`;
}

/**
 * Build the country filter clause.
 *
 * When an ISO code is available the row's `country_codes` is authoritative:
 * rows with a non-empty code array only match on the code, while legacy rows
 * without codes fall back to the localized names in `countries_ru`.
 */
export function countryFilterClause(namesParameter: string, codeParameter: string | null): string {
  const nameMatch = `string_to_array(replace(i.countries_ru, ', ', ','), ',') && ${namesParameter}::text[]`;
  if (!codeParameter) return nameMatch;
  return `((i.country_codes IS NOT NULL AND cardinality(i.country_codes) > 0 AND i.country_codes @> ARRAY[${codeParameter}::text])`
    + ` OR ((i.country_codes IS NULL OR cardinality(i.country_codes) = 0) AND ${nameMatch}))`;
}

/**
 * Kinopoisk ids are only trustworthy for legacy rows without mapping status or
 * explicitly verified mappings. Unverified/conflict rows must not be resolved
 * or linked by kp_id.
 */
export function verifiedKinopoiskMappingClause(alias = "i"): string {
  return `(${alias}.mapping_status IS NULL OR ${alias}.mapping_status = 'verified')`;
}

export interface BoundedBooleanCache {
  get(key: string): boolean | undefined;
  set(key: string, value: boolean): void;
  readonly size: number;
}

/**
 * Small LRU cache for per-process filter heuristics. Unknown keys must be
 * rejected before insertion so attacker-controlled input cannot grow memory.
 */
export function createBoundedBooleanCache(limit = 256): BoundedBooleanCache {
  const maxEntries = Math.max(1, Math.floor(limit));
  const entries = new Map<string, boolean>();
  return {
    get(key: string) {
      if (!entries.has(key)) return undefined;
      const value = entries.get(key)!;
      entries.delete(key);
      entries.set(key, value);
      return value;
    },
    set(key: string, value: boolean) {
      if (entries.has(key)) entries.delete(key);
      entries.set(key, value);
      while (entries.size > maxEntries) {
        const oldest = entries.keys().next().value;
        if (oldest === undefined) break;
        entries.delete(oldest);
      }
    },
    get size() {
      return entries.size;
    },
  };
}

/** Publicly visible catalog rows: completed or legacy/ignored cards. */
export function visibleTmdbStatusClause(alias = "i"): string {
  return `${alias}.tmdb_status IN ('done', 'ignored')`;
}
