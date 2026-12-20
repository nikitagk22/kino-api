import { query } from "./db";
import { acquireProviderToken } from "./provider-quota";
import { providerRequest } from "./provider-http";
import { isRecentRelease } from "./skip-markers";

const TMDB_TOKEN_CAPACITY = 15;
const TMDB_REFILL_PER_SEC = 15;
const NOT_FOUND_TTL_MS = 30 * 86_400_000;
const RECENT_NOT_FOUND_TTL_MS = 7 * 86_400_000;
const TRANSIENT_TTL_MS = 10 * 60_000;
// Request-path budget: a missing IMDb id must never stall a title response.
const TMDB_TIMEOUT_MS = 3_000;

const inFlightResolutions = new Map<string, Promise<string | null>>();

interface ImdbRow {
  imdb_id: string | null;
  imdb_status: string | null;
  imdb_checked_at: Date | null;
  release_date: string | null;
  year: number | null;
  status: string | null;
}

function tmdbBase(): string {
  return process.env.TMDB_API_BASE!.replace(/\/+$/, "");
}

/**
 * Resolves and caches an IMDb id through TMDB external_ids.
 * Negative results are cached: 30 days for old titles, 7 days for recent
 * releases/ongoing shows, 10 minutes for transient failures.
 * Concurrent callers for the same title share one resolution (one TMDB call).
 */
export function resolveImdbId(
  tmdbId: number,
  mediaType: "movie" | "tv",
): Promise<string | null> {
  const key = `${mediaType}:${tmdbId}`;
  const pending = inFlightResolutions.get(key);
  if (pending) return pending;

  let resolution: Promise<string | null>;
  resolution = resolveImdbIdUncached(tmdbId, mediaType).finally(() => {
    if (inFlightResolutions.get(key) === resolution) inFlightResolutions.delete(key);
  });
  inFlightResolutions.set(key, resolution);
  return resolution;
}

async function resolveImdbIdUncached(
  tmdbId: number,
  mediaType: "movie" | "tv",
): Promise<string | null> {
  const result = await query<ImdbRow>(
    `SELECT imdb_id, imdb_status, imdb_checked_at, release_date, year, status
     FROM titles WHERE id=$1 AND media_type=$2`,
    [tmdbId, mediaType],
  );
  const row = result.rows[0];
  if (!row) return null;
  if (row.imdb_id) return row.imdb_id;

  const checkedAt = row.imdb_checked_at ? row.imdb_checked_at.getTime() : null;
  if (checkedAt !== null) {
    const age = Date.now() - checkedAt;
    if (row.imdb_status === "not_found") {
      const ongoing = /returning|production/i.test(row.status ?? "");
      const ttl = isRecentRelease(row.release_date, row.year) || ongoing ? RECENT_NOT_FOUND_TTL_MS : NOT_FOUND_TTL_MS;
      if (age < ttl) return null;
    }
    if (row.imdb_status === "error" && age < TRANSIENT_TTL_MS) return null;
  }

  const apiKey = process.env.TMDB_API_KEY!.trim();
  if (!apiKey) return null;

  try {
    const acquired = await acquireProviderToken("tmdb", TMDB_TOKEN_CAPACITY, TMDB_REFILL_PER_SEC, {
      timeoutMs: TMDB_TIMEOUT_MS,
    });
    if (!acquired) {
      await markImdb(tmdbId, mediaType, "error", null).catch(() => undefined);
      return null;
    }
    const url = `${tmdbBase()}/${mediaType}/${tmdbId}/external_ids?api_key=${encodeURIComponent(apiKey)}`;
    const response = await providerRequest(url, {
      provider: "tmdb",
      headers: { Accept: "application/json" },
      timeoutMs: TMDB_TIMEOUT_MS,
      deadlineMs: TMDB_TIMEOUT_MS,
      maxAttempts: 1,
      signal: AbortSignal.timeout(TMDB_TIMEOUT_MS),
    });
    if (response.status === 404) {
      await markImdb(tmdbId, mediaType, "not_found", null);
      return null;
    }
    if (!response.ok) {
      await markImdb(tmdbId, mediaType, "error", null);
      return null;
    }
    const data = JSON.parse(response.body) as { imdb_id?: string | null };
    const imdbId = typeof data.imdb_id === "string" && /^tt\d{5,12}$/.test(data.imdb_id)
      ? data.imdb_id
      : null;
    if (!imdbId) {
      await markImdb(tmdbId, mediaType, "not_found", null);
      return null;
    }
    await markImdb(tmdbId, mediaType, "done", imdbId);
    return imdbId;
  } catch {
    await markImdb(tmdbId, mediaType, "error", null).catch(() => undefined);
    return null;
  }
}

async function markImdb(
  tmdbId: number,
  mediaType: "movie" | "tv",
  status: "done" | "not_found" | "error",
  imdbId: string | null,
): Promise<void> {
  await query(
    `UPDATE titles
     SET imdb_id = COALESCE($3, imdb_id),
         imdb_status = $4,
         imdb_checked_at = NOW()
     WHERE id = $1 AND media_type = $2`,
    [tmdbId, mediaType, imdbId, status],
  );
}
