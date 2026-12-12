-- Per-key IP rate overrides and automatic bans for sustained over-limit traffic.
ALTER TABLE ip_rate_limits
  ADD COLUMN IF NOT EXISTS over_limit_requests INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS over_limit_window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  ADD COLUMN IF NOT EXISTS last_limit INTEGER;

-- Default per-IP limit is now 8 rps. Keep custom limits below 6 and above 6
-- untouched; only the old default (6) and NULL move to the new default.
UPDATE user_api_keys
SET rate_limit = 8
WHERE rate_limit IS NULL OR rate_limit = 6;

ALTER TABLE user_api_keys
  ALTER COLUMN rate_limit SET DEFAULT 8;
