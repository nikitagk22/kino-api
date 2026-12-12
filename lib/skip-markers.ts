export type SkipProvider = "theintrodb" | "introdb_app" | "aniskip" | "skipdb";
export type SkipProviderSource = SkipProvider | "user" | "merged";
export type SkipProviderStatus = "done" | "not_found" | "rate_limited" | "error" | "skipped" | "unavailable" | "pending";
export type SkipResultStatus = "found" | "not_found" | "pending";
export type SkipSegment = "intro" | "recap" | "credits" | "preview";

/** Statuses after which a provider will not answer until the next refresh. */
export const TERMINAL_SKIP_PROVIDER_STATUSES: ReadonlySet<SkipProviderStatus> = new Set([
  "done",
  "not_found",
  "unavailable",
  "skipped",
]);

export function resolveSkipStatus(
  providers: Partial<Record<SkipProvider, SkipProviderStatus>>,
  hasMarkers: boolean,
): SkipResultStatus {
  if (hasMarkers) return "found";
  const statuses = Object.values(providers).filter((status): status is SkipProviderStatus => Boolean(status));
  return statuses.some((status) => !TERMINAL_SKIP_PROVIDER_STATUSES.has(status)) ? "pending" : "not_found";
}

export interface SkipMarkers {
  introStart: number | null;
  introEnd: number | null;
  recapStart: number | null;
  recapEnd: number | null;
  creditsStart: number | null;
  creditsEnd: number | null;
  previewStart?: number | null;
  previewEnd?: number | null;
}

export interface NormalizedSkipMarkers extends SkipMarkers {
  previewStart: number | null;
  previewEnd: number | null;
}

export interface SkipFlags {
  noIntro: boolean;
  noRecap: boolean;
  noCredits: boolean;
  noPreview: boolean;
}

export interface SkipVariant {
  segment: SkipSegment;
  start: number;
  end: number | null;
  source: SkipProviderSource;
  durationMs: number | null;
  confidence: number | null;
  rejected: string | null;
  selected: boolean;
  /** True when this individual segment is an exact match, not just the cut. */
  exact?: boolean;
}

export interface SkipCut {
  durationMs: number | null;
  markers: NormalizedSkipMarkers;
  variants: SkipVariant[];
  flags: SkipFlags;
  confidence: number | null;
  sourceUpdatedAt: Date | null;
  updatedAt: Date | null;
  exact?: boolean;
}

export interface SkipProviderData {
  provider: SkipProvider;
  name: string;
  url: string;
  status: SkipProviderStatus;
  updatedAt: Date | null;
  sourceUpdatedAt: Date | null;
  markers: NormalizedSkipMarkers | null;
  flags: SkipFlags;
  cuts: SkipCut[];
  selectedDurationMs: number | null;
  retryAfter: number | null;
}

export interface SkipProviderEntry {
  status: SkipProviderStatus;
  markers: NormalizedSkipMarkers | null;
  updatedAt: Date | null;
  variants?: SkipVariant[];
  flags?: SkipFlags;
  durationMs?: number | null;
  cuts?: SkipCut[];
  sourceUpdatedAt?: Date | null;
  confidence?: number | null;
  reason?: string | null;
  retryAfter?: number | null;
  exact?: boolean;
  fromApi?: boolean;
  partial?: boolean;
  /** Provider-owned freshness deadline (SkipDB sync state), used instead of generic TTLs. */
  nextRefreshAt?: Date | null;
}

export type SkipProvidersMode = { mode: "auto" } | { mode: "explicit"; providers: SkipProvider[] };

export const BASE_SKIP_PROVIDERS: readonly SkipProvider[] = ["theintrodb", "introdb_app", "aniskip"];
export const ALL_SKIP_PROVIDERS: readonly SkipProvider[] = ["theintrodb", "introdb_app", "aniskip", "skipdb"];
export const DEFAULT_SKIP_PROVIDERS: readonly SkipProvider[] = process.env.ENABLE_SKIPDB === "true"
  ? ALL_SKIP_PROVIDERS
  : BASE_SKIP_PROVIDERS;
export const SKIP_PROVIDER_NAMES: Record<SkipProvider, string> = {
  theintrodb: "TheIntroDB",
  introdb_app: "IntroDB",
  aniskip: "AniSkip",
  skipdb: "SkipDB",
};
export const SKIP_PROVIDER_URLS: Record<SkipProvider, string> = {
  theintrodb: "https://theintrodb.org",
  introdb_app: "https://introdb.app",
  aniskip: "https://aniskip.com",
  skipdb: "https://skipdb.tv",
};

const SEGMENTS: readonly SkipSegment[] = ["intro", "recap", "credits", "preview"];
const OPEN_ENDED_SEGMENTS: ReadonlySet<SkipSegment> = new Set(["credits", "preview"]);

const SEGMENT_FIELDS: Record<SkipSegment, readonly [keyof SkipMarkers, keyof SkipMarkers]> = {
  intro: ["introStart", "introEnd"],
  recap: ["recapStart", "recapEnd"],
  credits: ["creditsStart", "creditsEnd"],
  preview: ["previewStart", "previewEnd"],
};

const SEGMENT_LIMITS: Record<SkipSegment, { min: number; max: number }> = {
  intro: { min: 5, max: 180 },
  recap: { min: 5, max: 480 },
  credits: { min: 5, max: 900 },
  preview: { min: 5, max: 600 },
};

const NOT_FOUND_RECENT_TTL_MS = 2 * 86_400_000;
const NOT_FOUND_OLD_TTL_MS = 30 * 86_400_000;
const TRANSIENT_FAILURE_TTL_MS = 10 * 60_000;
const DONE_RECENT_TTL_MS = 7 * 86_400_000;
const DONE_OLD_TTL_MS = 30 * 86_400_000;
const DONE_EMPTY_TTL_MS = 86_400_000;

export function emptySkipFlags(): SkipFlags {
  return { noIntro: false, noRecap: false, noCredits: false, noPreview: false };
}

export function isSkipProvider(value: unknown): value is SkipProvider {
  return value === "theintrodb" || value === "introdb_app" || value === "aniskip" || value === "skipdb";
}

/** Accepts the old `introdb` alias and maps it to the canonical TheIntroDB provider. */
export function canonicalSkipProvider(value: unknown): SkipProvider | null {
  if (value === "theintrodb" || value === "introdb_app" || value === "aniskip" || value === "skipdb") return value;
  if (value === "introdb") return "theintrodb";
  if (value === "introdbapp" || value === "introdb-app" || value === "introdb.app") return "introdb_app";
  if (value === "skip-db" || value === "skipdb.tv") return "skipdb";
  return null;
}

export function normalizeProviderStatus(value: unknown): SkipProviderStatus | null {
  if (value === "done" || value === "not_found" || value === "rate_limited"
    || value === "error" || value === "skipped" || value === "unavailable" || value === "pending") {
    return value;
  }
  return null;
}

function numberOrNull(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function positiveNumberOrNull(value: unknown) {
  const parsed = numberOrNull(value);
  return parsed !== null && parsed > 0 ? parsed : null;
}

export function normalizeSkipMarkers(value: Partial<SkipMarkers> | null | undefined): NormalizedSkipMarkers | null {
  if (!value || typeof value !== "object") return null;
  return {
    introStart: numberOrNull(value.introStart),
    introEnd: numberOrNull(value.introEnd),
    recapStart: numberOrNull(value.recapStart),
    recapEnd: numberOrNull(value.recapEnd),
    creditsStart: numberOrNull(value.creditsStart),
    creditsEnd: numberOrNull(value.creditsEnd),
    previewStart: numberOrNull(value.previewStart),
    previewEnd: numberOrNull(value.previewEnd),
  };
}

export function emptySkipMarkers(): NormalizedSkipMarkers {
  return {
    introStart: null,
    introEnd: null,
    recapStart: null,
    recapEnd: null,
    creditsStart: null,
    creditsEnd: null,
    previewStart: null,
    previewEnd: null,
  };
}

export function isUsableSegment(start: number | null | undefined, end: number | null | undefined): boolean {
  if (start !== null && start !== undefined && start < 0) return false;
  if (end !== null && end !== undefined && end < 0) return false;
  if (start === null || start === undefined) return false;
  if (end === null || end === undefined) return true;
  return end > start;
}

export function isCompleteSegment(segment: SkipSegment, start: number | null | undefined, end: number | null | undefined): boolean {
  if (typeof start !== "number" || !Number.isFinite(start) || start < 0) return false;
  if (end === null || end === undefined) return OPEN_ENDED_SEGMENTS.has(segment);
  return Number.isFinite(end) && end > start;
}

/**
 * Returns a human-readable reason when a segment is not plausible, or null when it is.
 * Duration is optional: without it only length/order checks are possible.
 */
export function validateSkipSegment(
  segment: SkipSegment,
  start: number | null | undefined,
  end: number | null | undefined,
  durationMs?: number | null,
): string | null {
  if (typeof start !== "number" || !Number.isFinite(start) || start < 0) return "missing or invalid start";
  if (start === 0 && end === 0) return "zero-length sentinel";
  if (end !== null && end !== undefined) {
    if (!Number.isFinite(end) || end <= start) return "end must be after start";
  } else if (!OPEN_ENDED_SEGMENTS.has(segment)) {
    return "missing end";
  }

  const durationSec = typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs > 0
    ? durationMs / 1000
    : null;
  const effectiveEnd = end ?? (durationSec !== null && OPEN_ENDED_SEGMENTS.has(segment) ? durationSec : null);
  const length = effectiveEnd === null ? null : effectiveEnd - start;
  const limits = SEGMENT_LIMITS[segment];
  if (length !== null && (length < limits.min || length > limits.max)) {
    return `implausible ${segment} length`;
  }
  if (durationSec !== null) {
    if ((segment === "credits" || segment === "preview") && start < durationSec * 0.5) {
      return `${segment} starts in the first half`;
    }
    if ((segment === "intro" || segment === "recap") && start > durationSec * 0.75) {
      return `${segment} starts too late`;
    }
    if (segment === "intro" && end !== null && end !== undefined && end > durationSec * 0.5) {
      return "intro ends after the middle";
    }
    if (end !== null && end !== undefined && end > durationSec + 2) {
      return `${segment} ends after media`;
    }
    if (effectiveEnd !== null && effectiveEnd > durationSec + 2) {
      return `${segment} ends after media`;
    }
  }
  return null;
}

function overlaps(startA: number, endA: number | null, startB: number, endB: number | null): boolean {
  const effectiveEndA = endA ?? Number.POSITIVE_INFINITY;
  const effectiveEndB = endB ?? Number.POSITIVE_INFINITY;
  return startA < effectiveEndB && startB < effectiveEndA;
}

/** Resolves impossible cross-segment overlaps (intro != credits, preview after credits). */
function resolveMarkerOverlaps(markers: NormalizedSkipMarkers): NormalizedSkipMarkers {
  const result = { ...markers };
  const introStart = result.introStart;
  const introEnd = result.introEnd;
  const recapStart = result.recapStart;
  const recapEnd = result.recapEnd;
  let creditsStart = result.creditsStart;
  let creditsEnd = result.creditsEnd;

  if (recapStart !== null && recapEnd !== null && introStart !== null && introEnd !== null
    && overlaps(recapStart, recapEnd, introStart, introEnd)) {
    result.recapStart = null;
    result.recapEnd = null;
  }
  if (creditsStart !== null && introStart !== null && introEnd !== null
    && overlaps(introStart, introEnd, creditsStart, creditsEnd)) {
    result.creditsStart = null;
    result.creditsEnd = null;
    creditsStart = null;
    creditsEnd = null;
  }
  if (creditsStart !== null && result.recapStart !== null && result.recapEnd !== null
    && overlaps(result.recapStart, result.recapEnd, creditsStart, creditsEnd)) {
    result.recapStart = null;
    result.recapEnd = null;
  }

  const previewStart = result.previewStart;
  const previewEnd = result.previewEnd;
  if (previewStart !== null && creditsStart !== null) {
    if (previewStart < creditsStart) {
      result.previewStart = null;
      result.previewEnd = null;
    } else if (creditsEnd !== null && previewStart < creditsEnd) {
      const trimmedStart = creditsEnd;
      if (previewEnd !== null && previewEnd - trimmedStart < SEGMENT_LIMITS.preview.min) {
        result.previewStart = null;
        result.previewEnd = null;
      } else {
        result.previewStart = trimmedStart;
      }
    }
  }
  return result;
}

/** Drops implausible fields before they can leak into an API response. */
export function sanitizeSkipMarkers(
  value: Partial<SkipMarkers> | null | undefined,
  durationMs?: number | null,
): NormalizedSkipMarkers | null {
  const normalized = normalizeSkipMarkers(value);
  if (!normalized) return null;
  for (const segment of SEGMENTS) {
    const [startField, endField] = SEGMENT_FIELDS[segment];
    const start = normalized[startField];
    const end = normalized[endField];
    if (start === null && end === null) continue;
    if (validateSkipSegment(segment, start, end, durationMs)) {
      normalized[startField] = null;
      normalized[endField] = null;
    }
  }
  return resolveMarkerOverlaps(normalized);
}

export function hasAnyMarker(markers: Partial<SkipMarkers> | null | undefined): boolean {
  if (!markers || typeof markers !== "object") return false;
  return SEGMENTS.some((segment) => {
    const [startField, endField] = SEGMENT_FIELDS[segment];
    return isCompleteSegment(segment, markers[startField], markers[endField]);
  });
}

export function parseSkipProviders(value: string | null | undefined): SkipProvidersMode | null {
  const raw = (value ?? "").trim();
  if (!raw || raw.toLowerCase() === "auto") return { mode: "auto" };

  const items = raw.split(",").map((item) => item.trim().toLowerCase());
  if (items.some((item) => !item)) return null;
  if (items.length === 1 && items[0] === "all") {
    return { mode: "explicit", providers: [...DEFAULT_SKIP_PROVIDERS] };
  }

  const providers: SkipProvider[] = [];
  for (const item of items) {
    const provider = canonicalSkipProvider(item);
    if (!provider) return null;
    if (!providers.includes(provider)) providers.push(provider);
  }
  return providers.length > 0 ? { mode: "explicit", providers } : null;
}

export interface ProviderMarkers {
  provider: SkipProvider;
  markers: Partial<SkipMarkers> | null | undefined;
  /** Segments for which this provider has an exact match. */
  exactSegments?: ReadonlySet<SkipSegment>;
}

export type ExactSegmentsByProvider = Partial<Record<SkipProvider, ReadonlySet<SkipSegment>>>;

/**
 * SkipDB stores `exact` per selected segment.  Older cached entries only have
 * the cut-level flag, so fall back to that when no variant carries the flag yet.
 */
export function exactSegmentsForEntry(entry: SkipProviderEntry | null | undefined): ReadonlySet<SkipSegment> {
  const result = new Set<SkipSegment>();
  let sawPerSegment = false;
  for (const variant of entry?.variants ?? []) {
    if (typeof variant.exact !== "boolean") continue;
    sawPerSegment = true;
    if (variant.exact && !variant.rejected) result.add(variant.segment);
  }
  if (!sawPerSegment && entry?.exact === true && entry.markers) {
    for (const segment of SEGMENTS) {
      const [startField, endField] = SEGMENT_FIELDS[segment];
      if (isCompleteSegment(segment, entry.markers[startField], entry.markers[endField])) {
        result.add(segment);
      }
    }
  }
  return result;
}

export function exactSegmentsByProvider(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
): ExactSegmentsByProvider {
  const result: ExactSegmentsByProvider = {};
  for (const [provider, entry] of Object.entries(entries)) {
    if (!entry || !isSkipProvider(provider)) continue;
    const exact = exactSegmentsForEntry(entry);
    if (exact.size > 0) result[provider] = exact;
  }
  return result;
}

/**
 * Exact SkipDB segments outrank TheIntroDB; all other segments keep the normal
 * provider priority.  This is what makes a partially exact SkipDB cut usable
 * without discarding TheIntroDB data for its non-exact segments.
 */
export function providerOrderForSegment(
  segment: SkipSegment,
  priority: readonly SkipProvider[],
  exact: ExactSegmentsByProvider,
): SkipProvider[] {
  if (priority.includes("skipdb") && exact.skipdb?.has(segment)) {
    return ["skipdb", ...priority.filter((provider) => provider !== "skipdb")];
  }
  return [...priority];
}

export interface MergedSkipMarkers {
  markers: NormalizedSkipMarkers;
  sources: Record<SkipSegment, SkipProvider | null>;
  usedProviders: SkipProvider[];
}

export function mergeSkipMarkers(
  entries: readonly ProviderMarkers[],
  priority: readonly SkipProvider[] = DEFAULT_SKIP_PROVIDERS,
): MergedSkipMarkers {
  const byProvider = new Map<SkipProvider, NormalizedSkipMarkers>();
  for (const entry of entries) {
    const normalized = sanitizeSkipMarkers(entry.markers);
    if (normalized && !byProvider.has(entry.provider)) byProvider.set(entry.provider, normalized);
  }

  const markers = emptySkipMarkers();
  const sources: Record<SkipSegment, SkipProvider | null> = { intro: null, recap: null, credits: null, preview: null };
  const usedProviders: SkipProvider[] = [];
  const exactByProvider: ExactSegmentsByProvider = {};
  for (const entry of entries) {
    if (entry.exactSegments?.size) exactByProvider[entry.provider] = entry.exactSegments;
  }

  for (const segment of SEGMENTS) {
    const [startField, endField] = SEGMENT_FIELDS[segment];
    const orderedProviders = providerOrderForSegment(segment, priority, exactByProvider);
    for (const requireComplete of [true, false]) {
      let selected = false;
      for (const provider of orderedProviders) {
        const candidate = byProvider.get(provider);
        if (!candidate) continue;
        const start = candidate[startField];
        const end = candidate[endField];
        if (!isUsableSegment(start, end)) continue;
        if (requireComplete && !isCompleteSegment(segment, start, end)) continue;
        markers[startField] = start;
        markers[endField] = end;
        sources[segment] = provider;
        if (!usedProviders.includes(provider)) usedProviders.push(provider);
        selected = true;
        break;
      }
      if (selected) break;
    }
  }

  const cleaned = sanitizeSkipMarkers(markers) ?? emptySkipMarkers();
  for (const segment of SEGMENTS) {
    const [startField, endField] = SEGMENT_FIELDS[segment];
    if (cleaned[startField] !== markers[startField] || cleaned[endField] !== markers[endField]) {
      sources[segment] = null;
    }
    markers[startField] = cleaned[startField];
    markers[endField] = cleaned[endField];
  }

  return { markers, sources, usedProviders };
}

export function attributeSkipMarkerSources(
  markers: Partial<SkipMarkers> | null | undefined,
  entries: readonly ProviderMarkers[],
  priority: readonly SkipProvider[] = DEFAULT_SKIP_PROVIDERS,
): Record<SkipSegment, SkipProvider | null> {
  const normalized = sanitizeSkipMarkers(markers);
  const sources: Record<SkipSegment, SkipProvider | null> = { intro: null, recap: null, credits: null, preview: null };
  if (!normalized) return sources;

  const byProvider = new Map<SkipProvider, NormalizedSkipMarkers>();
  for (const entry of entries) {
    const candidate = sanitizeSkipMarkers(entry.markers);
    if (candidate && !byProvider.has(entry.provider)) byProvider.set(entry.provider, candidate);
  }
  const exactByProvider: ExactSegmentsByProvider = {};
  for (const entry of entries) {
    if (entry.exactSegments?.size) exactByProvider[entry.provider] = entry.exactSegments;
  }

  for (const segment of SEGMENTS) {
    const [startField, endField] = SEGMENT_FIELDS[segment];
    const start = normalized[startField];
    const end = normalized[endField];
    if (!isCompleteSegment(segment, start, end)) continue;
    for (const provider of providerOrderForSegment(segment, priority, exactByProvider)) {
      const candidate = byProvider.get(provider);
      if (candidate && candidate[startField] === start && candidate[endField] === end) {
        sources[segment] = provider;
        break;
      }
    }
  }
  return sources;
}

export function legacyProviderEntries(
  markers: Partial<SkipMarkers> | null | undefined,
  source: string | null | undefined,
): Partial<Record<SkipProvider, SkipProviderEntry>> {
  const normalized = sanitizeSkipMarkers(markers);
  const provider = canonicalSkipProvider(source?.toLowerCase());
  if (!normalized || !hasAnyMarker(normalized) || !provider) return {};
  return {
    [provider]: { status: "done", markers: normalized, updatedAt: null },
  };
}

export function isRecentRelease(dateStr: string | null | undefined, year?: number | null): boolean {
  const currentYear = new Date().getFullYear();
  if (typeof year === "number" && year >= currentYear) return true;
  if (!dateStr || !/^\d{4}-\d{2}-\d{2}/.test(dateStr)) return false;
  const releaseTime = new Date(dateStr).getTime();
  return releaseTime > Date.now() - 60 * 86_400_000;
}

export interface ProviderCacheMeta {
  releaseDate?: string | null;
  year?: number | null;
}

/**
 * TheIntroDB returns a group duration when the caller did not send one.
 * A caller-supplied duration is the real file length and must win; otherwise
 * a cut can be stored under the provider's estimate and missed on the next
 * request for the actual file.
 */
export function resolveIntroDbDuration(
  requestedMs: number | null | undefined,
  groupDurationMs: number | null | undefined,
): number | null {
  if (typeof requestedMs === "number" && Number.isFinite(requestedMs) && requestedMs > 0) return requestedMs;
  if (typeof groupDurationMs === "number" && Number.isFinite(groupDurationMs) && groupDurationMs > 0) return groupDurationMs;
  return null;
}

export function shouldFetchSkipProvider(
  entry: SkipProviderEntry | null | undefined,
  meta: ProviderCacheMeta | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!entry) return true;
  // SkipDB live/sync answers carry their own 7d/1d/10m deadline. Generic
  // TIDB TTLs (7/30d for done, 2/30d for not_found) must not stretch a
  // negative or transient SkipDB answer.
  if (entry.fromApi && entry.nextRefreshAt) {
    const next = entry.nextRefreshAt.getTime();
    if (Number.isFinite(next)) return now >= next;
  }
  if (entry.status === "done") {
    const updatedAt = entry.updatedAt?.getTime();
    if (!updatedAt || !Number.isFinite(updatedAt)) return true;
    const hasMarkers = Boolean(entry.markers && hasAnyMarker(entry.markers));
    if (!hasMarkers) return now - updatedAt >= DONE_EMPTY_TTL_MS;
    const ttl = isRecentRelease(meta?.releaseDate, meta?.year) ? DONE_RECENT_TTL_MS : DONE_OLD_TTL_MS;
    return now - updatedAt >= ttl;
  }

  const updatedAt = entry.updatedAt?.getTime();
  if (!updatedAt || !Number.isFinite(updatedAt)) return true;

  if (entry.status === "not_found") {
    const ttl = isRecentRelease(meta?.releaseDate, meta?.year) ? NOT_FOUND_RECENT_TTL_MS : NOT_FOUND_OLD_TTL_MS;
    return now - updatedAt >= ttl;
  }
  if (entry.status === "rate_limited" || entry.status === "error") {
    return now - updatedAt >= TRANSIENT_FAILURE_TTL_MS;
  }
  return true;
}

export function completedProviderMarkers(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  providers: readonly SkipProvider[] = DEFAULT_SKIP_PROVIDERS,
): ProviderMarkers[] {
  const result: ProviderMarkers[] = [];
  for (const provider of providers) {
    const entry = entries[provider];
    if (entry?.status === "done" && entry.markers && hasAnyMarker(entry.markers)) {
      const exactSegments = exactSegmentsForEntry(entry);
      result.push({
        provider,
        markers: entry.markers,
        ...(exactSegments.size > 0 ? { exactSegments } : {}),
      });
    }
  }
  return result;
}

export function providerStatuses(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
): Partial<Record<SkipProvider, SkipProviderStatus>> {
  const result: Partial<Record<SkipProvider, SkipProviderStatus>> = {};
  for (const [provider, entry] of Object.entries(entries)) {
    if (entry && isSkipProvider(provider)) result[provider] = entry.status;
  }
  return result;
}

export function sourcesForProvider(
  markers: Partial<SkipMarkers> | null | undefined,
  provider: SkipProvider,
): Record<SkipSegment, SkipProvider | null> {
  return attributeSkipMarkerSources(markers, [{ provider, markers }], [provider]);
}

export function mergeSkipFlags(entries: readonly SkipProviderEntry[]): SkipFlags {
  const withFlags = entries.filter((entry) => entry.flags);
  if (withFlags.length === 0) return emptySkipFlags();
  return {
    noIntro: withFlags.every((entry) => entry.flags?.noIntro === true),
    noRecap: withFlags.every((entry) => entry.flags?.noRecap === true),
    noCredits: withFlags.every((entry) => entry.flags?.noCredits === true),
    noPreview: withFlags.every((entry) => entry.flags?.noPreview === true),
  };
}

export interface ParsedProviderMarkers {
  status: "done" | "not_found";
  markers: NormalizedSkipMarkers | null;
  variants: SkipVariant[];
  flags: SkipFlags;
  confidence?: number | null;
  sourceUpdatedAt?: Date | null;
  groupDurationMs?: number | null;
}

function chooseCanonicalVariant(segment: SkipSegment, variants: readonly SkipVariant[]): SkipVariant | null {
  const candidates = variants.filter((variant) => variant.segment === segment && !variant.rejected);
  if (candidates.length === 0) return null;
  const sorted = [...candidates].sort((left, right) => left.start - right.start);
  return segment === "credits" || segment === "preview" ? sorted[sorted.length - 1] : sorted[0];
}

/** Parses every segment returned by TheIntroDB instead of silently keeping the first one. */
export function parseIntroDbPayload(data: unknown, durationMs?: number | null): ParsedProviderMarkers {
  const variants: SkipVariant[] = [];
  const flags = emptySkipFlags();
  let sawData = false;
  let confidence: number | null = null;

  if (!data || typeof data !== "object") {
    return { status: "not_found", markers: null, variants, flags };
  }
  const record = data as Record<string, unknown>;
  const rawGroupDuration = record.group_duration_ms;
  const groupDurationMs = typeof rawGroupDuration === "number"
    && Number.isFinite(rawGroupDuration)
    && rawGroupDuration > 0
    ? rawGroupDuration
    : null;

  for (const segment of SEGMENTS) {
    const value = record[segment];
    if (!Array.isArray(value) || value.length === 0) continue;
    sawData = true;
    for (const item of value) {
      if (!item || typeof item !== "object") continue;
      const entry = item as Record<string, unknown>;
      if (!Object.prototype.hasOwnProperty.call(entry, "start_ms")) continue;

      const rawStart = entry.start_ms;
      const rawEnd = entry.end_ms;
      let start: number | null;
      if (rawStart === null) start = 0;
      else if (typeof rawStart === "number" && Number.isFinite(rawStart) && rawStart >= 0) start = rawStart / 1000;
      else continue;

      let end: number | null;
      if (rawEnd === null || rawEnd === undefined) end = null;
      else if (typeof rawEnd === "number" && Number.isFinite(rawEnd) && rawEnd >= 0) end = rawEnd / 1000;
      else continue;

      const segmentConfidence = typeof entry.confidence === "number" && Number.isFinite(entry.confidence)
        ? entry.confidence
        : typeof entry.submission_count === "number" && entry.submission_count > 0
          ? Math.min(1, entry.submission_count / 3)
          : null;
      if (segmentConfidence !== null && (confidence === null || segmentConfidence > confidence)) {
        confidence = segmentConfidence;
      }

      if (start === 0 && end === 0) {
        flags[`no${segment[0].toUpperCase()}${segment.slice(1)}` as keyof SkipFlags] = true;
        variants.push({
          segment,
          start,
          end,
          source: "theintrodb",
          durationMs: durationMs ?? null,
          confidence: segmentConfidence,
          rejected: "zero-length sentinel",
          selected: false,
        });
        continue;
      }

      const rejected = validateSkipSegment(segment, start, end, durationMs);
      variants.push({
        segment,
        start,
        end,
        source: "theintrodb",
        durationMs: durationMs ?? null,
        confidence: segmentConfidence,
        rejected,
        selected: false,
      });
    }
  }

  const markers = emptySkipMarkers();
  for (const segment of SEGMENTS) {
    const chosen = chooseCanonicalVariant(segment, variants);
    if (!chosen) continue;
    const [startField, endField] = SEGMENT_FIELDS[segment];
    markers[startField] = chosen.start;
    markers[endField] = chosen.end;
    chosen.selected = true;
  }

  const cleaned = sanitizeSkipMarkers(markers, durationMs) ?? emptySkipMarkers();
  for (const variant of variants) {
    if (!variant.selected) continue;
    const [startField, endField] = SEGMENT_FIELDS[variant.segment];
    if (cleaned[startField] !== variant.start || cleaned[endField] !== variant.end) {
      variant.selected = false;
    }
  }

  return {
    status: sawData ? "done" : "not_found",
    markers: hasAnyMarker(cleaned) ? cleaned : null,
    variants,
    flags,
    confidence,
    groupDurationMs,
  };
}

export interface AniSkipInterval {
  startTime: number;
  endTime: number;
}

export interface AniSkipResult {
  interval: AniSkipInterval;
  skipType: "op" | "ed" | "mixed-op" | "mixed-ed" | "recap";
  episodeLength?: number;
}

export interface AniSkipPayload {
  found: boolean;
  results?: AniSkipResult[];
}

/** Parses all AniSkip results so alternate release cuts are not lost. */
export function parseAniSkipPayload(data: unknown, durationMs?: number | null): ParsedProviderMarkers {
  const variants: SkipVariant[] = [];
  const flags = emptySkipFlags();
  if (!data || typeof data !== "object") {
    return { status: "not_found", markers: null, variants, flags };
  }
  const payload = data as AniSkipPayload;
  if (!payload.found || !Array.isArray(payload.results) || payload.results.length === 0) {
    return { status: "not_found", markers: null, variants, flags };
  }

  for (const item of payload.results) {
    const { startTime, endTime } = item.interval ?? {};
    if (typeof startTime !== "number" || !Number.isFinite(startTime) || startTime < 0) continue;
    if (typeof endTime !== "number" || !Number.isFinite(endTime) || endTime <= startTime) continue;
    const segment = item.skipType === "recap"
      ? "recap"
      : item.skipType === "op" || item.skipType === "mixed-op"
        ? "intro"
        : item.skipType === "ed" || item.skipType === "mixed-ed"
          ? "credits"
          : null;
    if (!segment) continue;
    const resultDuration = typeof item.episodeLength === "number" && item.episodeLength > 0
      ? item.episodeLength * 1000
      : null;
    const effectiveDuration = durationMs ?? resultDuration;
    const rejected = validateSkipSegment(segment, startTime, endTime, effectiveDuration);
    variants.push({
      segment,
      start: startTime,
      end: endTime,
      source: "aniskip",
      durationMs: resultDuration,
      confidence: null,
      rejected,
      selected: false,
    });
  }

  const markers = emptySkipMarkers();
  for (const segment of ["intro", "recap", "credits"] as const) {
    const candidates = variants.filter((variant) => variant.segment === segment && !variant.rejected);
    if (candidates.length === 0) continue;
    const preferred = segment === "intro"
      ? candidates.filter((variant) => {
          const original = payload.results?.find((item) => item.interval?.startTime === variant.start);
          return original?.skipType === "op";
        })
      : segment === "credits"
        ? candidates.filter((variant) => {
            const original = payload.results?.find((item) => item.interval?.startTime === variant.start);
            return original?.skipType === "ed";
          })
        : candidates;
    const pool = preferred.length > 0 ? preferred : candidates;
    const chosen = durationMs
      ? [...pool].sort((left, right) => Math.abs((left.durationMs ?? 0) - durationMs) - Math.abs((right.durationMs ?? 0) - durationMs))[0]
      : pool[0];
    if (!chosen) continue;
    const [startField, endField] = SEGMENT_FIELDS[segment];
    markers[startField] = chosen.start;
    markers[endField] = chosen.end;
    chosen.selected = true;
  }

  const cleaned = sanitizeSkipMarkers(markers, durationMs) ?? emptySkipMarkers();
  for (const variant of variants) {
    if (!variant.selected) continue;
    const [startField, endField] = SEGMENT_FIELDS[variant.segment];
    if (cleaned[startField] !== variant.start || cleaned[endField] !== variant.end) {
      variant.selected = false;
    }
  }

  return {
    status: "done",
    markers: hasAnyMarker(cleaned) ? cleaned : null,
    variants,
    flags,
  };
}

export interface IntroDbAppSegment {
  start_sec?: number | null;
  end_sec?: number | null;
  start_ms?: number | null;
  end_ms?: number | null;
  confidence?: number | null;
  submission_count?: number | null;
  updated_at?: string | null;
}

export interface IntroDbAppPayload {
  intro?: IntroDbAppSegment | null;
  recap?: IntroDbAppSegment | null;
  outro?: IntroDbAppSegment | null;
  post_credits?: IntroDbAppSegment | null;
  no_intro?: boolean;
  no_recap?: boolean;
  no_outro?: boolean;
}

function introDbAppSegmentValue(segment: IntroDbAppSegment | null | undefined): { start: number; end: number | null } | null {
  if (!segment || typeof segment !== "object") return null;
  const rawStart = typeof segment.start_ms === "number" ? segment.start_ms / 1000
    : typeof segment.start_sec === "number" ? segment.start_sec
      : segment.start_ms === null || segment.start_sec === null ? 0 : null;
  if (rawStart === null || !Number.isFinite(rawStart) || rawStart < 0) return null;
  const rawEnd = typeof segment.end_ms === "number" ? segment.end_ms / 1000
    : typeof segment.end_sec === "number" ? segment.end_sec
      : null;
  if (rawEnd !== null && (!Number.isFinite(rawEnd) || rawEnd < 0)) return null;
  return { start: rawStart, end: rawEnd };
}

/** Parses IntroDB (introdb.app): one live segment per type plus explicit no_* flags. */
export function parseIntroDbAppPayload(data: unknown, durationMs?: number | null): ParsedProviderMarkers {
  const variants: SkipVariant[] = [];
  const flags = emptySkipFlags();
  if (!data || typeof data !== "object") {
    return { status: "not_found", markers: null, variants, flags };
  }
  const payload = data as IntroDbAppPayload;
  flags.noIntro = payload.no_intro === true;
  flags.noRecap = payload.no_recap === true;
  flags.noCredits = payload.no_outro === true;

  const mapping: Array<[SkipSegment, IntroDbAppSegment | null | undefined]> = [
    ["intro", payload.intro],
    ["recap", payload.recap],
    ["credits", payload.outro],
  ];
  let sawData = flags.noIntro || flags.noRecap || flags.noCredits;
  let confidence: number | null = null;
  let sourceUpdatedAt: Date | null = null;

  for (const [segment, raw] of mapping) {
    const value = introDbAppSegmentValue(raw);
    if (!value) continue;
    sawData = true;
    const segmentConfidence = typeof raw?.confidence === "number" && Number.isFinite(raw.confidence)
      ? raw.confidence
      : typeof raw?.submission_count === "number" && raw.submission_count > 0
        ? Math.min(1, raw.submission_count / 3)
        : null;
    if (segmentConfidence !== null && (confidence === null || segmentConfidence > confidence)) confidence = segmentConfidence;
    if (typeof raw?.updated_at === "string") {
      const parsed = new Date(raw.updated_at);
      if (Number.isFinite(parsed.getTime()) && (!sourceUpdatedAt || parsed.getTime() > sourceUpdatedAt.getTime())) {
        sourceUpdatedAt = parsed;
      }
    }
    const rejected = validateSkipSegment(segment, value.start, value.end, durationMs);
    variants.push({
      segment,
      start: value.start,
      end: value.end,
      source: "introdb_app",
      durationMs: null,
      confidence: segmentConfidence,
      rejected,
      selected: false,
    });
  }

  const markers = emptySkipMarkers();
  for (const segment of SEGMENTS) {
    const chosen = chooseCanonicalVariant(segment, variants);
    if (!chosen) continue;
    const [startField, endField] = SEGMENT_FIELDS[segment];
    markers[startField] = chosen.start;
    markers[endField] = chosen.end;
    chosen.selected = true;
  }

  const cleaned = sanitizeSkipMarkers(markers, durationMs) ?? emptySkipMarkers();
  for (const variant of variants) {
    if (!variant.selected) continue;
    const [startField, endField] = SEGMENT_FIELDS[variant.segment];
    if (cleaned[startField] !== variant.start || cleaned[endField] !== variant.end) variant.selected = false;
  }

  return {
    status: sawData ? "done" : "not_found",
    markers: hasAnyMarker(cleaned) ? cleaned : null,
    variants,
    flags,
    confidence,
    sourceUpdatedAt,
  };
}

export function providerVariantKey(variant: SkipVariant): string {
  return `${variant.segment}:${variant.start}:${variant.end ?? "end"}:${variant.source}:${variant.durationMs ?? "any"}`;
}

const CUT_DURATION_TOLERANCE_MS = 2_000;

export function selectSkipCut(entry: SkipProviderEntry, durationMs?: number | null): SkipCut | null {
  const cuts = entry.cuts ?? [];
  const fallback = entry.markers
    ? {
        durationMs: entry.durationMs ?? null,
        markers: entry.markers,
        variants: entry.variants ?? [],
        flags: entry.flags ?? emptySkipFlags(),
        confidence: null,
        sourceUpdatedAt: entry.sourceUpdatedAt ?? null,
        updatedAt: entry.updatedAt,
      }
    : null;
  if (cuts.length === 0) return fallback;

  if (typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs > 0) {
    const matches = cuts
      .filter((cut) => cut.durationMs !== null && Math.abs(cut.durationMs - durationMs) <= CUT_DURATION_TOLERANCE_MS)
      .sort((left, right) => Math.abs((left.durationMs ?? 0) - durationMs) - Math.abs((right.durationMs ?? 0) - durationMs));
    if (matches.length > 0) return matches[0];
    return cuts.find((cut) => cut.durationMs === null) ?? null;
  }

  return cuts.find((cut) => cut.durationMs === null) ?? cuts[0] ?? fallback;
}

export function providerHasCutForDuration(entry: SkipProviderEntry | null | undefined, durationMs?: number | null): boolean {
  if (!entry) return false;
  if (typeof durationMs !== "number" || !Number.isFinite(durationMs) || durationMs <= 0) return true;
  if (entry.durationMs !== null && entry.durationMs !== undefined
    && Math.abs(entry.durationMs - durationMs) <= CUT_DURATION_TOLERANCE_MS) return true;
  return (entry.cuts ?? []).some((cut) => cut.durationMs !== null
    && Math.abs(cut.durationMs - durationMs) <= CUT_DURATION_TOLERANCE_MS);
}

export function entryAtDuration(entry: SkipProviderEntry, durationMs?: number | null): SkipProviderEntry {
  const cut = selectSkipCut(entry, durationMs);
  if (!cut) return entry;
  return {
    ...entry,
    markers: cut.markers,
    variants: cut.variants,
    flags: cut.flags,
    durationMs: cut.durationMs ?? entry.durationMs ?? null,
    updatedAt: cut.updatedAt ?? entry.updatedAt,
    sourceUpdatedAt: cut.sourceUpdatedAt ?? entry.sourceUpdatedAt ?? null,
    exact: cut.exact ?? entry.exact,
  };
}
