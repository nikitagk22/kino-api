-- Store every provider cut independently instead of overwriting one row per
-- provider/episode. A cut is one provider answer for one duration (or one
-- durationless default), including all raw variants and no_* flags.

CREATE TABLE IF NOT EXISTS skip_timestamp_cuts (
  id BIGSERIAL PRIMARY KEY,
  tmdb_id INTEGER NOT NULL,
  media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
  season_number INTEGER,
  episode_number INTEGER,
  provider VARCHAR(32) NOT NULL,
  duration_ms INTEGER,
  intro_start REAL,
  intro_end REAL,
  recap_start REAL,
  recap_end REAL,
  credits_start REAL,
  credits_end REAL,
  preview_start REAL,
  preview_end REAL,
  variants JSONB NOT NULL DEFAULT '[]'::jsonb,
  no_intro BOOLEAN NOT NULL DEFAULT FALSE,
  no_recap BOOLEAN NOT NULL DEFAULT FALSE,
  no_credits BOOLEAN NOT NULL DEFAULT FALSE,
  no_preview BOOLEAN NOT NULL DEFAULT FALSE,
  confidence REAL,
  source_updated_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  FOREIGN KEY (tmdb_id, media_type) REFERENCES items_minimal(id, media_type) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_skip_timestamp_cuts_identity
  ON skip_timestamp_cuts
  (tmdb_id, media_type, season_number, episode_number, provider, duration_ms)
  NULLS NOT DISTINCT;

CREATE INDEX IF NOT EXISTS idx_skip_timestamp_cuts_episode
  ON skip_timestamp_cuts (tmdb_id, media_type, season_number, episode_number);

CREATE INDEX IF NOT EXISTS idx_skip_timestamp_cuts_refresh
  ON skip_timestamp_cuts (updated_at);

-- Seed cuts from the existing per-provider cache.
INSERT INTO skip_timestamp_cuts (
  tmdb_id, media_type, season_number, episode_number, provider, duration_ms,
  intro_start, intro_end, recap_start, recap_end, credits_start, credits_end,
  preview_start, preview_end, variants, no_intro, no_recap, no_credits, no_preview,
  updated_at
)
SELECT
  tmdb_id, media_type, season_number, episode_number, provider, duration_ms,
  intro_start, intro_end, recap_start, recap_end, credits_start, credits_end,
  preview_start, preview_end, variants, no_intro, no_recap, no_credits, no_preview,
  updated_at
FROM skip_timestamp_providers
ON CONFLICT (tmdb_id, media_type, season_number, episode_number, provider, duration_ms)
DO NOTHING;

-- Seed cuts from canonical single-provider rows so existing data is available
-- even when the provider table has no row for that episode.
INSERT INTO skip_timestamp_cuts (
  tmdb_id, media_type, season_number, episode_number, provider, duration_ms,
  intro_start, intro_end, recap_start, recap_end, credits_start, credits_end,
  preview_start, preview_end, variants, no_intro, no_recap, no_credits, no_preview,
  updated_at
)
SELECT
  st.tmdb_id, st.media_type, st.season_number, st.episode_number, st.source, st.duration_ms,
  st.intro_start, st.intro_end, st.recap_start, st.recap_end, st.credits_start, st.credits_end,
  st.preview_start, st.preview_end, st.variants, st.no_intro, st.no_recap, st.no_credits, st.no_preview,
  st.updated_at
FROM skip_timestamps st
WHERE st.source IN ('theintrodb', 'introdb_app', 'aniskip')
ON CONFLICT (tmdb_id, media_type, season_number, episode_number, provider, duration_ms)
DO NOTHING;
