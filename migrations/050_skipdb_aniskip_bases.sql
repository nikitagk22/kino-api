-- P1: local SkipDB / AniSkip bases, sync queue and on-demand IMDb resolution.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS imdb_status VARCHAR(20),
  ADD COLUMN IF NOT EXISTS imdb_checked_at TIMESTAMPTZ;

UPDATE items_minimal
SET imdb_status = 'done',
    imdb_checked_at = COALESCE(imdb_checked_at, NOW())
WHERE imdb_id IS NOT NULL AND imdb_id <> '' AND imdb_status IS NULL;

ALTER TABLE provider_usage
  ADD COLUMN IF NOT EXISTS exact_hits INTEGER NOT NULL DEFAULT 0;

ALTER TABLE skip_timestamp_providers
  ADD COLUMN IF NOT EXISTS exact BOOLEAN;

ALTER TABLE skip_timestamp_cuts
  ADD COLUMN IF NOT EXISTS exact BOOLEAN;

-- Full approved SkipDB dump is imported once; API responses are upserted into
-- the same table with source='api'. duration_ms=0 in the source means "unknown"
-- and is stored as NULL.
CREATE TABLE IF NOT EXISTS skipdb_segments (
  id BIGSERIAL PRIMARY KEY,
  source_id TEXT,
  source TEXT NOT NULL CHECK (source IN ('dump', 'api')),
  imdb_id TEXT NOT NULL,
  media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'series')),
  season_number INTEGER,
  episode_number INTEGER,
  segment_type TEXT NOT NULL CHECK (segment_type IN ('intro', 'recap', 'outro', 'preview')),
  duration_ms INTEGER,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER,
  match TEXT,
  offset_ms INTEGER,
  confidence REAL,
  votes_up INTEGER NOT NULL DEFAULT 0,
  votes_down INTEGER NOT NULL DEFAULT 0,
  score INTEGER NOT NULL DEFAULT 0,
  source_updated_at TIMESTAMPTZ,
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  dump_date DATE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_skipdb_segments_dump_id
  ON skipdb_segments (source_id)
  WHERE source = 'dump' AND source_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_skipdb_segments_lookup
  ON skipdb_segments (imdb_id, media_type, season_number, episode_number, segment_type, duration_ms);

CREATE INDEX IF NOT EXISTS idx_skipdb_segments_fetched
  ON skipdb_segments (source, fetched_at);

-- One row per episode/duration the background sync has asked (or should ask).
CREATE TABLE IF NOT EXISTS skipdb_sync_state (
  id BIGSERIAL PRIMARY KEY,
  imdb_id TEXT NOT NULL,
  media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'series')),
  season_number INTEGER NOT NULL DEFAULT 0,
  episode_number INTEGER NOT NULL DEFAULT 0,
  duration_ms INTEGER,
  status TEXT NOT NULL DEFAULT 'pending',
  flags JSONB NOT NULL DEFAULT '{}'::jsonb,
  priority INTEGER NOT NULL DEFAULT 0,
  demand_count INTEGER NOT NULL DEFAULT 0,
  last_requested_at TIMESTAMPTZ,
  next_refresh_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  fetched_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT skipdb_sync_state_identity
    UNIQUE NULLS NOT DISTINCT (imdb_id, media_type, season_number, episode_number, duration_ms)
);

CREATE INDEX IF NOT EXISTS idx_skipdb_sync_due
  ON skipdb_sync_state (next_refresh_at, priority DESC, demand_count DESC);

CREATE INDEX IF NOT EXISTS idx_skipdb_sync_demand
  ON skipdb_sync_state (priority DESC, demand_count DESC, last_requested_at DESC);

-- The AniSkip public dump is a full snapshot. Every row is kept; selection
-- (votes > -2, votes DESC, LIMIT 10, episode_length ±20 s) happens at read time.
CREATE TABLE IF NOT EXISTS aniskip_segments (
  id BIGSERIAL PRIMARY KEY,
  anime_id INTEGER NOT NULL,
  episode_number REAL NOT NULL,
  provider_name TEXT,
  skip_type TEXT NOT NULL,
  votes INTEGER NOT NULL DEFAULT 0,
  start_time REAL NOT NULL,
  end_time REAL,
  episode_length REAL,
  submit_date DATE,
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_aniskip_lookup
  ON aniskip_segments (anime_id, episode_number, skip_type, votes DESC);

CREATE INDEX IF NOT EXISTS idx_aniskip_length
  ON aniskip_segments (anime_id, episode_number, skip_type, episode_length);

CREATE TABLE IF NOT EXISTS external_dump_state (
  source TEXT PRIMARY KEY,
  etag TEXT,
  sha256 TEXT,
  dump_date DATE,
  rows INTEGER,
  fetched_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
