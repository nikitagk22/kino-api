import { isIP } from "node:net";
import { query } from "./db";
import { normalizeClientIp } from "./rate-limit";

export interface IpStat {
  ip: string;
  requests: number;
  total_requests: string;
  blocked_requests: string;
  blocked_until: Date | string | null;
  banned_until: Date | string | null;
  ban_reason: string | null;
  banned_at: Date | string | null;
  banned_by: string | null;
  first_seen_at: Date | string;
  last_seen_at: Date | string;
  last_endpoint: string | null;
  last_user_agent: string | null;
  last_key_prefix: string | null;
  last_limit: number | null;
  over_limit_requests: number;
  over_limit_window_started_at: Date | string;
  is_banned: boolean;
}

export interface IpStatsSummary {
  tracked_ips: number;
  active_ips: number;
  banned_ips: number;
  total_requests: string;
  blocked_requests: string;
}

export type IpStatsSort = "requests" | "total" | "blocked" | "recent";

const SORT_SQL: Record<IpStatsSort, string> = {
  requests: "requests DESC, last_seen_at DESC",
  total: "total_requests DESC, last_seen_at DESC",
  blocked: "blocked_requests DESC, last_seen_at DESC",
  recent: "last_seen_at DESC",
};

const STAT_COLUMNS = `ip,
  CASE WHEN window_started_at >= NOW() - INTERVAL '1 second' THEN requests ELSE 0 END AS requests,
  total_requests, blocked_requests, blocked_until, banned_until, ban_reason,
  banned_at, banned_by, first_seen_at, last_seen_at, last_endpoint,
  last_user_agent, last_key_prefix, last_limit, over_limit_requests,
  over_limit_window_started_at,
  (banned_until IS NOT NULL AND banned_until > NOW()) AS is_banned`;

export function normalizeIpInput(value: string): string | null {
  const cleaned = normalizeClientIp(value);
  return isIP(cleaned) ? cleaned : null;
}

export function parseBanMinutes(value: unknown): number | null {
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 43_200) return null;
  return parsed;
}

export function parseBanReason(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const reason = value.trim().slice(0, 300);
  return reason || null;
}

export function parseIpStatsSort(value: string | null): IpStatsSort {
  return value === "total" || value === "blocked" || value === "recent" ? value : "requests";
}

export async function listIpStats(options: {
  q?: string;
  sort?: IpStatsSort;
  limit?: number;
  offset?: number;
  bannedOnly?: boolean;
}) {
  const rawQuery = (options.q ?? "").trim().slice(0, 100);
  const q = normalizeIpInput(rawQuery) ?? rawQuery;
  const sort = options.sort ?? "requests";
  const limit = Math.min(200, Math.max(1, options.limit ?? 50));
  const offset = Math.min(100_000, Math.max(0, options.offset ?? 0));
  const bannedOnly = Boolean(options.bannedOnly);

  const [rows, count, summary] = await Promise.all([
    query<IpStat>(
      `SELECT ${STAT_COLUMNS}
       FROM ip_rate_limits
       WHERE ($1 = '' OR ip = $1 OR ip ILIKE '%' || $1 || '%')
         AND ($2 = FALSE OR (banned_until IS NOT NULL AND banned_until > NOW()))
       ORDER BY ${SORT_SQL[sort]}
       LIMIT $3 OFFSET $4`,
      [q, bannedOnly, limit, offset],
    ),
    query<{ count: string }>(
      `SELECT count(*)::text AS count
       FROM ip_rate_limits
       WHERE ($1 = '' OR ip = $1 OR ip ILIKE '%' || $1 || '%')
         AND ($2 = FALSE OR (banned_until IS NOT NULL AND banned_until > NOW()))`,
      [q, bannedOnly],
    ),
    query<IpStatsSummary>(
      `SELECT count(*)::int AS tracked_ips,
              count(*) FILTER (WHERE last_seen_at > NOW() - INTERVAL '5 minutes')::int AS active_ips,
              count(*) FILTER (WHERE banned_until IS NOT NULL AND banned_until > NOW())::int AS banned_ips,
              COALESCE(sum(total_requests), 0)::text AS total_requests,
              COALESCE(sum(blocked_requests), 0)::text AS blocked_requests
       FROM ip_rate_limits`,
    ),
  ]);

  return {
    items: rows.rows,
    total: Number(count.rows[0]?.count ?? 0),
    summary: summary.rows[0] ?? {
      tracked_ips: 0,
      active_ips: 0,
      banned_ips: 0,
      total_requests: "0",
      blocked_requests: "0",
    },
    limit,
    offset,
  };
}

export async function banIp(options: {
  ip: string;
  minutes: number;
  reason?: string | null;
  actor: string;
}) {
  const ip = normalizeIpInput(options.ip);
  if (!ip) throw new Error("INVALID_IP");
  const minutes = parseBanMinutes(options.minutes);
  if (!minutes) throw new Error("INVALID_MINUTES");
  const reason = parseBanReason(options.reason);
  const result = await query<IpStat>(
    `INSERT INTO ip_rate_limits
       (ip, requests, window_started_at, total_requests, first_seen_at, last_seen_at,
        banned_until, ban_reason, banned_at, banned_by)
     VALUES ($1, 0, NOW(), 0, NOW(), NOW(),
             NOW() + make_interval(mins => $2::int), $3, NOW(), $4)
     ON CONFLICT (ip) DO UPDATE SET
       banned_until = GREATEST(COALESCE(ip_rate_limits.banned_until, NOW()), EXCLUDED.banned_until),
       ban_reason = EXCLUDED.ban_reason,
       banned_at = NOW(),
       banned_by = EXCLUDED.banned_by,
       blocked_until = NULL,
       over_limit_requests = 0,
       over_limit_window_started_at = NOW()
     RETURNING ${STAT_COLUMNS}`,
    [ip, minutes, reason, options.actor.slice(0, 100)],
  );
  return result.rows[0];
}

export async function unbanIp(ipValue: string) {
  const ip = normalizeIpInput(ipValue);
  if (!ip) throw new Error("INVALID_IP");
  const result = await query<IpStat>(
    `UPDATE ip_rate_limits
     SET banned_until = NULL, ban_reason = NULL, banned_at = NULL, banned_by = NULL,
         blocked_until = NULL, over_limit_requests = 0,
         over_limit_window_started_at = NOW()
     WHERE ip = $1
     RETURNING ${STAT_COLUMNS}`,
    [ip],
  );
  return result.rows[0] ?? null;
}
