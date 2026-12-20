import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const quotaMock = vi.hoisted(() => ({
  acquireProviderToken: vi.fn(),
  providerMediaAvailable: vi.fn(),
  reserveProviderRequest: vi.fn(),
  recordProviderResponse: vi.fn(),
  recordProviderMediaResponse: vi.fn(),
}));

vi.mock("../lib/provider-quota", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/provider-quota")>();
  return { ...actual, ...quotaMock };
});

import { fetchSkipdbApiEntry } from "../lib/skipdb";

const originalFetch = global.fetch;
beforeEach(() => {
  global.fetch = vi.fn();
  quotaMock.acquireProviderToken.mockReset();
  quotaMock.providerMediaAvailable.mockReset().mockResolvedValue(true);
  quotaMock.reserveProviderRequest.mockReset().mockResolvedValue("ok");
  quotaMock.recordProviderResponse.mockReset().mockResolvedValue(undefined);
  quotaMock.recordProviderMediaResponse.mockReset().mockResolvedValue(undefined);
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.restoreAllMocks();
});

describe("SkipDB API provider quota", () => {
  it("does not call the provider when no token was acquired", async () => {
    quotaMock.acquireProviderToken.mockResolvedValue(false);
    const result = await fetchSkipdbApiEntry(
      { imdbId: "tt1234567", mediaType: "series", season: 1, episode: 1, durationMs: 1_400_000 },
      550,
      "tv",
    );
    expect(result.status).toBe("rate_limited");
    expect(quotaMock.acquireProviderToken).toHaveBeenCalledWith(
      "skipdb_api",
      expect.any(Number),
      expect.any(Number),
      expect.objectContaining({ timeoutMs: expect.any(Number) }),
    );
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
