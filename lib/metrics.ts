import { query } from "./db";

export interface ApiMetricItem {
  keyPrefix: string;
  endpoint: string;
  status: number;
  durationMs: number;
  /** Epoch milliseconds when the request happened; defaults to record time. */
  timestamp?: number;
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
  if (clean.startsWith("kino_live_") || clean.startsWith("KinoAPI")) {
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

const MAX_PENDING_METRICS = 10_000;
const FLUSH_INTERVAL_MS = 10_000;
const pendingQueue: ApiMetricItem[] = [];
let flushTimeout: NodeJS.Timeout | null = null;
let flushPromise: Promise<void> | null = null;

function getHourBucket(timestamp = Date.now()): string {
  const d = new Date(timestamp);
  d.setMinutes(0, 0, 0);
  return d.toISOString();
}

function scheduleFlush(delayMs = FLUSH_INTERVAL_MS) {
  if (flushTimeout) return;
  flushTimeout = setTimeout(() => {
    flushTimeout = null;
    void flushMetrics();
  }, delayMs);
  flushTimeout.unref?.();
}

export function recordApiMetric(metric: ApiMetricItem) {
  pendingQueue.push({ ...metric, timestamp: metric.timestamp ?? Date.now() });
  if (pendingQueue.length > MAX_PENDING_METRICS) {
    pendingQueue.splice(0, pendingQueue.length - MAX_PENDING_METRICS);
  }

  if (pendingQueue.length >= 100) {
    void flushMetrics();
  } else if (!flushTimeout) {
    scheduleFlush();
  }
}

async function doFlushMetrics(): Promise<void> {
  if (flushTimeout) {
    clearTimeout(flushTimeout);
    flushTimeout = null;
  }
  const items = pendingQueue.splice(0, pendingQueue.length);
  if (items.length === 0) return;

  const map = new Map<string, AggregatedMetric>();
  for (const item of items) {
    const bucketHour = getHourBucket(item.timestamp ?? Date.now());
    const key = `${bucketHour}|${item.keyPrefix}|${item.endpoint}|${item.status}`;
    const existing = map.get(key);
    if (existing) {
      existing.requests += 1;
      existing.totalDurationMs += item.durationMs;
      if (item.durationMs > existing.maxDurationMs) {
        existing.maxDurationMs = item.durationMs;
      }
    } else {
      map.set(key, {
        bucketHour,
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
  if (records.length === 0) return;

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
    // Keep the batch for the next retry instead of dropping metrics on a
    // transient database error. Failed items go first, ahead of newer ones.
    pendingQueue.unshift(...items);
    if (pendingQueue.length > MAX_PENDING_METRICS) {
      pendingQueue.length = MAX_PENDING_METRICS;
    }
    console.warn("[metrics] Failed to flush api metrics to db", cause);
    scheduleFlush();
  }
}

export function flushMetrics(): Promise<void> {
  if (flushPromise) return flushPromise;
  flushPromise = doFlushMetrics().finally(() => {
    flushPromise = null;
  });
  return flushPromise;
}

let shutdownHooksInstalled = false;

function installShutdownHooks() {
  if (shutdownHooksInstalled) return;
  shutdownHooksInstalled = true;
  const flushOnShutdown = () => {
    void flushMetrics();
  };
  process.once("SIGTERM", flushOnShutdown);
  process.once("SIGINT", flushOnShutdown);
}

installShutdownHooks();
