import { describe, expect, it } from "vitest";
import {
  parseResetAt,
  retryAfterSeconds,
  secondsUntilUtcMidnight,
  tokenBucketWaitMs,
} from "../lib/provider-quota";
import {
  attributeSkipMarkerSources,
  canonicalSkipProvider,
  completedProviderMarkers,
  emptySkipFlags,
  entryAtDuration,
  hasAnyMarker,
  legacyProviderEntries,
  mergeSkipMarkers,
  normalizeProviderStatus,
  normalizeSkipMarkers,
  parseAniSkipPayload,
  parseIntroDbAppPayload,
  parseIntroDbPayload,
  parseSkipProviders,
  providerStatuses,
  resolveIntroDbDuration,
  resolveSkipStatus,
  sanitizeSkipMarkers,
  selectSkipCut,
  shouldFetchSkipProvider,
  validateSkipSegment,
  type SkipMarkers,
  type SkipProviderEntry,
} from "../lib/skip-markers";

const fullMarkers: SkipMarkers = {
  introStart: 80,
  introEnd: 170,
  recapStart: 0,
  recapEnd: 60,
  creditsStart: 1300,
  creditsEnd: 1400,
  previewStart: 1410,
  previewEnd: 1450,
};

function done(markers: Partial<SkipMarkers>, updatedAt: Date | null = null): SkipProviderEntry {
  return { status: "done", markers: normalizeSkipMarkers(markers), updatedAt };
}

describe("skip marker provider parsing", () => {
  it("defaults to auto when providers is omitted or empty", () => {
    expect(parseSkipProviders(null)).toEqual({ mode: "auto" });
    expect(parseSkipProviders(undefined)).toEqual({ mode: "auto" });
    expect(parseSkipProviders("")).toEqual({ mode: "auto" });
    expect(parseSkipProviders("   ")).toEqual({ mode: "auto" });
    expect(parseSkipProviders("auto")).toEqual({ mode: "auto" });
    expect(parseSkipProviders("AUTO")).toEqual({ mode: "auto" });
  });

  it("accepts known providers, trims values and removes duplicates", () => {
    expect(parseSkipProviders("theintrodb")).toEqual({ mode: "explicit", providers: ["theintrodb"] });
    expect(parseSkipProviders("aniskip")).toEqual({ mode: "explicit", providers: ["aniskip"] });
    expect(parseSkipProviders("introdb,aniskip")).toEqual({ mode: "explicit", providers: ["theintrodb", "aniskip"] });
    expect(parseSkipProviders(" aniskip , introdb ")).toEqual({ mode: "explicit", providers: ["aniskip", "theintrodb"] });
    expect(parseSkipProviders("introdb,introdb")).toEqual({ mode: "explicit", providers: ["theintrodb"] });
    expect(parseSkipProviders("all")).toEqual({ mode: "explicit", providers: ["theintrodb", "introdb_app", "aniskip"] });
    expect(parseSkipProviders("introdb_app")).toEqual({ mode: "explicit", providers: ["introdb_app"] });
    expect(parseSkipProviders("introdb.app")).toEqual({ mode: "explicit", providers: ["introdb_app"] });
  });

  it("rejects unknown providers and mixed auto values", () => {
    expect(parseSkipProviders("tmdb")).toBeNull();
    expect(parseSkipProviders("introdb,tmdb")).toBeNull();
    expect(parseSkipProviders("introdb,")).toBeNull();
    expect(parseSkipProviders(",")).toBeNull();
    expect(parseSkipProviders("auto,introdb")).toBeNull();
    expect(parseSkipProviders("introdb,all")).toBeNull();
  });

  it("normalizes provider statuses from database rows", () => {
    expect(normalizeProviderStatus("done")).toBe("done");
    expect(normalizeProviderStatus("not_found")).toBe("not_found");
    expect(normalizeProviderStatus("rate_limited")).toBe("rate_limited");
    expect(normalizeProviderStatus("error")).toBe("error");
    expect(normalizeProviderStatus("skipped")).toBe("skipped");
    expect(normalizeProviderStatus("unavailable")).toBe("unavailable");
    expect(normalizeProviderStatus("pending")).toBe("pending");
    expect(normalizeProviderStatus("unknown")).toBeNull();
  });
});

describe("skip marker normalization", () => {
  it("normalizes numeric fields and rejects non-numeric values", () => {
    expect(normalizeSkipMarkers(null)).toBeNull();
    expect(normalizeSkipMarkers({
      introStart: 12.5,
      introEnd: Number.NaN,
      recapStart: "10" as unknown as number,
      previewEnd: 42,
    })).toEqual({
      introStart: 12.5,
      introEnd: null,
      recapStart: null,
      recapEnd: null,
      creditsStart: null,
      creditsEnd: null,
      previewStart: null,
      previewEnd: 42,
    });
  });

  it("requires a complete interval, except open-ended credits/preview", () => {
    expect(hasAnyMarker(null)).toBe(false);
    expect(hasAnyMarker({})).toBe(false);
    expect(hasAnyMarker(normalizeSkipMarkers({}))).toBe(false);
    expect(hasAnyMarker({ introStart: 0 })).toBe(false);
    expect(hasAnyMarker({ creditsEnd: 0 })).toBe(false);
    expect(hasAnyMarker({ recapStart: 10, recapEnd: 20 })).toBe(true);
    expect(hasAnyMarker({ creditsStart: 1300, creditsEnd: null })).toBe(true);
  });

  it("ignores zero-length, inverted and incomplete intervals", () => {
    expect(hasAnyMarker({ recapStart: 0, recapEnd: 0 })).toBe(false);
    expect(hasAnyMarker({ introStart: 50, introEnd: 50 })).toBe(false);
    expect(hasAnyMarker({ introStart: 60, introEnd: 50 })).toBe(false);
    expect(hasAnyMarker({ introStart: -1, introEnd: 50 })).toBe(false);
    expect(hasAnyMarker({ introStart: 0, introEnd: null })).toBe(false);
  });
});

describe("provider payload parsing and validation", () => {
  it("maps the legacy introdb name to the canonical TheIntroDB provider", () => {
    expect(canonicalSkipProvider("introdb")).toBe("theintrodb");
    expect(canonicalSkipProvider("theintrodb")).toBe("theintrodb");
    expect(canonicalSkipProvider("introdb_app")).toBe("introdb_app");
  });

  it("keeps every TheIntroDB credits interval and selects the plausible one", () => {
    const parsed = parseIntroDbPayload({
      credits: [
        { start_ms: 291_000, end_ms: 307_000 },
        { start_ms: 2_786_722, end_ms: null },
      ],
    }, 2_820_000);

    expect(parsed.markers?.creditsStart).toBeCloseTo(2786.722);
    expect(parsed.markers?.creditsEnd).toBeNull();
    expect(parsed.variants).toHaveLength(2);
    expect(parsed.variants.find((variant) => variant.start === 291)?.rejected).toContain("first half");
    expect(parsed.variants.find((variant) => variant.start > 2786)?.selected).toBe(true);
  });

  it("turns a 0-0 sentinel into noIntro/noRecap flags instead of a marker", () => {
    const parsed = parseIntroDbPayload({ recap: [{ start_ms: 0, end_ms: 0 }] });
    expect(parsed.markers).toBeNull();
    expect(parsed.flags.noRecap).toBe(true);
  });

  it("distinguishes an explicit null start from a missing start", () => {
    const explicitNull = parseIntroDbPayload({ intro: [{ start_ms: null, end_ms: 90_000 }] }, 1_440_000);
    expect(explicitNull.markers?.introStart).toBe(0);
    expect(explicitNull.markers?.introEnd).toBe(90);

    const missing = parseIntroDbPayload({ intro: [{ end_ms: 90_000 }] }, 1_440_000);
    expect(missing.markers).toBeNull();
  });

  it("chooses the AniSkip cut matching the requested duration", () => {
    const parsed = parseAniSkipPayload({
      found: true,
      results: [
        { interval: { startTime: 28.783, endTime: 118.783 }, skipType: "op", episodeLength: 1500.04 },
        { interval: { startTime: 310.571, endTime: 400.571 }, skipType: "op", episodeLength: 1443.984 },
        { interval: { startTime: 1396.006, endTime: 1434 }, skipType: "ed", episodeLength: 1434.985 },
      ],
    }, 1_440_000);

    expect(parsed.markers?.introStart).toBe(310.571);
    expect(parsed.markers?.creditsStart).toBe(1396.006);
  });

  it("rejects implausible credits in the first half of an episode", () => {
    expect(validateSkipSegment("credits", 0, 64.959, 2_820_000)).toContain("first half");
  });

  it("rejects an intro that ends after the middle of an episode", () => {
    expect(validateSkipSegment("intro", 10, 170, 300_000)).toContain("middle");
    expect(validateSkipSegment("intro", 10, 140, 300_000)).toBeNull();
  });

  it("drops credits that overlap an intro", () => {
    const parsed = parseIntroDbPayload({
      intro: [{ start_ms: 290_858, end_ms: 311_363 }],
      credits: [{ start_ms: 291_000, end_ms: 307_000 }],
    }, 2_820_000);
    expect(parsed.markers?.introStart).toBeCloseTo(290.858);
    expect(parsed.markers?.creditsStart).toBeNull();
    expect(parsed.variants.find((variant) => variant.segment === "credits")?.selected).toBe(false);
  });

  it("sanitizes legacy stored boundaries before returning them", () => {
    expect(sanitizeSkipMarkers({ creditsStart: 1443, creditsEnd: 0 }, 2_820_000)).toMatchObject({
      creditsStart: null,
      creditsEnd: null,
    });
  });
});

describe("IntroDB.app and cut selection", () => {
  it("parses IntroDB.app live segments and no_* flags", () => {
    const parsed = parseIntroDbAppPayload({
      intro: { start_sec: 60, end_sec: 150, confidence: 0.9, submission_count: 3, updated_at: "2026-11-01T00:00:00.000Z" },
      recap: null,
      outro: { start_sec: 1300, end_sec: 1400, confidence: 0.8, updated_at: "2026-11-02T00:00:00.000Z" },
      no_intro: false,
      no_recap: true,
      no_outro: false,
    }, 1_440_000);

    expect(parsed.status).toBe("done");
    expect(parsed.markers).toMatchObject({ introStart: 60, introEnd: 150, creditsStart: 1300, creditsEnd: 1400 });
    expect(parsed.flags.noRecap).toBe(true);
    expect(parsed.confidence).toBe(0.9);
    expect(parsed.sourceUpdatedAt?.toISOString()).toBe("2026-11-02T00:00:00.000Z");
  });

  it("selects the cut matching the requested duration", () => {
    const cut = (durationMs: number, start: number) => ({
      durationMs,
      markers: { introStart: start, introEnd: start + 10, recapStart: null, recapEnd: null, creditsStart: null, creditsEnd: null, previewStart: null, previewEnd: null },
      variants: [],
      flags: emptySkipFlags(),
      confidence: null,
      sourceUpdatedAt: null,
      updatedAt: null,
    });
    const entry: SkipProviderEntry = {
      status: "done",
      markers: null,
      updatedAt: null,
      cuts: [cut(1_440_000, 10), cut(1_500_000, 30)],
    };

    expect(selectSkipCut(entry, 1_440_000)?.markers.introStart).toBe(10);
    expect(selectSkipCut(entry, 1_500_000)?.markers.introStart).toBe(30);
    expect(entryAtDuration(entry, 1_500_000).markers?.introStart).toBe(30);
  });
});

describe("skip marker merging", () => {
  it("prefers IntroDB for conflicting segments and fills gaps from AniSkip", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { introStart: 80, introEnd: 170 } },
      { provider: "aniskip", markers: { introStart: 70, introEnd: 160, recapStart: 0, recapEnd: 60, creditsStart: 1300, creditsEnd: 1400 } },
    ]);

    expect(merged.markers).toMatchObject({
      introStart: 80,
      introEnd: 170,
      recapStart: 0,
      recapEnd: 60,
      creditsStart: 1300,
      creditsEnd: 1400,
      previewStart: null,
      previewEnd: null,
    });
    expect(merged.sources).toEqual({ intro: "theintrodb", recap: "aniskip", credits: "aniskip", preview: null });
    expect(merged.usedProviders).toEqual(["theintrodb", "aniskip"]);
  });

  it("prefers a complete interval over a partial one without mixing providers", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { introStart: 80, introEnd: null } },
      { provider: "aniskip", markers: { introStart: 70, introEnd: 160 } },
    ]);

    expect(merged.markers.introStart).toBe(70);
    expect(merged.markers.introEnd).toBe(160);
    expect(merged.sources.intro).toBe("aniskip");
  });

  it("keeps a partial interval when it is the only data available", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { creditsStart: 1300, creditsEnd: null } },
    ]);

    expect(merged.markers.creditsStart).toBe(1300);
    expect(merged.markers.creditsEnd).toBeNull();
    expect(merged.sources.credits).toBe("theintrodb");
  });

  it("ignores zero-length sentinel segments from IntroDB", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { recapStart: 0, recapEnd: 0 } },
      { provider: "aniskip", markers: { recapStart: 10, recapEnd: 20 } },
    ]);

    expect(merged.markers.recapStart).toBe(10);
    expect(merged.markers.recapEnd).toBe(20);
    expect(merged.sources.recap).toBe("aniskip");
  });

  it("uses only AniSkip when IntroDB has no usable segment", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: {} },
      { provider: "aniskip", markers: { introStart: 70, introEnd: 160, creditsStart: 1300, creditsEnd: 1400 } },
    ]);

    expect(merged.markers.introStart).toBe(70);
    expect(merged.markers.creditsStart).toBe(1300);
    expect(merged.sources).toEqual({ intro: "aniskip", recap: null, credits: "aniskip", preview: null });
    expect(merged.usedProviders).toEqual(["aniskip"]);
  });

  it("supports an explicit priority order", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { introStart: 80, introEnd: 170 } },
      { provider: "aniskip", markers: { introStart: 70, introEnd: 160 } },
    ], ["aniskip", "theintrodb"]);

    expect(merged.markers.introStart).toBe(70);
    expect(merged.sources.intro).toBe("aniskip");
  });

  it("uses exact SkipDB segments without discarding IntroDB for the rest", () => {
    const merged = mergeSkipMarkers([
      {
        provider: "theintrodb",
        markers: {
          introStart: 90, introEnd: 180,
          recapStart: 0, recapEnd: 60,
          creditsStart: 1350, creditsEnd: 1450,
        },
      },
      {
        provider: "skipdb",
        markers: {
          introStart: 80, introEnd: 170,
          recapStart: 30, recapEnd: 40,
          creditsStart: 1300, creditsEnd: 1400,
        },
        exactSegments: new Set(["intro", "credits"]),
      },
    ], ["theintrodb", "introdb_app", "aniskip", "skipdb"]);

    expect(merged.markers).toMatchObject({
      introStart: 80, introEnd: 170,
      recapStart: 0, recapEnd: 60,
      creditsStart: 1300, creditsEnd: 1400,
    });
    expect(merged.sources).toEqual({
      intro: "skipdb",
      recap: "theintrodb",
      credits: "skipdb",
      preview: null,
    });
  });

  it("collects per-segment exact flags from SkipDB variants", () => {
    const entry: SkipProviderEntry = {
      status: "done",
      markers: normalizeSkipMarkers({
        introStart: 10, introEnd: 20,
        recapStart: 30, recapEnd: 40,
        creditsStart: 1300, creditsEnd: 1400,
      }),
      updatedAt: null,
      variants: [
        { segment: "intro", start: 10, end: 20, source: "skipdb", durationMs: null, confidence: null, rejected: null, selected: true, exact: true },
        { segment: "recap", start: 30, end: 40, source: "skipdb", durationMs: null, confidence: null, rejected: null, selected: true, exact: false },
        { segment: "credits", start: 1300, end: 1400, source: "skipdb", durationMs: null, confidence: null, rejected: null, selected: true, exact: true },
      ],
    };

    const [collected] = completedProviderMarkers({ skipdb: entry }, ["skipdb"]);
    expect(collected.exactSegments).toEqual(new Set(["intro", "credits"]));
  });

  it("falls back to the cut-level exact flag for older cached entries", () => {
    const [collected] = completedProviderMarkers({
      skipdb: {
        status: "done",
        markers: normalizeSkipMarkers({ introStart: 10, introEnd: 20, creditsStart: 1300, creditsEnd: 1400 }),
        updatedAt: null,
        exact: true,
      },
    }, ["skipdb"]);
    expect(collected.exactSegments).toEqual(new Set(["intro", "credits"]));
  });

  it("ignores duplicate provider entries and empty input", () => {
    const merged = mergeSkipMarkers([
      { provider: "theintrodb", markers: { introStart: 80, introEnd: 170 } },
      { provider: "theintrodb", markers: { introStart: 10, introEnd: 20 } },
    ]);
    expect(merged.markers.introStart).toBe(80);

    const empty = mergeSkipMarkers([]);
    expect(empty.markers).toEqual({
      introStart: null,
      introEnd: null,
      recapStart: null,
      recapEnd: null,
      creditsStart: null,
      creditsEnd: null,
      previewStart: null,
      previewEnd: null,
    });
    expect(empty.usedProviders).toEqual([]);
  });

  it("attributes cached markers back to the provider that supplied them", () => {
    const sources = attributeSkipMarkerSources(fullMarkers, [
      { provider: "theintrodb", markers: { introStart: 80, introEnd: 170 } },
      { provider: "aniskip", markers: { recapStart: 0, recapEnd: 60, creditsStart: 1300, creditsEnd: 1400 } },
    ]);

    expect(sources).toEqual({ intro: "theintrodb", recap: "aniskip", credits: "aniskip", preview: null });
  });

  it("does not invent a source when cached values do not match any provider", () => {
    const sources = attributeSkipMarkerSources(fullMarkers, [
      { provider: "theintrodb", markers: { introStart: 1, introEnd: 2 } },
    ]);
    expect(sources).toEqual({ intro: null, recap: null, credits: null, preview: null });
  });
});

describe("legacy skip marker rows", () => {
  it("turns a single-source skip_timestamps row into a provider entry", () => {
    expect(legacyProviderEntries(fullMarkers, "theintrodb")).toMatchObject({
      theintrodb: { status: "done", markers: fullMarkers },
    });
    expect(legacyProviderEntries(fullMarkers, "AniSkip")).toMatchObject({
      aniskip: { status: "done", markers: fullMarkers },
    });
  });

  it("does not attribute merged or unknown rows", () => {
    expect(legacyProviderEntries(fullMarkers, "merged")).toEqual({});
    expect(legacyProviderEntries(fullMarkers, null)).toEqual({});
    expect(legacyProviderEntries(fullMarkers, "unknown")).toEqual({});
    expect(legacyProviderEntries(normalizeSkipMarkers({}), "theintrodb")).toEqual({});
  });

  it("collects only usable done entries", () => {
    const entries = {
      theintrodb: done({ introStart: 80, introEnd: 170 }),
      aniskip: { status: "not_found" as const, markers: null, updatedAt: new Date() },
    };
    expect(completedProviderMarkers(entries)).toEqual([
      { provider: "theintrodb", markers: expect.objectContaining({ introStart: 80, introEnd: 170 }) },
    ]);
    expect(providerStatuses(entries)).toEqual({ theintrodb: "done", aniskip: "not_found" });
  });
});

describe("skip provider cache TTLs", () => {
  const now = Date.UTC(2026, 10, 7, 12, 0, 0);
  const oldRelease = { releaseDate: "2015-05-01", year: 2015 };
  const recentRelease = { releaseDate: null, year: new Date(now).getUTCFullYear() };

  it("fetches when there is no cached entry", () => {
    expect(shouldFetchSkipProvider(null, oldRelease, now)).toBe(true);
  });

  it("refreshes done entries after their TTL instead of caching forever", () => {
    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, new Date(now)), oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, new Date(now - 2 * 86_400_000)), oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, new Date(now - 31 * 86_400_000)), oldRelease, now)).toBe(true);
    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, new Date(now - 8 * 86_400_000)), recentRelease, now)).toBe(true);

    // Empty "done" responses are retried after a day, but not on every request.
    expect(shouldFetchSkipProvider(done({}, new Date(now)), oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(done({}, new Date(now - 2 * 86_400_000)), oldRelease, now)).toBe(true);
  });

  it("retries not_found after 30 days for old releases and after 2 days for recent releases", () => {
    const oldTenDays = { status: "not_found" as const, markers: null, updatedAt: new Date(now - 10 * 86_400_000) };
    const oldThirtyFiveDays = { status: "not_found" as const, markers: null, updatedAt: new Date(now - 35 * 86_400_000) };
    expect(shouldFetchSkipProvider(oldTenDays, oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(oldThirtyFiveDays, oldRelease, now)).toBe(true);

    const recentOneDay = { status: "not_found" as const, markers: null, updatedAt: new Date(now - 86_400_000) };
    const recentThreeDays = { status: "not_found" as const, markers: null, updatedAt: new Date(now - 3 * 86_400_000) };
    expect(shouldFetchSkipProvider(recentOneDay, recentRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(recentThreeDays, recentRelease, now)).toBe(true);
  });

  it("retries transient failures after 10 minutes", () => {
    for (const status of ["rate_limited", "error"] as const) {
      const recent = { status, markers: null, updatedAt: new Date(now - 60_000) };
      const stale = { status, markers: null, updatedAt: new Date(now - 11 * 60_000) };
      expect(shouldFetchSkipProvider(recent, oldRelease, now)).toBe(false);
      expect(shouldFetchSkipProvider(stale, oldRelease, now)).toBe(true);
    }
  });

  it("uses SkipDB nextRefreshAt instead of generic TIDB TTLs", () => {
    const fresh = {
      status: "not_found" as const,
      markers: null,
      updatedAt: new Date(now - 10 * 86_400_000),
      fromApi: true,
      nextRefreshAt: new Date(now + 60_000),
    };
    const stale = { ...fresh, nextRefreshAt: new Date(now - 60_000) };
    expect(shouldFetchSkipProvider(fresh, oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(stale, oldRelease, now)).toBe(true);
  });

  it("fetches when updated_at is missing or invalid", () => {
    expect(shouldFetchSkipProvider({ status: "not_found", markers: null, updatedAt: null }, oldRelease, now)).toBe(true);
    expect(shouldFetchSkipProvider({ status: "error", markers: null, updatedAt: null }, oldRelease, now)).toBe(true);
    expect(shouldFetchSkipProvider({ status: "not_found", markers: null, updatedAt: new Date(Number.NaN) }, oldRelease, now)).toBe(true);
  });

  it("never permanently caches skipped or unavailable states", () => {
    expect(shouldFetchSkipProvider({ status: "skipped", markers: null, updatedAt: new Date(now) }, oldRelease, now)).toBe(true);
    expect(shouldFetchSkipProvider({ status: "unavailable", markers: null, updatedAt: new Date(now) }, oldRelease, now)).toBe(true);
  });

  it("keeps the done and not_found TTL at 30 days", () => {
    const justUnder = new Date(now - (30 * 86_400_000 - 1));
    const exactlyThirtyDays = new Date(now - 30 * 86_400_000);

    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, justUnder), oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(done({ introStart: 10, introEnd: 20 }, exactlyThirtyDays), oldRelease, now)).toBe(true);

    const notFoundJustUnder = { status: "not_found" as const, markers: null, updatedAt: justUnder };
    const notFoundThirtyDays = { status: "not_found" as const, markers: null, updatedAt: exactlyThirtyDays };
    expect(shouldFetchSkipProvider(notFoundJustUnder, oldRelease, now)).toBe(false);
    expect(shouldFetchSkipProvider(notFoundThirtyDays, oldRelease, now)).toBe(true);
  });
});

describe("TheIntroDB details payload", () => {
  it("reads confidence and submission_count", () => {
    const parsed = parseIntroDbPayload({
      intro: [{ start_ms: 1_000, end_ms: 6_000, confidence: 0.75 }],
      credits: [{ start_ms: 1_300_000, end_ms: 1_400_000, submission_count: 2 }],
    }, 1_430_000);

    expect(parsed.confidence).toBe(0.75);
    expect(parsed.variants.find((variant) => variant.segment === "credits")?.confidence).toBeCloseTo(2 / 3, 6);
  });

  it("reads group_duration_ms", () => {
    const parsed = parseIntroDbPayload({
      group_duration_ms: 3_696_000,
      intro: [{ start_ms: 1_000, end_ms: 6_000 }],
    });
    expect(parsed.groupDurationMs).toBe(3_696_000);
  });

  it("prefers a caller-supplied duration over group_duration_ms", () => {
    expect(resolveIntroDbDuration(1_440_000, 1_500_000)).toBe(1_440_000);
    expect(resolveIntroDbDuration(null, 1_500_000)).toBe(1_500_000);
    expect(resolveIntroDbDuration(undefined, undefined)).toBeNull();
  });
});

describe("provider quota primitives", () => {
  const now = Date.UTC(2026, 10, 11, 12, 0, 0);

  it("parses relative reset seconds", () => {
    expect(parseResetAt("10", now)?.getTime()).toBe(now + 10_000);
    expect(parseResetAt("0.5", now)?.getTime()).toBe(now + 500);
  });

  it("parses absolute reset seconds and milliseconds", () => {
    expect(parseResetAt("1794331200", now)?.getTime()).toBe(1_794_331_200_000);
    expect(parseResetAt("1794331200000", now)?.getTime()).toBe(1_794_331_200_000);
    expect(parseResetAt("2026-11-12T00:00:00.000Z", now)?.toISOString()).toBe("2026-11-12T00:00:00.000Z");
  });

  it("ignores empty, zero and malformed reset values", () => {
    expect(parseResetAt(null, now)).toBeNull();
    expect(parseResetAt("", now)).toBeNull();
    expect(parseResetAt("0", now)).toBeNull();
    expect(parseResetAt("-5", now)).toBeNull();
    expect(parseResetAt("not-a-number", now)).toBeNull();
  });

  it("never returns a retryAfter below one second", () => {
    expect(retryAfterSeconds(new Date(now - 10_000), now)).toBe(1);
    expect(retryAfterSeconds(new Date(now + 2_400), now)).toBe(3);
    expect(retryAfterSeconds(null, now)).toBeNull();
  });

  it("computes the remaining seconds until UTC midnight", () => {
    expect(secondsUntilUtcMidnight(Date.UTC(2026, 10, 11, 23, 59, 0))).toBe(60);
    expect(secondsUntilUtcMidnight(Date.UTC(2026, 10, 11, 0, 0, 0))).toBe(86_400);
  });

  it("enforces a 3 rps fill (30 per 10 s) without a 30-request burst", () => {
    const first = tokenBucketWaitMs(3, 3, 3, 0);
    expect(first.waitMs).toBe(0);
    expect(first.tokens).toBe(2);

    const second = tokenBucketWaitMs(2, 3, 3, 0);
    expect(second.waitMs).toBe(0);
    expect(second.tokens).toBe(1);

    const third = tokenBucketWaitMs(1, 3, 3, 0);
    expect(third.waitMs).toBe(0);
    expect(third.tokens).toBe(0);

    const fourth = tokenBucketWaitMs(0, 3, 3, 0);
    expect(fourth.waitMs).toBe(334);

    const afterTenSeconds = tokenBucketWaitMs(0, 3, 3, 10_000);
    expect(afterTenSeconds.waitMs).toBe(0);
    expect(afterTenSeconds.tokens).toBe(2);

    const almost = tokenBucketWaitMs(0, 3, 3, 100);
    expect(almost.waitMs).toBe(234);
    expect(almost.tokens).toBeCloseTo(0.3, 6);
  });

  it("does not accumulate more than the burst capacity", () => {
    const full = tokenBucketWaitMs(3, 3, 3, 60_000);
    expect(full.tokens).toBe(2);
  });
});

describe("skip result status", () => {
  it("reports found as soon as any marker exists", () => {
    expect(resolveSkipStatus({ theintrodb: "error" }, true)).toBe("found");
    expect(resolveSkipStatus({ theintrodb: "rate_limited", introdb_app: "done" }, true)).toBe("found");
  });

  it("reports not_found only when every provider is terminal", () => {
    expect(resolveSkipStatus({
      theintrodb: "not_found",
      introdb_app: "unavailable",
      aniskip: "skipped",
    }, false)).toBe("not_found");
    expect(resolveSkipStatus({ theintrodb: "done" }, false)).toBe("not_found");
    expect(resolveSkipStatus({}, false)).toBe("not_found");
  });

  it("reports pending when a provider may still answer", () => {
    expect(resolveSkipStatus({ theintrodb: "rate_limited" }, false)).toBe("pending");
    expect(resolveSkipStatus({ theintrodb: "error" }, false)).toBe("pending");
    expect(resolveSkipStatus({ theintrodb: "pending" }, false)).toBe("pending");
    expect(resolveSkipStatus({ theintrodb: "not_found", aniskip: "error" }, false)).toBe("pending");
  });
});
