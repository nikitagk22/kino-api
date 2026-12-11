import { describe, expect, it, vi } from "vitest";
import { cachedEndpoint, type EndpointCacheDeps } from "../lib/endpoint-cache";

function deps(overrides: Partial<EndpointCacheDeps> = {}): EndpointCacheDeps {
  const store = new Map<string, unknown>();
  return {
    read: vi.fn(async <T>(key: string) => (store.has(key) ? store.get(key) as T : null)) as EndpointCacheDeps["read"],
    write: vi.fn(async (key: string, _namespace: string, value: unknown) => {
      store.set(key, value);
    }) as EndpointCacheDeps["write"],
    singleflight: vi.fn(async <T>(_key: string, loader: () => Promise<T>) => loader()) as EndpointCacheDeps["singleflight"],
    ...overrides,
  };
}

describe("endpoint cache", () => {
  it("serves a hit without calling the loader", async () => {
    const cache = deps();
    const loader = vi.fn(async () => ({ data: [1] }));
    await cachedEndpoint("k", "title", 60, loader, cache);
    const second = await cachedEndpoint("k", "title", 60, loader, cache);
    expect(second).toEqual({ data: [1] });
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it("loads, caches and single-flights a miss", async () => {
    const cache = deps();
    const loader = vi.fn(async () => ({ data: [2] }));
    const value = await cachedEndpoint("k", "title", 60, loader, cache);
    expect(value).toEqual({ data: [2] });
    expect(cache.singleflight).toHaveBeenCalledTimes(1);
    expect(cache.write).toHaveBeenCalledWith("k", "title", { data: [2] }, 60);
  });

  it("does not cache a null loader result", async () => {
    const cache = deps();
    const loader = vi.fn(async () => null);
    const value = await cachedEndpoint("k", "catalog", 60, loader, cache);
    expect(value).toBeNull();
    expect(cache.write).not.toHaveBeenCalled();
  });
});
