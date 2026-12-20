import { createHash } from "node:crypto";
import { query } from "./db";

/**
 * TheIntroDB: 30 requests / 10 seconds and 5,000 per day per caller.
 * The daily bucket resets at UTC midnight; provider_usage.day is UTC.
 */
export const INTRODB_DAILY_LIMIT = 5_000;
export const INTRODB_BACKGROUND_LIMIT = 500;
export const INTRODB_BUCKET_CAPACITY = 3;
export const INTRODB_REFILL_PER_SEC = 3;

/** SkipDB API: 120 requests / minute (used from P1). */
export const SKIPDB_API_CAPACITY = 2;
export const SKIPDB_API_REFILL_PER_SEC = 2;
export const SKIPDB_API_DAILY_LIMIT = 10_000;

export type ProviderReservation = "ok" | "exhausted" | "background_exhausted";
export type ProviderHealth = "ok" | "degraded" | "exhausted";

export interface ProviderUsageRow {
  provider: string;
  day: string;
  requests: number;
  backgroundRequests: number;
  exactHits: number;
  remaining: number | null;
  limit: number | null;
  resetAt: Date | null;
  updatedAt: Date;
}

/**
 * Provider reset headers are inconsistent: the same field can be a relative
 * number of seconds, an absolute Unix timestamp in seconds, or milliseconds.
 */
export function parseResetAt(value: string | null | undefined, nowMs: number = Date.now()): Date | null {
  if (value === null || value === undefined) return null;
  const raw = value.trim();
  if (!raw) return null;

  if (/[tT]/.test(raw) || /^\d{4}-\d{2}-\d{2}/.test(raw)) {
    const parsed = new Date(raw);
    return Number.isFinite(parsed.getTime()) ? parsed : null;
  }

  const numeric = Number(raw);
  if (!Number.isFinite(numeric) || numeric <= 0) return null;

  let timestampMs: number;
  if (numeric >= 1e12) timestampMs = numeric;
  else if (numeric >= 1e9) timestampMs = numeric * 1000;
  else timestampMs = nowMs + numeric * 1000;

  const date = new Date(timestampMs);
  return Number.isFinite(date.getTime()) ? date : null;
}

export function retryAfterSeconds(resetAt: Date | null, nowMs: number = Date.now()): number | null {
  if (!resetAt) return null;
  return Math.max(1, Math.ceil((resetAt.getTime() - nowMs) / 1000));
}

export function secondsUntilUtcMidnight(nowMs: number = Date.now()): number {
  const now = new Date(nowMs);
  const nextMidnight = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1);
  return Math.max(1, Math.ceil((nextMidnight - nowMs) / 1000));
}

export interface TokenBucketDecision {
  /** Tokens left after this decision. */
  tokens: number;
  /** 0 when a token was granted, otherwise the wait in milliseconds. */
  waitMs: number;
}

/**
 * Pure mirror of acquire_provider_token(). Kept separate so the window
 * boundary behaviour can be tested without a database.
 */
export function tokenBucketWaitMs(
  tokens: number,
  capacity: number,
  refillPerSec: number,
  elapsedMs: number,
): TokenBucketDecision {
  const safeCapacity = Math.max(0, capacity);
  const refilled = Math.min(
    safeCapacity,
    Math.max(0, tokens) + (Math.max(0, elapsedMs) / 1000) * Math.max(0, refillPerSec),
  );
  if (refillPerSec <= 0) return { tokens: refilled, waitMs: 1_000 };
  if (refilled >= 1) return { tokens: refilled - 1, waitMs: 0 };
  return { tokens: refilled, waitMs: Math.ceil(((1 - refilled) / refillPerSec) * 1_000) };
}

export function hashProviderKey(key: string): string {
  return createHash("sha256").update(key).digest("hex");
}

function headerInt(headers: Pick<Headers, "get">, ...names: string[]): number | null {
  for (const name of names) {
    const value = headers.get(name);
    if (value === null) continue;
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return Math.trunc(parsed);
  }
  return null;
}

function resetFromHeaders(headers: Pick<Headers, "get">): Date | null {
  return parseResetAt(headers.get("x-usagelimit-reset") ?? headers.get("x-ratelimit-reset"));
}

export interface ProviderQuotaOptions {
  /** Overall deadline for acquiring a token/quota slot. */
  timeoutMs?: number;
  signal?: AbortSignal;
}

export interface ProviderTokenResult {
  acquired: boolean;
  /** Estimated wait until the next token is available when not acquired. */
  retryAfterSec: number;
}

export function abortableSleep(ms: number, signal?: AbortSignal): Promise<boolean> {
  if (signal?.aborted) return Promise.resolve(false);
  if (ms <= 0) return Promise.resolve(true);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (completed: boolean) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      resolve(completed);
    };
    const onAbort = () => finish(false);
    const timer = setTimeout(() => finish(true), ms);
    timer.unref?.();
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

const DEFAULT_QUOTA_TIMEOUT_MS = 10_000;
const MAX_TOKEN_ATTEMPTS = 1_000;

/**
 * Acquire a provider token without holding a DB client during waits.
 * Returns the token decision plus an estimated retry delay instead of silently
 * succeeding after a fixed attempt count.
 */
export async function acquireProviderTokenWithRetryAfter(
  provider: string,
  capacity: number,
  refillPerSec: number,
  options: ProviderQuotaOptions = {},
): Promise<ProviderTokenResult> {
  const timeoutMs = Math.max(1, options.timeoutMs ?? DEFAULT_QUOTA_TIMEOUT_MS);
  const deadline = Date.now() + timeoutMs;
  let lastWaitSec = 0;

  for (let attempt = 0; attempt < MAX_TOKEN_ATTEMPTS; attempt += 1) {
    if (options.signal?.aborted) {
      return { acquired: false, retryAfterSec: Math.max(1, Math.ceil(lastWaitSec || 1)) };
    }
    const result = await query<{ wait_seconds: number }>(
      "SELECT acquire_provider_token($1,$2,$3) AS wait_seconds",
      [provider, capacity, refillPerSec],
    );
    const waitSeconds = Number(result.rows[0]?.wait_seconds ?? 0);
    if (!Number.isFinite(waitSeconds) || waitSeconds <= 0) {
      return { acquired: true, retryAfterSec: 0 };
    }
    lastWaitSec = waitSeconds;
    const remainingMs = deadline - Date.now();
    if (remainingMs <= 0) {
      return { acquired: false, retryAfterSec: Math.max(1, Math.ceil(waitSeconds)) };
    }
    const jitter = Math.floor(Math.random() * 50);
    const waitMs = Math.min(5_000, Math.max(25, Math.ceil(waitSeconds * 1_000) + jitter));
    if (waitMs >= remainingMs) {
      // Waiting for the refill would exceed the caller's request budget.
      return { acquired: false, retryAfterSec: Math.max(1, Math.ceil(waitSeconds)) };
    }
    const completed = await abortableSleep(waitMs, options.signal);
    if (!completed) {
      return { acquired: false, retryAfterSec: Math.max(1, Math.ceil(waitSeconds)) };
    }
  }
  return { acquired: false, retryAfterSec: Math.max(1, Math.ceil(lastWaitSec || 1)) };
}

export async function acquireProviderToken(
  provider: string,
  capacity: number,
  refillPerSec: number,
  options: ProviderQuotaOptions = {},
): Promise<boolean> {
  return (await acquireProviderTokenWithRetryAfter(provider, capacity, refillPerSec, options)).acquired;
}

/**
 * Fixed one-second distributed window shared by API replicas. Never holds a
 * query-pool client while waiting and gives up at the deadline/abort signal.
 */
export async function acquireDistributedQuota(
  provider: string,
  limit: number,
  options: ProviderQuotaOptions = {},
): Promise<boolean> {
  const timeoutMs = Math.max(1, options.timeoutMs ?? DEFAULT_QUOTA_TIMEOUT_MS);
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    if (options.signal?.aborted) return false;
    const result = await query<{ requests: number; window_started_at: string | Date }>(
      `INSERT INTO provider_rate_limits (provider,window_started_at,requests,updated_at)
       VALUES ($1,NOW(),1,NOW())
       ON CONFLICT (provider) DO UPDATE SET
         requests=CASE
           WHEN provider_rate_limits.window_started_at < NOW()-INTERVAL '1 second' THEN 1
           WHEN provider_rate_limits.requests < $2 THEN provider_rate_limits.requests+1
           ELSE provider_rate_limits.requests
         END,
         window_started_at=CASE
           WHEN provider_rate_limits.window_started_at < NOW()-INTERVAL '1 second' THEN NOW()
           ELSE provider_rate_limits.window_started_at
         END,
         updated_at=NOW()
       RETURNING requests,window_started_at`, [provider, limit],
    );
    const row = result.rows[0];
    if (!row || row.requests <= limit) return true;
    const elapsed = Date.now() - new Date(row.window_started_at).getTime();
    const remainingMs = deadline - Date.now();
    if (remainingMs <= 0) return false;
    const waitMs = Math.min(remainingMs, Math.max(25, Math.min(1_000, 1_000 - elapsed)));
    const completed = await abortableSleep(waitMs, options.signal);
    if (!completed) return false;
  }
}

export async function reserveProviderRequest(
  provider: string,
  options: { background?: boolean; dailyLimit?: number | null; backgroundLimit?: number | null } = {},
): Promise<ProviderReservation> {
  const result = await query<{ result: ProviderReservation }>(
    "SELECT reserve_provider_request($1,$2,$3,$4) AS result",
    [provider, options.background === true, options.dailyLimit ?? null, options.backgroundLimit ?? null],
  );
  return result.rows[0]?.result ?? "exhausted";
}

export async function recordProviderResponse(
  provider: string,
  headers: Pick<Headers, "get">,
): Promise<void> {
  const remaining = headerInt(headers, "x-usagelimit-remaining", "x-ratelimit-remaining");
  const limit = headerInt(headers, "x-usagelimit-limit", "x-ratelimit-limit");
  const resetAt = resetFromHeaders(headers);
  await query("SELECT record_provider_response($1,$2,$3,$4)", [provider, remaining, limit, resetAt]);
}

export async function providerMediaAvailable(
  provider: string,
  media: { tmdbId: number; season?: number | null; episode?: number | null },
): Promise<boolean> {
  const result = await query<{ remaining: number | null }>(
    `SELECT remaining
     FROM provider_usage_media
     WHERE provider = $1 AND tmdb_id = $2 AND season_number = $3 AND episode_number = $4
       AND day = (NOW() AT TIME ZONE 'UTC')::date`,
    [provider, media.tmdbId, media.season ?? 0, media.episode ?? 0],
  );
  const remaining = result.rows[0]?.remaining;
  return remaining === null || remaining === undefined || remaining > 0;
}

export async function recordProviderMediaResponse(
  provider: string,
  media: { tmdbId: number; season?: number | null; episode?: number | null },
  headers: Pick<Headers, "get">,
): Promise<void> {
  const remaining = headerInt(headers, "x-usagelimit-specificmedia-remaining");
  const limit = headerInt(headers, "x-usagelimit-specificmedia-limit");
  const resetAt = parseResetAt(headers.get("x-usagelimit-specificmedia-reset"));
  await query("SELECT record_provider_media_response($1,$2,$3,$4,$5,$6,$7)", [
    provider,
    media.tmdbId,
    media.season ?? 0,
    media.episode ?? 0,
    remaining,
    limit,
    resetAt,
  ]);
}

export async function getAvailableProviderKey(
  provider: string,
  keys: readonly string[],
): Promise<string | null> {
  if (keys.length === 0) return null;
  const hashes = keys.map(hashProviderKey);
  const result = await query<{ key_hash: string }>(
    `SELECT key_hash
     FROM provider_key_state
     WHERE provider = $1
       AND key_hash = ANY($2::text[])
       AND cooldown_until IS NOT NULL
       AND cooldown_until > NOW()`,
    [provider, hashes],
  );
  const cooling = new Set(result.rows.map((row) => row.key_hash));
  for (let index = 0; index < keys.length; index += 1) {
    if (!cooling.has(hashes[index])) return keys[index];
  }
  return null;
}

export async function markProviderKeyCooldown(
  provider: string,
  key: string,
  retryAfterSec: number,
  status = "rate_limited",
): Promise<void> {
  const seconds = Math.max(1, Math.floor(retryAfterSec));
  await query(
    `INSERT INTO provider_key_state (provider, key_hash, cooldown_until, last_status, updated_at)
     VALUES ($1, $2, NOW() + ($3::int * INTERVAL '1 second'), $4, NOW())
     ON CONFLICT (provider, key_hash) DO UPDATE SET
       cooldown_until = EXCLUDED.cooldown_until,
       last_status = EXCLUDED.last_status,
       updated_at = NOW()`,
    [provider, hashProviderKey(key), seconds, status],
  );
}

export async function clearProviderKeyCooldown(provider: string, key: string): Promise<void> {
  await query(
    `UPDATE provider_key_state
     SET cooldown_until = NULL, last_status = 'ok', updated_at = NOW()
     WHERE provider = $1 AND key_hash = $2`,
    [provider, hashProviderKey(key)],
  );
}

export function retryAfterFromHeaders(headers: Pick<Headers, "get">, fallbackSec = 60): number {
  const retryAfter = headers.get("retry-after");
  if (retryAfter) {
    const numeric = Number(retryAfter);
    if (Number.isFinite(numeric) && numeric > 0) return Math.ceil(numeric);
    const date = new Date(retryAfter);
    if (Number.isFinite(date.getTime())) {
      return Math.max(1, Math.ceil((date.getTime() - Date.now()) / 1000));
    }
  }
  return retryAfterSeconds(resetFromHeaders(headers)) ?? fallbackSec;
}

export async function readProviderUsage(providers?: readonly string[]): Promise<ProviderUsageRow[]> {
  const result = await query<{
    provider: string;
    day: string;
    requests: number;
    background_requests: number;
    exact_hits: number;
    remaining: number | null;
    request_limit: number | null;
    reset_at: Date | null;
    updated_at: Date;
  }>(
    `SELECT provider, day::text AS day, requests, background_requests, exact_hits, remaining,
            request_limit, reset_at, updated_at
     FROM provider_usage
     WHERE day = (NOW() AT TIME ZONE 'UTC')::date
       ${providers && providers.length > 0 ? "AND provider = ANY($1::text[])" : ""}
     ORDER BY provider`,
    providers && providers.length > 0 ? [providers] : [],
  );
  return result.rows.map((row) => ({
    provider: row.provider,
    day: row.day,
    requests: row.requests,
    backgroundRequests: row.background_requests,
    exactHits: row.exact_hits,
    remaining: row.remaining,
    limit: row.request_limit,
    resetAt: row.reset_at,
    updatedAt: row.updated_at,
  }));
}

export function providerUsageHealth(rows: readonly ProviderUsageRow[]): ProviderHealth {
  let degraded = false;
  for (const row of rows) {
    if (row.remaining !== null && row.remaining <= 0) return "exhausted";
    if (row.limit !== null && row.limit > 0) {
      if (row.remaining !== null && row.remaining <= Math.ceil(row.limit * 0.1)) degraded = true;
      if (row.requests >= Math.floor(row.limit * 0.9)) degraded = true;
    }
  }
  return degraded ? "degraded" : "ok";
}
