import type { MediaType } from "./types";

export interface CachedRecommendation {
  id: number;
  type: MediaType;
  score: number;
}

export interface CompactRecommendationCache {
  v: 1;
  r: number[];
}

export interface LegacyRecommendationCache {
  data: unknown[];
  meta?: { count?: number; scoring?: string };
}

export const RECOMMENDATION_CACHE_FORMAT = 1;

export function encodeRecommendationCache(items: CachedRecommendation[]): CompactRecommendationCache {
  const r: number[] = [];
  for (const item of items) {
    if (!Number.isInteger(item.id) || item.id <= 0) throw new Error(`Invalid recommendation id: ${item.id}`);
    if (item.type !== "movie" && item.type !== "tv") throw new Error(`Invalid recommendation type: ${item.type}`);
    if (!Number.isFinite(item.score)) throw new Error(`Invalid recommendation score: ${item.score}`);
    r.push(item.id, item.type === "movie" ? 0 : 1, Number(item.score.toFixed(4)));
  }
  return { v: RECOMMENDATION_CACHE_FORMAT, r };
}

export function decodeRecommendationCache(payload: unknown): CachedRecommendation[] | null {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  const record = payload as Record<string, unknown>;
  if (record.v !== RECOMMENDATION_CACHE_FORMAT || !Array.isArray(record.r)) return null;
  if (record.r.length % 3 !== 0) return null;

  const items: CachedRecommendation[] = [];
  for (let index = 0; index < record.r.length; index += 3) {
    const id = record.r[index];
    const type = record.r[index + 1];
    const score = record.r[index + 2];
    if (typeof id !== "number" || !Number.isInteger(id) || id <= 0) return null;
    if (type !== 0 && type !== 1) return null;
    if (typeof score !== "number" || !Number.isFinite(score)) return null;
    items.push({ id, type: type === 0 ? "movie" : "tv", score });
  }
  return items;
}

export function isLegacyRecommendationCache(payload: unknown): payload is LegacyRecommendationCache {
  return Boolean(payload && typeof payload === "object" && !Array.isArray(payload)
    && Array.isArray((payload as { data?: unknown }).data));
}

export function mergeCachedRecommendationResources<T extends object>(
  items: CachedRecommendation[],
  resources: Map<string, T>,
): Array<T & { recommendationScore: number }> {
  return items.flatMap((item) => {
    const resource = resources.get(`${item.id}:${item.type}`);
    return resource ? [{ ...resource, recommendationScore: item.score }] : [];
  });
}
