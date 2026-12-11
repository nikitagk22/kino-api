CREATE TABLE IF NOT EXISTS api_key_rate_limits (
  identity_hash TEXT PRIMARY KEY,
  requests INTEGER NOT NULL DEFAULT 1,
  window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  blocked_until TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS api_key_rate_limits_blocked ON api_key_rate_limits (blocked_until) WHERE blocked_until IS NOT NULL;
