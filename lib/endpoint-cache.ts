import { readSharedCache, readSharedCacheAny, readSharedCacheEntry, withSharedSingleflight, writeSharedCache, type CacheEntry } from "./shared-cache";
import { recordCacheMetric } from "./cache-metrics";

export type Singleflight = <T>(key: string, loader: () => Promise<T>) => Promise<T>;
export type SharedSingleflight = <T>(key: string, loader: () => Promise<T>) => Promise<T>;

export interface EndpointCacheDeps {
  read: typeof readSharedCache;
  write: typeof writeSharedCache;
  singleflight: Singleflight;
  readEntry?: typeof readSharedCacheEntry;
  readAny?: <T>(key: string, namespace: string) => Promise<T | null>;
  sharedSingleflight?: SharedSingleflight;
  background?: (task: () => Promise<void>) => void;
}

export interface CachedEndpointOptions<T> {
  /** Serve an expired value when the loader fails (default: true). */
  staleIfError?: boolean;
  /** Serve an expired value immediately and rebuild in the background. */
  staleWhileRevalidate?: boolean;
  /** Rebuild in the background when remaining TTL falls under this fraction. */
  refreshAheadFraction?: number;
  /** Cache a null/undefined (or `isNegative`) result for this many seconds. */
  negativeTtlSeconds?: number;
  isNegative?: (value: T) => boolean;
  /** Coordinate the cold loader with other replicas using a Postgres advisory lock. */
  sharedSingleflight?: boolean;
}

export interface CachedEndpointResult<T> {
  value: T | null;
  stale: boolean;
  status: "hit" | "miss" | "stale" | "negative";
}

const NEGATIVE_KEY = "__kino_cache_negative__";

interface NegativeMarker {
  [NEGATIVE_KEY]: true;
}

function isNegativeMarker(value: unknown): value is NegativeMarker {
  return Boolean(value && typeof value === "object" && (value as Record<string, unknown>)[NEGATIVE_KEY] === true);
}

const inFlight = new Map<string, Promise<unknown>>();
const refreshing = new Set<string>();

/** Deduplicate a cold load inside one replica without holding a DB client. */
function processSingleflight<T>(key: string, loader: () => Promise<T>): Promise<T> {
  const existing = inFlight.get(key);
  if (existing) return existing as Promise<T>;
  const promise = loader().finally(() => {
    if (inFlight.get(key) === promise) inFlight.delete(key);
  });
  inFlight.set(key, promise);
  return promise;
}

const defaultDeps: EndpointCacheDeps = {
  read: readSharedCache,
  write: writeSharedCache,
  singleflight: processSingleflight,
  readEntry: readSharedCacheEntry,
  readAny: readSharedCacheAny,
  sharedSingleflight: withSharedSingleflight,
  background: (task) => {
    void task();
  },
};

function readFresh<T>(
  key: string,
  namespace: string,
  deps: EndpointCacheDeps,
): Promise<CacheEntry<T> | null> {
  if (deps.readEntry) {
    return deps.readEntry<T>(key, namespace).then((entry) => (entry && !entry.stale ? entry : null));
  }
  return deps.read<T>(key, namespace).then((value) => value === null
    ? null
    : { payload: value, expiresAt: new Date(Number.POSITIVE_INFINITY), stale: false });
}

async function readExpired<T>(
  key: string,
  namespace: string,
  deps: EndpointCacheDeps,
): Promise<CacheEntry<T> | null> {
  if (deps.readEntry) {
    const entry = await deps.readEntry<T>(key, namespace);
    return entry && entry.stale ? entry : null;
  }
  if (!deps.readAny) return null;
  const value = await deps.readAny<T>(key, namespace);
  return value === null ? null : { payload: value, expiresAt: new Date(0), stale: true };
}

function unpackFresh<T>(entry: CacheEntry<T>, namespace: string, status: CachedEndpointResult<T>["status"] = "hit"): CachedEndpointResult<T> {
  if (isNegativeMarker(entry.payload)) {
    recordCacheMetric(namespace, "negative");
    return { value: null, stale: false, status: "negative" };
  }
  recordCacheMetric(namespace, "hit");
  return { value: entry.payload, stale: false, status };
}

function scheduleRefresh<T>(
  key: string,
  namespace: string,
  ttlSeconds: number,
  loader: () => Promise<T>,
  deps: EndpointCacheDeps,
  options: CachedEndpointOptions<T>,
  expectedExpiry: number,
): void {
  const refreshKey = `${namespace}:${key}`;
  if (refreshing.has(refreshKey)) return;
  refreshing.add(refreshKey);
  const task = async () => {
    try {
      const run = options.sharedSingleflight && deps.sharedSingleflight
        ? <R>(work: () => Promise<R>) => deps.sharedSingleflight!( `refresh:${namespace}:${key}:${expectedExpiry}`, work)
        : <R>(work: () => Promise<R>) => deps.singleflight(`refresh:${namespace}:${key}`, work);
      await run(async () => {
        const current = deps.readEntry ? await deps.readEntry<T>(key, namespace) : null;
        if (current && current.expiresAt.getTime() !== expectedExpiry) return;
        const value = await loader();
        if ((value === null || value === undefined || options.isNegative?.(value)) && options.negativeTtlSeconds && options.negativeTtlSeconds > 0) {
          await deps.write(key, namespace, { [NEGATIVE_KEY]: true } as T, options.negativeTtlSeconds);
        } else if (value !== null && value !== undefined) {
          await deps.write(key, namespace, value, ttlSeconds);
        }
        recordCacheMetric(namespace, "refresh");
      });
    } catch {
      recordCacheMetric(namespace, "refreshError");
    } finally {
      refreshing.delete(refreshKey);
    }
  };
  const runner = deps.background ?? ((work) => { void work(); });
  runner(task);
}

export async function getCachedEndpoint<T>(
  key: string,
  namespace: string,
  ttlSeconds: number,
  loader: () => Promise<T>,
  deps: EndpointCacheDeps = defaultDeps,
  options: CachedEndpointOptions<T> = {},
): Promise<CachedEndpointResult<T>> {
  const opts: CachedEndpointOptions<T> = { staleIfError: true, ...options };
  const fresh = await readFresh<T>(key, namespace, deps);
  if (fresh) {
    if (
      !isNegativeMarker(fresh.payload)
      && opts.refreshAheadFraction
      && opts.refreshAheadFraction > 0
      && Number.isFinite(fresh.expiresAt.getTime())
    ) {
      const remaining = fresh.expiresAt.getTime() - Date.now();
      if (remaining <= ttlSeconds * 1000 * opts.refreshAheadFraction) {
        scheduleRefresh(key, namespace, ttlSeconds, loader, deps, opts, fresh.expiresAt.getTime());
      }
    }
    return unpackFresh(fresh, namespace);
  }

  const expired = await readExpired<T>(key, namespace, deps);
  const usableExpired = expired && !isNegativeMarker(expired.payload) ? expired : null;
  if (usableExpired && opts.staleWhileRevalidate) {
    scheduleRefresh(key, namespace, ttlSeconds, loader, deps, opts, usableExpired.expiresAt.getTime());
    recordCacheMetric(namespace, "stale");
    return { value: usableExpired.payload, stale: true, status: "stale" };
  }

  const loadAndStore = async (): Promise<CachedEndpointResult<T>> => {
    const value = await loader();
    const negative = value === null || value === undefined || Boolean(opts.isNegative?.(value));
    if (negative && opts.negativeTtlSeconds && opts.negativeTtlSeconds > 0) {
      await deps.write(key, namespace, { [NEGATIVE_KEY]: true } as T, opts.negativeTtlSeconds);
      recordCacheMetric(namespace, "negative");
      return { value: null, stale: false, status: "negative" };
    }
    if (value !== null && value !== undefined) {
      await deps.write(key, namespace, value, ttlSeconds);
    }
    recordCacheMetric(namespace, "miss");
    return { value: value ?? null, stale: false, status: "miss" };
  };

  const withSharedLock = async (): Promise<CachedEndpointResult<T>> => {
    const cached = await readFresh<T>(key, namespace, deps);
    if (cached) return unpackFresh(cached, namespace);
    return loadAndStore();
  };

  const runLoader = async (): Promise<CachedEndpointResult<T>> => deps.singleflight(`cache:${namespace}:${key}`, async () => {
    const cached = await readFresh<T>(key, namespace, deps);
    if (cached) return unpackFresh(cached, namespace);
    if (opts.sharedSingleflight && deps.sharedSingleflight) {
      return deps.sharedSingleflight(`cache:${namespace}:${key}`, withSharedLock);
    }
    return loadAndStore();
  });

  try {
    return await runLoader();
  } catch (error) {
    if (opts.staleIfError) {
      const fallback = usableExpired ?? await readExpired<T>(key, namespace, deps);
      if (fallback && !isNegativeMarker(fallback.payload)) {
        recordCacheMetric(namespace, "staleError");
        return { value: fallback.payload, stale: true, status: "stale" };
      }
    }
    recordCacheMetric(namespace, "error");
    throw error;
  }
}

/**
 * Backwards-compatible read-through cache for stable endpoint payloads.
 * New endpoint code should use `getCachedEndpoint` to observe stale/negative
 * states; existing callers keep their `T` return type.
 */
export async function cachedEndpoint<T>(
  key: string,
  namespace: string,
  ttlSeconds: number,
  loader: () => Promise<T>,
  deps: EndpointCacheDeps = defaultDeps,
  options: CachedEndpointOptions<T> = {},
): Promise<T> {
  const result = await getCachedEndpoint(key, namespace, ttlSeconds, loader, deps, options);
  return result.value as T;
}
