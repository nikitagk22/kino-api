import { afterEach, describe, expect, it, vi } from "vitest";
import {
  cachedEndpoint,
  getCachedEndpoint,
  type CachedEndpointOptions,
  type EndpointCacheDeps,
} from "../lib/endpoint-cache";
import type { CacheEntry } from "../lib/shared-cache";
import { cacheNamespace } from "../lib/shared-cache";

function makeDeps(entries: Map<string, CacheEntry<unknown>> = new Map()) {
  const writes: Array<{ key: string; namespace: string; value: unknown; ttl: number }> = [];
  const deps = {
    read: vi.fn(async (key: string) => {
      const entry = entries.get(key);
      return entry && !entry.stale ? entry.payload : null;
    }),
    write: vi.fn(async (key: string, namespace: string, value: unknown, ttl: number) => {
      writes.push({ key, namespace, value, ttl });
      entries.set(key, {
        payload: value,
        expiresAt: new Date(Date.now() + ttl * 1000),
        stale: false,
      });
    }),
    singleflight: vi.fn(async (_key: string, loader: () => Promise<unknown>) => loader()),
    readEntry: vi.fn(async (key: string) => entries.get(key) ?? null),
    readAny: vi.fn(async (key: string) => entries.get(key)?.payload ?? null),
    background: vi.fn((task: () => Promise<void>) => { void task(); }),
  } as unknown as EndpointCacheDeps;
  return { deps, entries, writes };
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("endpoint cache policies", () => {
  it("serves stale data when the loader fails and stale-if-error is enabled", async () => {
    const entries = new Map<string, CacheEntry<unknown>>([
      ["k", { payload: { data: [1] }, expiresAt: new Date(Date.now() - 1000), stale: true }],
    ]);
    const { deps } = makeDeps(entries);
    const loader = vi.fn(async () => { throw new Error("TMDB down"); });
    const result = await getCachedEndpoint("k", "tmdb-collection", 60, loader, deps, { staleIfError: true });
    expect(result).toMatchObject({ value: { data: [1] }, stale: true, status: "stale" });
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it("serves stale immediately with stale-while-revalidate and refreshes in background", async () => {
    const entries = new Map<string, CacheEntry<unknown>>([
      ["k", { payload: { data: ["old"] }, expiresAt: new Date(Date.now() - 1000), stale: true }],
    ]);
    let pendingTask: (() => Promise<void>) | null = null;
    const { deps, writes } = makeDeps(entries);
    deps.background = vi.fn((task: () => Promise<void>) => { pendingTask = task; });
    const loader = vi.fn(async () => ({ data: ["new"] }));
    const result = await getCachedEndpoint("k", "ns", 60, loader, deps, { staleWhileRevalidate: true });
    expect(result).toMatchObject({ value: { data: ["old"] }, stale: true, status: "stale" });
    expect(loader).not.toHaveBeenCalled();
    expect(pendingTask).not.toBeNull();
    await pendingTask!();
    expect(loader).toHaveBeenCalledTimes(1);
    expect(writes.at(-1)?.value).toEqual({ data: ["new"] });
    expect(writes.at(-1)?.ttl).toBe(60);
  });

  it("caches a negative result when negativeTtlSeconds is set and returns it on the next call", async () => {
    const { deps, writes } = makeDeps();
    const loader = vi.fn(async () => null as { data: string[] } | null);
    const first = await getCachedEndpoint("k", "tmdb-collection", 60, loader, deps, { negativeTtlSeconds: 300 });
    expect(first).toMatchObject({ value: null, status: "negative" });
    const second = await getCachedEndpoint("k", "tmdb-collection", 60, loader, deps, { negativeTtlSeconds: 300 });
    expect(second).toMatchObject({ value: null, status: "negative" });
    expect(loader).toHaveBeenCalledTimes(1);
    expect(writes[0]?.ttl).toBe(300);
  });

  it("does not cache null without negativeTtlSeconds", async () => {
    const { deps, writes } = makeDeps();
    const loader = vi.fn(async () => null);
    await cachedEndpoint("k", "catalog", 60, loader, deps);
    expect(writes).toHaveLength(0);
  });

  it("triggers refresh-ahead near the expiry and still serves the fresh hit", async () => {
    const entries = new Map<string, CacheEntry<unknown>>([
      ["k", { payload: { data: ["fresh"] }, expiresAt: new Date(Date.now() + 2000), stale: false }],
    ]);
    const { deps, writes } = makeDeps(entries);
    deps.background = vi.fn((task: () => Promise<void>) => { void task(); });
    const loader = vi.fn(async () => ({ data: ["rebuilt"] }));
    const result = await getCachedEndpoint("k", "ns", 100, loader, deps, { refreshAheadFraction: 0.2 });
    expect(result).toMatchObject({ value: { data: ["fresh"] }, stale: false, status: "hit" });
    await vi.waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    expect(writes.at(-1)?.value).toEqual({ data: ["rebuilt"] });
  });

  it("does not refresh-ahead a fresh negative cache marker", async () => {
    const { deps, writes } = makeDeps();
    const background = vi.fn((task: () => Promise<void>) => { void task(); });
    deps.background = background;
    const loader = vi.fn(async () => null as { data: string[] } | null);
    const first = await getCachedEndpoint("k", "tmdb-collection", 21600, loader, deps, {
      negativeTtlSeconds: 300,
      refreshAheadFraction: 0.2,
    });
    expect(first.status).toBe("negative");
    expect(writes).toHaveLength(1);
    const second = await getCachedEndpoint("k", "tmdb-collection", 21600, loader, deps, {
      negativeTtlSeconds: 300,
      refreshAheadFraction: 0.2,
    });
    expect(second.status).toBe("negative");
    expect(loader).toHaveBeenCalledTimes(1);
    expect(background).not.toHaveBeenCalled();
  });

  it("namespaces process singleflight keys by namespace", async () => {
    const { deps, entries } = makeDeps();
    const seen: string[] = [];
    deps.singleflight = vi.fn(async (key: string, work: () => Promise<unknown>) => {
      seen.push(key);
      return work();
    }) as unknown as EndpointCacheDeps["singleflight"];
    const loader = vi.fn(async () => ({ data: [1] }));
    await getCachedEndpoint("same", "ns-a", 60, loader, deps);
    entries.clear();
    await getCachedEndpoint("same", "ns-b", 60, loader, deps);
    expect(seen).toEqual(["cache:ns-a:same", "cache:ns-b:same"]);
  });

  it("uses the shared singleflight dependency when requested", async () => {
    const { deps } = makeDeps();
    const shared = vi.fn(async <T>(_key: string, work: () => Promise<T>) => work());
    deps.sharedSingleflight = shared as EndpointCacheDeps["sharedSingleflight"];
    const loader = vi.fn(async () => ({ data: [1] }));
    await getCachedEndpoint("k", "ns", 60, loader, deps, { sharedSingleflight: true });
    expect(shared).toHaveBeenCalledTimes(1);
    expect(String(shared.mock.calls[0][0])).toContain("ns");
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it("versions cache namespaces with CACHE_EPOCH", () => {
    vi.stubEnv("CACHE_EPOCH", "");
    expect(cacheNamespace("title")).toBe("title@e1");
    vi.stubEnv("CACHE_EPOCH", "7");
    expect(cacheNamespace("title")).toBe("title@e7");
    vi.stubEnv("CACHE_EPOCH", "bad/value");
    expect(cacheNamespace("title")).toBe("title@ebad_value");
  });
});
