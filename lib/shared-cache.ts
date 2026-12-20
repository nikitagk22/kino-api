import { Client } from "pg";
import { query } from "./db";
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

export interface SharedSingleflightOptions {
  /** Maximum time to wait for another replica holding the advisory lock. */
  waitTimeoutMs?: number;
  /** Delay between non-blocking advisory lock attempts. */
  retryDelayMs?: number;
  /** Connection timeout for the dedicated lock connection. */
  connectionTimeoutMs?: number;
}

function boundedEnvNumber(name: string, fallback: number, min: number, max: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.min(max, Math.max(min, Math.round(parsed)));
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, Math.max(1, ms)));
}

const localInFlight = new Map<string, Promise<unknown>>();
let activeLockClients = 0;

async function openLockClient(connectionTimeoutMs: number): Promise<Client | null> {
  const connectionString = process.env.DATABASE_URL;
  if (!connectionString) return null;
  const client = new Client({
    connectionString,
    connectionTimeoutMillis: connectionTimeoutMs,
    query_timeout: Math.max(5_000, connectionTimeoutMs + 1_000),
    application_name: "kino-api-singleflight-lock",
  });
  // The active loader may take longer than the connection timeout; a dropped
  // lock connection must not become an unhandled EventEmitter error.
  client.on("error", () => undefined);
  try {
    await client.connect();
    return client;
  } catch {
    await client.end().catch(() => undefined);
    return null;
  }
}

export interface AdvisoryLockSession {
  unlock(): Promise<void>;
  end(): Promise<void>;
}

export type AdvisoryLockOutcome =
  | { status: "acquired"; session: AdvisoryLockSession }
  | { status: "busy" }
  | { status: "unavailable" };

/**
 * Try to acquire a session advisory lock on a dedicated connection. Distinguish
 * a lock held elsewhere ("busy") from an unavailable lock connection/slot
 * ("unavailable") so callers can deduplicate locally and still serve requests
 * when the auxiliary lock connection cannot be established.
 */
export async function tryAcquireAdvisoryLockDetailed(
  name: string,
  options: { connectionTimeoutMs?: number } = {},
): Promise<AdvisoryLockOutcome> {
  const connectionTimeoutMs = options.connectionTimeoutMs
    ?? boundedEnvNumber("ADVISORY_LOCK_CONNECT_MS", 500, 100, 10_000);
  const maxLockClients = boundedEnvNumber("ADVISORY_LOCK_MAX_CONNECTIONS", 8, 1, 32);
  if (activeLockClients >= maxLockClients) return { status: "unavailable" };
  activeLockClients += 1;
  const client = await openLockClient(connectionTimeoutMs);
  if (!client) {
    activeLockClients = Math.max(0, activeLockClients - 1);
    return { status: "unavailable" };
  }
  let locked = false;
  let queryFailed = false;
  try {
    const result = await client.query<{ locked: boolean }>(
      "SELECT pg_try_advisory_lock(hashtext($1)) AS locked",
      [name],
    );
    locked = Boolean(result.rows[0]?.locked);
  } catch {
    queryFailed = true;
  }
  if (!locked) {
    await client.end().catch(() => undefined);
    activeLockClients = Math.max(0, activeLockClients - 1);
    return { status: queryFailed ? "unavailable" : "busy" };
  }
  let finished = false;
  const finish = async (unlock: boolean) => {
    if (finished) return;
    finished = true;
    if (unlock) {
      try {
        await client.query("SELECT pg_advisory_unlock(hashtext($1))", [name]);
      } catch {
        // Closing the session releases the lock as well.
      }
    }
    await client.end().catch(() => undefined);
    activeLockClients = Math.max(0, activeLockClients - 1);
  };
  return {
    status: "acquired",
    session: {
      unlock: () => finish(true),
      end: () => finish(false),
    },
  };
}

export async function tryAcquireAdvisoryLock(
  name: string,
  options: { connectionTimeoutMs?: number } = {},
): Promise<AdvisoryLockSession | null> {
  const outcome = await tryAcquireAdvisoryLockDetailed(name, options);
  return outcome.status === "acquired" ? outcome.session : null;
}

/**
 * Cross-replica singleflight without borrowing a client from the main query
 * pool. The advisory lock lives on a short-lived dedicated connection, so the
 * loader can freely use the pool (including nested Promise.all queries) and a
 * burst of cold requests cannot exhaust DB_POOL_MAX and deadlock itself.
 */
export async function withSharedSingleflight<T>(
  key: string,
  loader: () => Promise<T>,
  options: SharedSingleflightOptions = {},
): Promise<T> {
  const existing = localInFlight.get(key);
  if (existing) return existing as Promise<T>;

  const promise = (async () => {
    const lockName = `kino-api:singleflight:${key}`;
    const retryDelayMs = options.retryDelayMs
      ?? boundedEnvNumber("SHARED_SINGLEFLIGHT_RETRY_MS", 50, 5, 1_000);
    const waitTimeoutMs = options.waitTimeoutMs
      ?? boundedEnvNumber("SHARED_SINGLEFLIGHT_WAIT_MS", 10_000, 50, 60_000);
    const connectionTimeoutMs = options.connectionTimeoutMs
      ?? boundedEnvNumber("SHARED_SINGLEFLIGHT_CONNECT_MS", 1_000, 100, 10_000);
    const deadline = Date.now() + waitTimeoutMs;
    const maxLockClients = boundedEnvNumber("SHARED_SINGLEFLIGHT_MAX_CONNECTIONS", 4, 1, 32);
    if (activeLockClients >= maxLockClients) {
      // Bound the extra connections used for cross-replica locks; local
      // singleflight still deduplicates concurrent callers in this process.
      return loader();
    }
    activeLockClients += 1;
    let client: Client | null = null;
    try {
      client = await openLockClient(connectionTimeoutMs);
      if (!client) {
        // Local singleflight still deduplicates this process; a lock
        // connection outage must not turn a cache miss into a request failure.
        return await loader();
      }

      let locked = false;
      try {
        while (true) {
          try {
            const result = await client.query<{ locked: boolean }>(
              "SELECT pg_try_advisory_lock(hashtext($1)) AS locked",
              [lockName],
            );
            locked = Boolean(result.rows[0]?.locked);
          } catch {
            break;
          }
          if (locked) break;
          const remaining = deadline - Date.now();
          if (remaining <= 0) break;
          await sleep(Math.min(retryDelayMs, remaining));
        }
        // If another replica is still rebuilding after the bounded wait, serve
        // via the loader's own cache re-check instead of blocking forever.
        return await loader();
      } finally {
        if (locked) {
          try {
            await client.query("SELECT pg_advisory_unlock(hashtext($1))", [lockName]);
          } catch {
            // Ending the connection releases a session advisory lock as well.
          }
        }
        await client.end().catch(() => undefined);
      }
    } finally {
      activeLockClients = Math.max(0, activeLockClients - 1);
    }
  })();

  localInFlight.set(key, promise);
  try {
    return await promise;
  } finally {
    if (localInFlight.get(key) === promise) localInFlight.delete(key);
  }
}
