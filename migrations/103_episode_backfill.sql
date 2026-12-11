-- Track when a season was checked for missing episodes. A season with a
-- positive episode_count and no rows can be retried later without hammering
-- TMDB on every run.
ALTER TABLE seasons ADD COLUMN IF NOT EXISTS episodes_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_seasons_episode_gap
  ON seasons (episodes_checked_at NULLS FIRST)
  WHERE COALESCE(episode_count, 0) > 0;
