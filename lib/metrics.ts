import { query } from "./db";

export interface ApiMetricItem {
  keyPrefix: string;
  endpoint: string;
  status: number;
  durationMs: number;
}

export function normalizeEndpoint(pathSegments: string[]): string {
  if (!pathSegments || pathSegments.length === 0) return "/api/v1";
  const [p0, p1, p2, p3, p4] = pathSegments;

  if (p0 === "titles") {
    if (p1 === "search") return "/api/v1/titles/search";
    if (p1 === "batch") return "/api/v1/titles/batch";
    if (p1 === "by") {
      if (p4 === "similar" || p3 === "similar") return "/api/v1/titles/similar";
      if (p4 === "credits" || p3 === "credits") return "/api/v1/titles/credits";
      return `/api/v1/titles/by/${p2 || "id"}`;
    }
    if (p1 === "movie" || p1 === "tv") {
      if (p3 === "similar" || p4 === "similar") return "/api/v1/titles/similar";
      if (p3 === "credits" || p4 === "credits") return "/api/v1/titles/credits";
      return `/api/v1/titles/${p1}`;
    }
    return "/api/v1/titles";
  }

  if (p0 === "tv") {
    if (pathSegments.includes("episodes")) return "/api/v1/tv/episodes";
    if (pathSegments.includes("seasons")) return "/api/v1/tv/seasons";
    return "/api/v1/tv";
  }

  if (p0 === "anime") {
    if (pathSegments.includes("episodes")) return "/api/v1/anime/episodes";
    if (pathSegments.includes("mappings")) return "/api/v1/anime/mappings";
    return "/api/v1/anime";
  }

  if (p0 === "catalog") return "/api/v1/catalog";
  if (p0 === "search" && p1 === "suggest") return "/api/v1/search/suggest";
  if (p0 === "search") return "/api/v1/search";
  if (p0 === "stats") return "/api/v1/stats";
  if (p0 === "changes") return "/api/v1/changes";
  if (p0 === "sync") return "/api/v1/sync";

  return `/api/v1/${p0}`;
}

export function extractKeyPrefix(tokenOrKey: string | null | undefined): string {
  if (!tokenOrKey) return "anonymous";
  const clean = tokenOrKey.trim();
  if (clean.startsWith("kino_live_")) {
    return clean.slice(0, 18);
  }
  return "system";
}

interface AggregatedMetric {
  bucketHour: string;
  keyPrefix: string;
  endpoint: string;
  status: number;
  requests: number;
  totalDurationMs: number;
  maxDurationMs: number;
}

const pendingQueue: ApiMetricItem[] = [];
let flushTimeout: NodeJS.Timeout | null = null;
let isFlushing = false;

function getHourBucket(date = new Date()): string {
  const d = new Date(date);
  d.setMinutes(0, 0, 0);
  return d.toISOString();
}

export function recordApiMetric(metric: ApiMetricItem) {
  pendingQueue.push(metric);

  if (pendingQueue.length >= 100) {
    void flushMetrics();
  } else if (!flushTimeout) {
    flushTimeout = setTimeout(() => {
      flushTimeout = null;
      void flushMetrics();
    }, 10_000);
  }
}

export async function flushMetrics(): Promise<void> {
  if (isFlushing || pendingQueue.length === 0) return;
  isFlushing = true;

  if (flushTimeout) {
    clearTimeout(flushTimeout);
    flushTimeout = null;
  }

  const items = pendingQueue.splice(0, pendingQueue.length);
  if (items.length === 0) {
    isFlushing = false;
    return;
  }

  const map = new Map<string, AggregatedMetric>();
  const defaultBucket = getHourBucket();

  for (const item of items) {
    const key = `${defaultBucket}|${item.keyPrefix}|${item.endpoint}|${item.status}`;
    const existing = map.get(key);
    if (existing) {
      existing.requests += 1;
      existing.totalDurationMs += item.durationMs;
      if (item.durationMs > existing.maxDurationMs) {
        existing.maxDurationMs = item.durationMs;
      }
    } else {
      map.set(key, {
        bucketHour: defaultBucket,
        keyPrefix: item.keyPrefix,
        endpoint: item.endpoint,
        status: item.status,
        requests: 1,
        totalDurationMs: item.durationMs,
        maxDurationMs: item.durationMs,
      });
    }
  }

  const records = Array.from(map.values());
  if (records.length === 0) {
    isFlushing = false;
    return;
  }

  try {
    const bucketHours = records.map((r) => r.bucketHour);
    const keyPrefixes = records.map((r) => r.keyPrefix);
    const endpoints = records.map((r) => r.endpoint);
    const statuses = records.map((r) => r.status);
    const requests = records.map((r) => r.requests);
    const totals = records.map((r) => r.totalDurationMs);
    const maxes = records.map((r) => r.maxDurationMs);

    await query(
      `INSERT INTO api_metrics_hourly (
         bucket_hour, key_prefix, endpoint_category, status_code, requests, total_duration_ms, max_duration_ms
       )
       SELECT
         b::timestamptz, k, e, s::int, r::int, t::bigint, m::int
       FROM UNNEST($1::timestamptz[], $2::text[], $3::text[], $4::int[], $5::int[], $6::bigint[], $7::int[])
         AS t(b, k, e, s, r, t, m)
       ORDER BY b::timestamptz, k, e, s::int
       ON CONFLICT (bucket_hour, key_prefix, endpoint_category, status_code) DO UPDATE SET
         requests = api_metrics_hourly.requests + EXCLUDED.requests,
         total_duration_ms = api_metrics_hourly.total_duration_ms + EXCLUDED.total_duration_ms,
         max_duration_ms = GREATEST(api_metrics_hourly.max_duration_ms, EXCLUDED.max_duration_ms)`,
      [bucketHours, keyPrefixes, endpoints, statuses, requests, totals, maxes],
    );
  } catch (cause) {
    console.warn("[metrics] Failed to flush api metrics to db", cause);
  } finally {
    isFlushing = false;
  }
}
