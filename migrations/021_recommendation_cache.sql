-- Shared recommendation result cache. It is intentionally stored in
-- PostgreSQL so all API replicas reuse the same expensive ranking result.
CREATE TABLE IF NOT EXISTS recommendation_cache (
  target_id INTEGER NOT NULL,
  target_media_type TEXT NOT NULL CHECK (target_media_type IN ('movie', 'tv')),
  algorithm_version TEXT NOT NULL,
  target_updated_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  payload JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (target_id, target_media_type, algorithm_version)
);

CREATE INDEX IF NOT EXISTS idx_recommendation_cache_expires
  ON recommendation_cache (expires_at);
