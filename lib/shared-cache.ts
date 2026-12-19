import { query, withClient } from "./db";
import { recordCacheMetric } from "./cache-metrics";

/**
 * Cache key epoch lets a release invalidate cached payload shapes without
 * flushing unrelated rows.  It is stored as a namespace suffix, so cache
 * invalidation patterns on `cache_key` keep working unchanged.
 */
export function cacheEpoch(): string {
  const raw = process.env.CACHE_EPOCH?.trim() || "1";
  const safe = raw.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 32);
  return safe || "1";
}

export function cacheNamespace(namespace: string): string {
  return `${namespace}@e${cacheEpoch()}`;
}

export interface CacheEntry<T> {
  payload: T;
  expiresAt: Date;
  stale: boolean;
}

export async function readSharedCacheEntry<T>(key: string, namespace: string): Promise<CacheEntry<T> | null> {
  const result = await query<{ payload: T; expires_at: Date | string; stale: boolean }>(
    `SELECT payload, expires_at, expires_at <= NOW() AS stale
     FROM api_response_cache
     WHERE cache_key=$1 AND namespace=$2`, [key, cacheNamespace(namespace)],
  );
  const row = result.rows[0];
  if (!row) return null;
  const expiresAt = row.expires_at instanceof Date ? row.expires_at : new Date(row.expires_at);
  return { payload: row.payload, expiresAt, stale: Boolean(row.stale) };
}

export async function readSharedCache<T>(key: string, namespace: string): Promise<T | null> {
  const result = await query<{ payload: T }>(
    `SELECT payload FROM api_response_cache
     WHERE cache_key=$1 AND namespace=$2 AND expires_at > NOW()`, [key, cacheNamespace(namespace)],
  );
  const payload = result.rows[0]?.payload ?? null;
  recordCacheMetric(namespace, payload === null ? "miss" : "hit");
  return payload;
}

/** Last known value even after expiry; used only as a stale-if-error fallback. */
export async function readSharedCacheAny<T>(key: string, namespace: string): Promise<T | null> {
  const result = await query<{ payload: T }>(
    `SELECT payload FROM api_response_cache
     WHERE cache_key=$1 AND namespace=$2`, [key, cacheNamespace(namespace)],
  );
  return result.rows[0]?.payload ?? null;
}

export async function writeSharedCache(key: string, namespace: string, payload: unknown, ttlSeconds: number) {
  // Spread expirations by ±10% so a burst of writes does not all expire in
  // the same minute and produce a synchronized cold-miss wave.
  const ttl = Math.max(1, Math.round(ttlSeconds * (0.9 + Math.random() * 0.2)));
  await query(
    `INSERT INTO api_response_cache (cache_key,namespace,payload,expires_at)
     VALUES ($1,$2,$3::jsonb,NOW()+($4 || ' seconds')::interval)
     ON CONFLICT (namespace,cache_key) DO UPDATE SET
       payload=EXCLUDED.payload,
       expires_at=EXCLUDED.expires_at, last_accessed_at=NOW()`,
    [key, cacheNamespace(namespace), JSON.stringify(payload), ttl],
  );
  recordCacheMetric(namespace, "write");
}

export async function withSharedSingleflight<T>(key: string, loader: () => Promise<T>) {
  return withClient(async (client) => {
    await client.query("SELECT pg_advisory_lock(hashtext($1))", [`kino-api:singleflight:${key}`]);
    try {
      return await loader();
    } finally {
      await client.query("SELECT pg_advisory_unlock(hashtext($1))", [`kino-api:singleflight:${key}`]);
    }
  });
}
