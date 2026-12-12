-- P0 skip-marker correctness: freshness, boundary flags, variants and source naming.
-- Existing rows are repaired conservatively: obvious sentinels are removed, but
-- we never invent a marker where the old data had no usable interval.

ALTER TABLE skip_timestamps
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS duration_ms INTEGER,
  ADD COLUMN IF NOT EXISTS variants JSONB NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS no_intro BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_recap BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_credits BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_preview BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS segment_sources JSONB;

-- Prefer the provider's own check time, then fall back to import time.
UPDATE skip_timestamps st
SET updated_at = COALESCE(
  (
    SELECT e.introdb_updated_at
    FROM seasons s
    JOIN episodes e ON e.season_id = s.id
    WHERE s.tmdb_id = st.tmdb_id
      AND s.media_type = 'tv'
      AND s.season_number = st.season_number
      AND e.episode_number = st.episode_number
  ),
  (
    SELECT i.introdb_updated_at
    FROM items_minimal i
    WHERE i.id = st.tmdb_id AND i.media_type = 'movie'
  ),
  NOW()
)
WHERE st.updated_at IS NULL;

ALTER TABLE skip_timestamps
  ALTER COLUMN updated_at SET DEFAULT NOW(),
  ALTER COLUMN updated_at SET NOT NULL;

CREATE INDEX IF NOT EXISTS idx_skip_timestamps_refresh
  ON skip_timestamps (updated_at);

-- A 0/0 interval is TheIntroDB's "there is no such segment" sentinel.
UPDATE skip_timestamps SET no_intro = TRUE
WHERE intro_start = 0 AND intro_end = 0;
UPDATE skip_timestamps SET no_recap = TRUE
WHERE recap_start = 0 AND recap_end = 0;
UPDATE skip_timestamps SET no_credits = TRUE
WHERE credits_start = 0 AND credits_end = 0;
UPDATE skip_timestamps SET no_preview = TRUE
WHERE preview_start = 0 AND preview_end = 0;

-- Explicit null start means "starts at the media boundary" for intro/recap.
UPDATE skip_timestamps SET intro_start = 0
WHERE intro_start IS NULL AND intro_end IS NOT NULL AND intro_end > 0;
UPDATE skip_timestamps SET recap_start = 0
WHERE recap_start IS NULL AND recap_end IS NOT NULL AND recap_end > 0;

-- Remove sentinel/inverted boundaries. credits_start = 0 with a positive end is
-- an upstream error (e.g. TheIntroDB "Method" S1E1); drop both boundaries rather
-- than returning a credits marker from the first second of the episode.
UPDATE skip_timestamps SET
  intro_start = CASE WHEN intro_end = 0 THEN NULL ELSE intro_start END,
  intro_end = CASE WHEN intro_end = 0 THEN NULL ELSE intro_end END,
  recap_start = CASE WHEN recap_end = 0 THEN NULL ELSE recap_start END,
  recap_end = CASE WHEN recap_end = 0 THEN NULL ELSE recap_end END,
  credits_start = CASE
    WHEN credits_start = 0 THEN NULL
    WHEN credits_end IS NOT NULL AND credits_end > 0 AND credits_end <= credits_start THEN NULL
    ELSE credits_start
  END,
  credits_end = CASE
    WHEN credits_end = 0 THEN NULL
    WHEN credits_start = 0 THEN NULL
    WHEN credits_start IS NOT NULL AND credits_end IS NOT NULL AND credits_end <= credits_start THEN NULL
    ELSE credits_end
  END,
  preview_start = CASE
    WHEN preview_start = 0 THEN NULL
    WHEN preview_end IS NOT NULL AND preview_end > 0 AND preview_end <= preview_start THEN NULL
    ELSE preview_start
  END,
  preview_end = CASE
    WHEN preview_end = 0 THEN NULL
    WHEN preview_start = 0 THEN NULL
    WHEN preview_start IS NOT NULL AND preview_end IS NOT NULL AND preview_end <= preview_start THEN NULL
    ELSE preview_end
  END;

ALTER TABLE skip_timestamp_providers
  ADD COLUMN IF NOT EXISTS duration_ms INTEGER,
  ADD COLUMN IF NOT EXISTS variants JSONB NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS no_intro BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_recap BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_credits BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS no_preview BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS segment_sources JSONB;

-- `introdb` used to mean TheIntroDB. Keep the old value readable as an alias in
-- code, but store the unambiguous canonical name from now on.
UPDATE skip_timestamps SET source = 'theintrodb' WHERE source = 'introdb';
ALTER TABLE skip_timestamps ALTER COLUMN source SET DEFAULT 'theintrodb';
UPDATE skip_timestamp_providers SET provider = 'theintrodb' WHERE provider = 'introdb';
