-- Season-level coverage decided by the IMDb dataset worker.
--
-- The worker compares the episode numbers of every eligible TMDB season with
-- the matching IMDb season.  A season is inserted here only when every TMDB
-- episode number has an IMDb counterpart, so the live mapping statement can
-- use a simple join instead of an expensive anti-join over all episodes.
CREATE UNLOGGED TABLE IF NOT EXISTS stg_imdb_covered_seasons (
  season_id INTEGER PRIMARY KEY
);

COMMENT ON TABLE stg_imdb_covered_seasons IS
  'Seasons where every TMDB episode number exists in the matching IMDb season; rebuilt on each sync.';
