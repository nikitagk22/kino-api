import { readSharedCache, writeSharedCache } from "./shared-cache";

export type Singleflight = <T>(key: string, loader: () => Promise<T>) => Promise<T>;

export interface EndpointCacheDeps {
  read: typeof readSharedCache;
  write: typeof writeSharedCache;
  singleflight: Singleflight;
}

const inFlight = new Map<string, Promise<unknown>>();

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
};

/**
 * Read-through cache for stable endpoint payloads. A miss is single-flighted
 * across replicas and the cache is checked again after the lock is acquired,
 * so a second replica does not repeat the same expensive query.
 */
export async function cachedEndpoint<T>(
  key: string,
  namespace: string,
  ttlSeconds: number,
  loader: () => Promise<T>,
  deps: EndpointCacheDeps = defaultDeps,
): Promise<T> {
  const cached = await deps.read<T>(key, namespace);
  if (cached !== null) return cached;
  const value = await deps.singleflight(key, async () => {
    const fresh = await deps.read<T>(key, namespace);
    return fresh !== null ? fresh : loader();
  });
  // readSharedCache treats null as a miss, so writing null would re-run the
  // loader and rewrite the same row on every request.
  if (value !== null && value !== undefined) {
    await deps.write(key, namespace, value, ttlSeconds);
  }
  return value;
}
