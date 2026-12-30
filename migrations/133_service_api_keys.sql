-- Local service account for API keys created by the CLI without a Telegram
-- account. Such a user cannot log in via Telegram (telegram_id stays NULL) and
-- only owns rows in user_api_keys. The partial unique index keeps a single
-- reusable local service account per installation.
ALTER TABLE users
  ADD COLUMN IF NOT EXISTS is_service BOOLEAN NOT NULL DEFAULT FALSE;

CREATE UNIQUE INDEX IF NOT EXISTS users_service_unique
  ON users (is_service) WHERE is_service;
