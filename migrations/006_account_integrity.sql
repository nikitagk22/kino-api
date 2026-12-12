WITH ranked_keys AS (
  SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY created_at DESC, id DESC) AS position
  FROM user_api_keys WHERE revoked_at IS NULL
)
UPDATE user_api_keys k SET revoked_at=NOW()
FROM ranked_keys r WHERE k.id=r.id AND r.position > 1;

CREATE UNIQUE INDEX IF NOT EXISTS user_api_keys_one_active
  ON user_api_keys (user_id) WHERE revoked_at IS NULL;

CREATE INDEX IF NOT EXISTS email_action_tokens_expires_at
  ON email_action_tokens (expires_at);

CREATE INDEX IF NOT EXISTS auth_rate_limits_window
  ON auth_rate_limits (window_started_at);

CREATE INDEX IF NOT EXISTS api_key_rate_limits_updated
  ON api_key_rate_limits (updated_at);
