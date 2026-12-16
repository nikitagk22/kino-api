import { query, withClient } from "./db";

export async function readSharedCache<T>(key: string, namespace: string): Promise<T | null> {
  const result = await query<{ payload: T }>(
    `SELECT payload FROM api_response_cache
     WHERE cache_key=$1 AND namespace=$2 AND expires_at > NOW()`, [key, namespace],
  );
  return result.rows[0]?.payload ?? null;
}

/** Last known value even after expiry; used only as a stale-if-error fallback. */
export async function readSharedCacheAny<T>(key: string, namespace: string): Promise<T | null> {
  const result = await query<{ payload: T }>(
    `SELECT payload FROM api_response_cache
     WHERE cache_key=$1 AND namespace=$2`, [key, namespace],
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
    [key, namespace, JSON.stringify(payload), ttl],
  );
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
