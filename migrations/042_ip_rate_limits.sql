-- Per-IP rate limiting, statistics and temporary bans.
-- API keys remain the authentication mechanism; they are not rate-limit buckets anymore.
CREATE TABLE IF NOT EXISTS ip_rate_limits (
  ip TEXT PRIMARY KEY,
  requests INTEGER NOT NULL DEFAULT 1,
  window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  blocked_until TIMESTAMPTZ,
  total_requests BIGINT NOT NULL DEFAULT 0,
  blocked_requests BIGINT NOT NULL DEFAULT 0,
  first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_endpoint TEXT,
  last_user_agent TEXT,
  last_key_prefix TEXT,
  banned_until TIMESTAMPTZ,
  ban_reason TEXT,
  banned_at TIMESTAMPTZ,
  banned_by TEXT
);

CREATE INDEX IF NOT EXISTS ip_rate_limits_last_seen
  ON ip_rate_limits (last_seen_at DESC);

CREATE INDEX IF NOT EXISTS ip_rate_limits_banned
  ON ip_rate_limits (banned_until)
  WHERE banned_until IS NOT NULL;

CREATE INDEX IF NOT EXISTS ip_rate_limits_blocked
  ON ip_rate_limits (blocked_until)
  WHERE blocked_until IS NOT NULL;
