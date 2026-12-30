-- Short-lived state and PKCE verifier for Telegram OpenID Connect login.
-- Only the SHA-256 hash of the state is stored; rows are single-use.
CREATE TABLE IF NOT EXISTS telegram_oidc_states (
  id BIGSERIAL PRIMARY KEY,
  state_hash TEXT NOT NULL UNIQUE,
  code_verifier TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  used_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telegram_oidc_states_expires_at
  ON telegram_oidc_states (expires_at);
