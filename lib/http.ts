import { createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { query } from "./db";
import { hashToken, isDatabaseApiKey } from "./auth";
import { isPlaceholderSecret } from "./secret-validation";

export type ApiErrorCode =
  | "UNAUTHORIZED"
  | "FORBIDDEN"
  | "NOT_FOUND"
  | "INVALID_REQUEST"
  | "DATABASE_UNAVAILABLE"
  | "UPSTREAM_UNAVAILABLE"
  | "RATE_LIMITED"
  | "IP_BANNED"
  | "INTERNAL_ERROR";

export function json(data: unknown, init: ResponseInit = {}) {
  return NextResponse.json(data, {
    ...init,
    headers: {
      "Cache-Control": "private, no-store",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Expose-Headers": "X-Request-Id, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Scope, Retry-After",
      "Vary": "Accept-Language",
      ...init.headers,
    },
  });
}

export function error(status: number, code: ApiErrorCode, message: string, details?: unknown) {
  return NextResponse.json(
    { error: { code, message, ...(details === undefined ? {} : { details }) } },
    { status, headers: {
      "Cache-Control": "no-store",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Expose-Headers": "X-Request-Id, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Scope, Retry-After",
      "Vary": "Accept-Language",
    } },
  );
}

function constantTimeSecretEquals(left: string, right: string): boolean {
  const leftHash = createHash("sha256").update(left).digest();
  const rightHash = createHash("sha256").update(right).digest();
  return timingSafeEqual(leftHash, rightHash);
}

export function isMasterApiKey(request: NextRequest): boolean {
  if (process.env.DISABLE_API_AUTH === "true") return true;
  const keys = (process.env.API_KEYS ?? "")
    .split(",")
    .map((key) => key.trim())
    .filter((key) => key && !isPlaceholderSecret(key));
  const token = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "");
  const apiKey = request.headers.get("x-api-key");
  const candidate = token || apiKey;
  if (!candidate || keys.length === 0) return false;
  let matched = false;
  for (const key of keys) {
    if (constantTimeSecretEquals(candidate, key)) matched = true;
  }
  return matched;
}

export async function authorize(request: NextRequest) {
  if (isMasterApiKey(request)) return true;
  const candidate = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key");
  if (!candidate) return false;
  if (!isDatabaseApiKey(candidate)) return false;
  const result = await query<{ id: number }>(
    `WITH candidate AS MATERIALIZED (
       SELECT k.id,k.last_used_at FROM user_api_keys k JOIN users u ON k.user_id=u.id
       WHERE k.key_hash=$1 AND k.revoked_at IS NULL AND (u.telegram_id IS NOT NULL OR u.is_service)
     ), touched AS (
       UPDATE user_api_keys k SET last_used_at=NOW() FROM candidate c
       WHERE k.id=c.id AND (c.last_used_at IS NULL OR c.last_used_at < NOW()-INTERVAL '5 minutes')
       RETURNING k.id
     ) SELECT id FROM candidate LIMIT 1`, [hashToken(candidate)],
  );
  return Boolean(result.rows[0]);
}

export function integer(value: string | null, fallback: number, min: number, max: number) {
  if (value === null || value.trim() === "") return fallback;
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

export function splitList(value: string | null) {
  return value?.split(",").map((part) => part.trim()).filter(Boolean) ?? [];
}

export function finiteNumber(value: string | null, options: { min?: number; max?: number } = {}) {
  if (value === null || value.trim() === "") return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return null;
  if (options.min !== undefined && parsed < options.min) return null;
  if (options.max !== undefined && parsed > options.max) return null;
  return parsed;
}
