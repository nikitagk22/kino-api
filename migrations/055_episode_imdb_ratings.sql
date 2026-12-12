-- Per-episode IMDb ratings sourced from OMDb's season endpoint.
--
-- OMDb returns a whole season in one request, so the queue is season-based.
-- The columns are additive and nullable: existing episode ratings are never
-- cleared, and seasons without a successful OMDb response are retried.
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS rating_imdb REAL;
ALTER TABLE seasons ADD COLUMN IF NOT EXISTS imdb_rating_checked_at TIMESTAMPTZ;

COMMENT ON COLUMN episodes.rating_imdb IS
  'IMDb episode rating from OMDb; NULL means not fetched yet.';
COMMENT ON COLUMN seasons.imdb_rating_checked_at IS
  'Last successful OMDb season-rating refresh; NULL means never checked.';

CREATE INDEX IF NOT EXISTS idx_seasons_imdb_rating_queue
  ON seasons (imdb_rating_checked_at ASC NULLS FIRST, tmdb_id, season_number)
  WHERE season_number > 0;
