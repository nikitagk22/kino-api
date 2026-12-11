-- TMDB release dates that were already present in every movie details
-- response but were discarded.  The kp_ columns stay Kinopoisk-only so a TMDB
-- date can never be mistaken for a Kinopoisk premiere.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS tmdb_release_dates jsonb,
  ADD COLUMN IF NOT EXISTS tmdb_release_dates_at timestamptz;

COMMENT ON COLUMN items_minimal.tmdb_release_dates IS
  'Compact TMDB release summary: world, theatrical, russia, digital, physical, tv and RU variants.';
COMMENT ON COLUMN items_minimal.tmdb_release_dates_at IS
  'When the compact TMDB release summary was last refreshed.';
