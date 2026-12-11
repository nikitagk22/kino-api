-- 035_skip_timestamp_providers.sql
-- Per-provider cache for skip markers (IntroDB and AniSkip).
-- This table is a derived cache: skip_timestamps remains the canonical merged
-- result used by clients. Keeping provider results separately lets skip-markers
-- answer providers=introdb,aniskip without losing either source and without
-- hitting an upstream provider again after a negative response.
CREATE TABLE IF NOT EXISTS skip_timestamp_providers (
  id SERIAL PRIMARY KEY,
  tmdb_id INTEGER NOT NULL,
  media_type TEXT CHECK (media_type IN ('movie', 'tv')),
  season_number INTEGER,
  episode_number INTEGER,
  provider VARCHAR(32) NOT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'done',
  intro_start REAL,
  intro_end REAL,
  recap_start REAL,
  recap_end REAL,
  credits_start REAL,
  credits_end REAL,
  preview_start REAL,
  preview_end REAL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  FOREIGN KEY (tmdb_id, media_type) REFERENCES items_minimal(id, media_type) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_skip_timestamp_providers_identity
  ON skip_timestamp_providers (tmdb_id, media_type, season_number, episode_number, provider) NULLS NOT DISTINCT;

CREATE INDEX IF NOT EXISTS idx_skip_timestamp_providers_retry
  ON skip_timestamp_providers (updated_at)
  WHERE status IN ('not_found', 'rate_limited', 'error');
