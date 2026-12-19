import { recordApiMetric } from "./metrics";

/** Record cache outcomes in the existing hourly metrics table. */
export function recordCacheMetric(namespace: string, outcome: string): void {
  try {
    recordApiMetric({
      keyPrefix: "cache",
      endpoint: `cache:${namespace}:${outcome}`,
      status: 200,
      durationMs: 0,
    });
  } catch {
    // Metrics must never break a cache request.
  }
}
