-- Add is_admin column to users table
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE;

-- Admin grants are environment-only: ADMIN_TELEGRAM_IDS/ADMIN_USERNAMES.
-- users.is_admin is legacy and is not consulted by the application.
-- No hardcoded owner bootstrap.

-- Add custom rate_limit (requests per second) to user_api_keys table
ALTER TABLE user_api_keys ADD COLUMN IF NOT EXISTS rate_limit INTEGER DEFAULT NULL;

-- Drop one active key per user restriction so admins can create additional custom keys
DROP INDEX IF EXISTS user_api_keys_one_active;

-- Index custom rate limits
CREATE INDEX IF NOT EXISTS idx_user_api_keys_rate_limit ON user_api_keys (rate_limit) WHERE rate_limit IS NOT NULL;
