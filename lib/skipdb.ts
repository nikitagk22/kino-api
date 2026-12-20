import { query, withClient } from "./db";
import {
  acquireProviderToken,
  providerMediaAvailable,
  recordProviderMediaResponse,
  recordProviderResponse,
  reserveProviderRequest,
  retryAfterFromHeaders,
  SKIPDB_API_CAPACITY,
  SKIPDB_API_DAILY_LIMIT,
  SKIPDB_API_REFILL_PER_SEC,
  secondsUntilUtcMidnight,
} from "./provider-quota";
import {
  emptySkipFlags,
  hasAnyMarker,
  validateSkipSegment,
  type NormalizedSkipMarkers,
  type SkipCut,
  type SkipFlags,
  type SkipProviderEntry,
  type SkipSegment,
  type SkipVariant,
} from "./skip-markers";

const EXACT_DURATION_TOLERANCE_MS = 2_000;
const POSITIVE_TTL_MS = 7 * 86_400_000;
const NEGATIVE_TTL_MS = 86_400_000;
const TRANSIENT_TTL_MS = 10 * 60_000;
const API_BASE = "https://api.skipdb.tv";

export interface SkipdbIdentity {
  imdbId: string;
  /** SkipDB calls TV "series". */
  mediaType: "movie" | "series";
  season: number;
  episode: number;
  durationMs: number | null;
}

export interface SkipdbReadResult {
  entry: SkipProviderEntry;
  exact: boolean;
}

interface SegmentRow {
  source: "dump" | "api";
  segment_type: "intro" | "recap" | "outro" | "preview";
  duration_ms: number | null;
  start_ms: number;
  end_ms: number | null;
  confidence: number | null;
  match: string | null;
  offset_ms: number | null;
  fetched_at: Date;
  source_updated_at: Date | null;
}

interface StateRow {
  status: string;
  flags: Record<string, unknown> | null;
  fetched_at: Date | null;
  next_refresh_at: Date | null;
  last_error: string | null;
  attempts: number;
}

interface DumpSegment {
  start_ms?: number | null;
  end_ms?: number | null;
  confidence?: number | null;
  match?: string | null;
  adjusted?: boolean | null;
  offset_ms?: number | null;
}

interface ApiPayload {
  segments?: Partial<Record<"intro" | "recap" | "outro" | "preview", DumpSegment | null>>;
}

const SEGMENT_MAP: Record<"intro" | "recap" | "outro" | "preview", SkipSegment> = {
  intro: "intro",
  recap: "recap",
  outro: "credits",
  preview: "preview",
};

const FLAG_MAP: Record<SkipSegment, keyof SkipFlags> = {
  intro: "noIntro",
  recap: "noRecap",
  credits: "noCredits",
  preview: "noPreview",
};

function flagsFromState(state: StateRow | null): SkipFlags {
  const flags = emptySkipFlags();
  if (!state?.flags) return flags;
  flags.noIntro = state.flags.no_intro === true || state.flags.noIntro === true;
  flags.noRecap = state.flags.no_recap === true || state.flags.noRecap === true;
  flags.noCredits = state.flags.no_outro === true || state.flags.noCredits === true;
  flags.noPreview = state.flags.no_preview === true || state.flags.noPreview === true;
  return flags;
}

function retryAfterFromState(state: StateRow | null): number | null {
  if (!state?.next_refresh_at) return null;
  return Math.max(1, Math.ceil((state.next_refresh_at.getTime() - Date.now()) / 1000));
}

/**
 * A live SkipDB 429/error must also land in skipdb_sync_state. Otherwise the
 * next explicit providers=skipdb request sees only a provider row without
 * `fromApi` and ignores the transient TTL, hammering an already-limited API.
 */
async function markSkipdbApiTransient(
  identity: SkipdbIdentity,
  status: "error" | "rate_limited",
  nextRefreshAt: Date,
  lastError: string,
): Promise<void> {
  const season = identity.mediaType === "series" ? identity.season : 0;
  const episode = identity.mediaType === "series" ? identity.episode : 0;
  await query(
    `INSERT INTO skipdb_sync_state
       (imdb_id, media_type, season_number, episode_number, duration_ms, status,
        flags, priority, demand_count, fetched_at, next_refresh_at, attempts, last_error, updated_at)
     VALUES ($1,$2,$3,$4,$5,$6,'{}'::jsonb,100,1,NOW(),$7,1,$8,NOW())
     ON CONFLICT ON CONSTRAINT skipdb_sync_state_identity DO UPDATE SET
       status = EXCLUDED.status,
       fetched_at = NOW(),
       next_refresh_at = EXCLUDED.next_refresh_at,
       attempts = skipdb_sync_state.attempts + 1,
       last_error = EXCLUDED.last_error,
       updated_at = NOW()`,
    [identity.imdbId, identity.mediaType, season, episode, identity.durationMs, status, nextRefreshAt, lastError],
  );
}

function buildCut(rows: SegmentRow[], durationMs: number | null, requestedDurationMs: number | null): SkipCut | null {
  const variants: SkipVariant[] = [];
  const variantRows = new Map<SkipVariant, SegmentRow>();
  const selectedRows: SegmentRow[] = [];
  const flags = emptySkipFlags();
  let confidence: number | null = null;
  let sourceUpdatedAt: Date | null = null;

  const rank = (row: SegmentRow) => {
    if (row.source === "api") return (row.match ?? "").toLowerCase() === "exact" ? 0 : 2;
    return 1;
  };

  for (const segment of ["intro", "recap", "credits", "preview"] as const) {
    const candidates = rows
      .filter((row) => SEGMENT_MAP[row.segment_type] === segment)
      .sort((left, right) => {
        const rankDiff = rank(left) - rank(right);
        if (rankDiff !== 0) return rankDiff;
        return right.fetched_at.getTime() - left.fetched_at.getTime();
      });
    const row = candidates[0];
    if (!row) continue;

    if (row.confidence !== null && (confidence === null || row.confidence > confidence)) confidence = row.confidence;
    if (row.source_updated_at && (!sourceUpdatedAt || row.source_updated_at > sourceUpdatedAt)) {
      sourceUpdatedAt = row.source_updated_at;
    }

    const start = Math.max(0, row.start_ms / 1000);
    const end = row.end_ms === null ? null : Math.max(0, row.end_ms / 1000);
    if (row.start_ms === 0 && row.end_ms === 0) {
      flags[FLAG_MAP[segment]] = true;
      continue;
    }
    const rejected = validateSkipSegment(segment, start, end, durationMs ?? requestedDurationMs);
    const variant: SkipVariant = {
      segment,
      start,
      end,
      source: "skipdb",
      durationMs,
      confidence: row.confidence,
      rejected,
      selected: false,
      exact: row.source === "dump" || (row.match ?? "").toLowerCase() === "exact",
    };
    variants.push(variant);
    variantRows.set(variant, row);
  }

  const markers = {
    introStart: null,
    introEnd: null,
    recapStart: null,
    recapEnd: null,
    creditsStart: null,
    creditsEnd: null,
    previewStart: null,
    previewEnd: null,
  } as NormalizedSkipMarkers;
  for (const segment of ["intro", "recap", "credits", "preview"] as const) {
    const chosen = variants.find((variant) => variant.segment === segment && !variant.rejected);
    if (!chosen) continue;
    const fields: Record<SkipSegment, [keyof NormalizedSkipMarkers, keyof NormalizedSkipMarkers]> = {
      intro: ["introStart", "introEnd"],
      recap: ["recapStart", "recapEnd"],
      credits: ["creditsStart", "creditsEnd"],
      preview: ["previewStart", "previewEnd"],
    };
    const [startField, endField] = fields[segment];
    markers[startField] = chosen.start;
    markers[endField] = chosen.end;
    chosen.selected = true;
    const selectedRow = variantRows.get(chosen);
    if (selectedRow) selectedRows.push(selectedRow);
  }

  if (!hasAnyMarker(markers) && !flags.noIntro && !flags.noRecap && !flags.noCredits && !flags.noPreview) {
    return null;
  }
  return {
    durationMs,
    markers,
    variants,
    flags,
    confidence,
    sourceUpdatedAt,
    updatedAt: rows.reduce<Date | null>((latest, row) => (!latest || row.fetched_at > latest ? row.fetched_at : latest), null),
    exact: selectedRows.length > 0 && selectedRows.every(
      (row) => row.source === "dump" || (row.match ?? "").toLowerCase() === "exact",
    ),
  };
}

export async function readSkipdbSegments(identity: SkipdbIdentity): Promise<SkipdbReadResult> {
  const season = identity.mediaType === "series" ? identity.season : null;
  const episode = identity.mediaType === "series" ? identity.episode : null;

  const [segments, stateResult] = await Promise.all([
    query<SegmentRow>(
      `SELECT source, segment_type, duration_ms, start_ms, end_ms, confidence, match,
              offset_ms, fetched_at, source_updated_at
       FROM skipdb_segments
       WHERE imdb_id = $1 AND media_type = $2
         AND season_number IS NOT DISTINCT FROM $3
         AND episode_number IS NOT DISTINCT FROM $4
       ORDER BY fetched_at DESC`,
      [identity.imdbId, identity.mediaType, season, episode],
    ),
    query<StateRow>(
      `SELECT status, flags, fetched_at, next_refresh_at, last_error, attempts
       FROM skipdb_sync_state
       WHERE imdb_id = $1 AND media_type = $2
         AND season_number = $3 AND episode_number = $4
         AND duration_ms IS NOT DISTINCT FROM $5
       LIMIT 1`,
      [identity.imdbId, identity.mediaType, season ?? 0, episode ?? 0, identity.durationMs],
    ),
  ]);

  const state = stateResult.rows[0] ?? null;
  const stateFlags = flagsFromState(state);
  const retryAfter = retryAfterFromState(state);
  const hasStateFlags = stateFlags.noIntro || stateFlags.noRecap || stateFlags.noCredits || stateFlags.noPreview;

  let rows = segments.rows;
  if (state && (state.status === "ok" || state.status === "not_found") && state.fetched_at) {
    const apiFetchedAt = state.fetched_at.getTime();
    const sameDuration = (row: SegmentRow) => identity.durationMs === null
      ? row.duration_ms === null
      : row.duration_ms !== null && Math.abs(row.duration_ms - identity.durationMs) <= EXACT_DURATION_TOLERANCE_MS;

    // A fresh API not_found/no_* outranks an older dump row for the same cut.
    if (state.status === "not_found") {
      rows = rows.filter((row) => !(row.source === "dump" && sameDuration(row) && row.fetched_at.getTime() <= apiFetchedAt));
    }
    for (const segment of ["intro", "recap", "credits", "preview"] as const) {
      if (!stateFlags[FLAG_MAP[segment]]) continue;
      rows = rows.filter((row) => !(
        row.source === "dump"
        && SEGMENT_MAP[row.segment_type] === segment
        && sameDuration(row)
        && row.fetched_at.getTime() <= apiFetchedAt
      ));
    }
  }

  if (rows.length === 0) {
    const status = hasStateFlags
      ? "done"
      : state?.status === "error"
        ? "error"
        : state?.status === "rate_limited"
          ? "rate_limited"
          : state?.status === "ok" || state?.status === "not_found"
            ? "not_found"
            : "pending";
    return {
      exact: false,
      entry: {
        status,
        markers: null,
        updatedAt: state?.fetched_at ?? null,
        variants: [],
        flags: stateFlags,
        durationMs: identity.durationMs,
        retryAfter: status === "not_found" || status === "done" ? null : retryAfter,
        nextRefreshAt: state?.next_refresh_at ?? null,
        cuts: [],
        fromApi: Boolean(state?.fetched_at),
      },
    };
  }

  const groups = new Map<string, { durationMs: number | null; rows: SegmentRow[] }>();
  for (const row of rows) {
    const key = row.duration_ms === null ? "null" : String(row.duration_ms);
    const group = groups.get(key) ?? { durationMs: row.duration_ms, rows: [] };
    group.rows.push(row);
    groups.set(key, group);
  }

  const cuts: SkipCut[] = [];
  for (const group of groups.values()) {
    const cut = buildCut(group.rows, group.durationMs, identity.durationMs);
    if (cut) cuts.push(cut);
  }

  let selected: SkipCut | null = null;
  let exact = false;
  const requested = identity.durationMs;
  if (typeof requested === "number" && requested > 0) {
    const exactCuts = cuts
      .filter((cut) => cut.exact === true
        && cut.durationMs !== null
        && Math.abs(cut.durationMs - requested) <= EXACT_DURATION_TOLERANCE_MS)
      .sort((left, right) => Math.abs((left.durationMs ?? 0) - requested) - Math.abs((right.durationMs ?? 0) - requested));
    if (exactCuts.length > 0) {
      selected = exactCuts[0];
      exact = true;
    }
  }
  if (!selected) {
    const known = cuts
      .filter((cut): cut is SkipCut & { durationMs: number } => cut.durationMs !== null)
      .sort((left, right) => {
        const target = requested ?? 0;
        return Math.abs(left.durationMs - target) - Math.abs(right.durationMs - target);
      });
    selected = known[0]
      ?? cuts.find((cut) => cut.durationMs === null)
      ?? cuts.sort((left, right) => (right.updatedAt?.getTime() ?? 0) - (left.updatedAt?.getTime() ?? 0))[0]
      ?? null;
  }

  if (!selected) {
    return {
      exact: false,
      entry: {
        status: state?.status === "ok" ? "not_found" : state?.status === "error" ? "error" : "pending",
        markers: null,
        updatedAt: state?.fetched_at ?? null,
        variants: [],
        flags: stateFlags,
        durationMs: identity.durationMs,
        retryAfter,
        nextRefreshAt: state?.next_refresh_at ?? null,
        cuts,
        fromApi: Boolean(state?.fetched_at),
      },
    };
  }

  selected.exact = exact;

  const flags = { ...selected.flags };
  for (const segment of ["intro", "recap", "credits", "preview"] as const) {
    const [startField, endField] = segment === "intro" ? ["introStart", "introEnd"]
      : segment === "recap" ? ["recapStart", "recapEnd"]
        : segment === "credits" ? ["creditsStart", "creditsEnd"]
          : ["previewStart", "previewEnd"];
    if (selected.markers[startField as keyof NormalizedSkipMarkers] === null) {
      if (stateFlags[FLAG_MAP[segment]]) flags[FLAG_MAP[segment]] = true;
    }
  }

  const status = hasAnyMarker(selected.markers) || flags.noIntro || flags.noRecap || flags.noCredits || flags.noPreview
    ? "done"
    : "not_found";

  return {
    exact,
    entry: {
      status,
      markers: selected.markers,
      updatedAt: selected.updatedAt,
      variants: selected.variants,
      flags,
      durationMs: selected.durationMs ?? identity.durationMs,
      confidence: selected.confidence,
      sourceUpdatedAt: selected.sourceUpdatedAt,
      retryAfter: status === "done" ? null : retryAfter,
      nextRefreshAt: state?.next_refresh_at ?? null,
      cuts,
      exact,
      fromApi: Boolean(state?.fetched_at),
    },
  };
}

export async function recordSkipdbDemand(identity: SkipdbIdentity, priority = 100): Promise<void> {
  const season = identity.mediaType === "series" ? identity.season : 0;
  const episode = identity.mediaType === "series" ? identity.episode : 0;
  await query(
    `INSERT INTO skipdb_sync_state
       (imdb_id, media_type, season_number, episode_number, duration_ms, priority,
        demand_count, last_requested_at, next_refresh_at, updated_at)
     VALUES ($1,$2,$3,$4,$5,$6,1,NOW(),NOW(),NOW())
     ON CONFLICT ON CONSTRAINT skipdb_sync_state_identity DO UPDATE SET
       priority = GREATEST(skipdb_sync_state.priority, EXCLUDED.priority),
       demand_count = skipdb_sync_state.demand_count + 1,
       last_requested_at = NOW(),
       next_refresh_at = LEAST(skipdb_sync_state.next_refresh_at, NOW()),
       updated_at = NOW()`,
    [identity.imdbId, identity.mediaType, season, episode, identity.durationMs, priority],
  );
}

export async function recordSkipdbExactHit(): Promise<void> {
  await query(
    `INSERT INTO provider_usage (provider, day, requests, exact_hits)
     VALUES ('skipdb', (NOW() AT TIME ZONE 'UTC')::date, 0, 1)
     ON CONFLICT (provider, day) DO UPDATE SET
       exact_hits = provider_usage.exact_hits + 1,
       updated_at = NOW()`,
  );
}

export async function fetchSkipdbApiEntry(
  identity: SkipdbIdentity,
  tmdbId: number,
  mediaType: "movie" | "tv",
): Promise<SkipProviderEntry> {
  if (!/^tt\d{5,12}$/.test(identity.imdbId)) {
    return { status: "unavailable", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags(), reason: "imdb_id_required" };
  }

  if (!(await providerMediaAvailable("skipdb_api", { tmdbId, season: identity.season, episode: identity.episode }))) {
    return {
      status: "rate_limited",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter: secondsUntilUtcMidnight(),
    };
  }

  const reservation = await reserveProviderRequest("skipdb_api", {
    background: false,
    dailyLimit: SKIPDB_API_DAILY_LIMIT,
    backgroundLimit: null,
  });
  if (reservation !== "ok") {
    return {
      status: "rate_limited",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter: secondsUntilUtcMidnight(),
    };
  }

  const acquired = await acquireProviderToken(
    "skipdb_api",
    SKIPDB_API_CAPACITY,
    SKIPDB_API_REFILL_PER_SEC,
    { timeoutMs: 2_000 },
  );
  if (!acquired) {
    return {
      status: "rate_limited",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter: Math.max(1, Math.ceil(1 / Math.max(0.1, SKIPDB_API_REFILL_PER_SEC))),
    };
  }

  const params = new URLSearchParams({ imdb_id: identity.imdbId, adjust: "conservative" });
  if (identity.mediaType === "series") {
    params.set("season", String(identity.season));
    params.set("episode", String(identity.episode));
  }
  if (identity.durationMs && identity.durationMs > 0) {
    params.set("duration", String(Math.round(identity.durationMs / 1000)));
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/segments?${params}`, {
      headers: { Accept: "application/json", "User-Agent": "KinoAPI/1.0" },
      signal: AbortSignal.timeout(10_000),
    });
  } catch {
    const transientUntil = new Date(Date.now() + 10 * 60_000);
    await markSkipdbApiTransient(identity, "error", transientUntil, "network error").catch(() => undefined);
    return {
      status: "error",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter: 600,
      nextRefreshAt: transientUntil,
      fromApi: true,
    };
  }

  await recordProviderResponse("skipdb_api", response.headers);
  await recordProviderMediaResponse("skipdb_api", {
    tmdbId,
    season: identity.season,
    episode: identity.episode,
  }, response.headers);

  if (response.status === 429) {
    const retryAfter = retryAfterFromHeaders(response.headers, 60);
    const transientUntil = new Date(Date.now() + retryAfter * 1000);
    await markSkipdbApiTransient(identity, "rate_limited", transientUntil, "HTTP 429").catch(() => undefined);
    return {
      status: "rate_limited",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter,
      nextRefreshAt: transientUntil,
      fromApi: true,
    };
  }
  if (!response.ok) {
    const transientUntil = new Date(Date.now() + 10 * 60_000);
    await markSkipdbApiTransient(identity, "error", transientUntil, `HTTP ${response.status}`).catch(() => undefined);
    return {
      status: "error",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      durationMs: identity.durationMs,
      retryAfter: 600,
      nextRefreshAt: transientUntil,
      fromApi: true,
    };
  }

  let payload: ApiPayload;
  try {
    payload = await response.json() as ApiPayload;
  } catch {
    return { status: "error", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags(), durationMs: identity.durationMs, retryAfter: 60 };
  }

  const flags = emptySkipFlags();
  const records: Array<[string, number, number | null, number | null, string | null, number | null, number | null]> = [];
  for (const key of ["intro", "recap", "outro", "preview"] as const) {
    const segment = payload.segments?.[key];
    if (!segment || typeof segment.start_ms !== "number") continue;
    if (segment.start_ms === 0 && segment.end_ms === 0) {
      flags[FLAG_MAP[SEGMENT_MAP[key]]] = true;
      continue;
    }
    records.push([
      key,
      segment.start_ms,
      segment.end_ms ?? null,
      identity.durationMs,
      segment.match ?? null,
      segment.offset_ms ?? null,
      typeof segment.confidence === "number" ? segment.confidence : null,
    ]);
  }

  await withClient(async (client) => {
    await client.query("BEGIN");
    try {
      const season = identity.mediaType === "series" ? identity.season : null;
      const episode = identity.mediaType === "series" ? identity.episode : null;
      await client.query(
        `DELETE FROM skipdb_segments
         WHERE imdb_id=$1 AND media_type=$2
           AND season_number IS NOT DISTINCT FROM $3
           AND episode_number IS NOT DISTINCT FROM $4
           AND duration_ms IS NOT DISTINCT FROM $5
           AND source='api'`,
        [identity.imdbId, identity.mediaType, season, episode, identity.durationMs],
      );
      for (const record of records) {
        await client.query(
          `INSERT INTO skipdb_segments
             (source, imdb_id, media_type, season_number, episode_number, segment_type,
              duration_ms, start_ms, end_ms, match, offset_ms, confidence, fetched_at)
           VALUES ('api',$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,NOW())`,
          [identity.imdbId, identity.mediaType, season, episode, record[0], record[3], record[1], record[2], record[4], record[5], record[6]],
        );
      }

      const hasData = records.length > 0 || Object.values(flags).some(Boolean);
      const nextRefresh = hasData ? POSITIVE_TTL_MS : NEGATIVE_TTL_MS;
      await client.query(
        `INSERT INTO skipdb_sync_state
           (imdb_id, media_type, season_number, episode_number, duration_ms, status,
            flags, fetched_at, next_refresh_at, attempts, last_error, updated_at)
         VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,NOW(),NOW()+($8::bigint * INTERVAL '1 millisecond'),1,NULL,NOW())
         ON CONFLICT ON CONSTRAINT skipdb_sync_state_identity DO UPDATE SET
           status = EXCLUDED.status,
           flags = EXCLUDED.flags,
           fetched_at = NOW(),
           next_refresh_at = EXCLUDED.next_refresh_at,
           attempts = skipdb_sync_state.attempts + 1,
           last_error = NULL,
           updated_at = NOW()`,
        [identity.imdbId, identity.mediaType, season ?? 0, episode ?? 0, identity.durationMs,
          hasData ? "ok" : "not_found", JSON.stringify(flags), nextRefresh],
      );

      await client.query(
        `DELETE FROM skip_timestamp_cuts
         WHERE tmdb_id=$1 AND media_type=$2
           AND season_number IS NOT DISTINCT FROM $3
           AND episode_number IS NOT DISTINCT FROM $4
           AND provider='skipdb'`,
        [tmdbId, mediaType, identity.mediaType === "series" ? identity.season : null, identity.mediaType === "series" ? identity.episode : null],
      );
      await client.query(
        `DELETE FROM skip_timestamp_providers
         WHERE tmdb_id=$1 AND media_type=$2
           AND season_number IS NOT DISTINCT FROM $3
           AND episode_number IS NOT DISTINCT FROM $4
           AND provider='skipdb'`,
        [tmdbId, mediaType, identity.mediaType === "series" ? identity.season : null, identity.mediaType === "series" ? identity.episode : null],
      );
      // Do not delete the flat row here.  skip_timestamps is the canonical
      // merged cache and may contain TheIntroDB/AniSkip segments for this cut;
      // deleting it would discard those provider rows and force clients back
      // to the providers.  invalidating skip_timestamp_cuts/providers is enough:
      // the next request recomputes the canonical row through
      // persistSkipMarkers(), and shouldFetchSkipProvider() makes sure the
      // provider data is refreshed first when it is stale.
      await client.query("COMMIT");
    } catch (cause) {
      await client.query("ROLLBACK");
      throw cause;
    }
  });

  return (await readSkipdbSegments(identity)).entry;
}

export async function skipdbCounts(): Promise<{ dumpRows: number; apiRows: number }> {
  const result = await query<{ source: string; count: string }>(
    `SELECT source, count(*)::text AS count FROM skipdb_segments GROUP BY source`,
  );
  const counts = { dumpRows: 0, apiRows: 0 };
  for (const row of result.rows) {
    if (row.source === "dump") counts.dumpRows = Number(row.count) || 0;
    if (row.source === "api") counts.apiRows = Number(row.count) || 0;
  }
  return counts;
}
