-- Shared fixed-window quotas for lazy external providers. Unlike an
-- in-process token bucket, this remains correct when API replicas scale out.
CREATE TABLE IF NOT EXISTS provider_rate_limits (
  provider TEXT PRIMARY KEY,
  window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  requests INTEGER NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_provider_rate_limits_updated
  ON provider_rate_limits (updated_at);
