-- no-transaction
-- Rotation marker for the scheduled Alloha TMDB-id backfill.  Without it the
-- worker would select the same popular rows every day and never reach the long
-- tail of titles that Alloha does not know.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS alloha_tmdb_checked_at timestamptz,
  ADD COLUMN IF NOT EXISTS alloha_tmdb_status varchar(20);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_alloha_tmdb_queue
  ON items_minimal (alloha_tmdb_checked_at, popularity DESC NULLS LAST)
  WHERE kp_id IS NULL;

COMMENT ON COLUMN items_minimal.alloha_tmdb_checked_at IS
  'Last Alloha TMDB-id lookup attempt for a row without a Kinopoisk id.';
COMMENT ON COLUMN items_minimal.alloha_tmdb_status IS
  'filled, not_found, skipped or error for the last Alloha TMDB-id lookup.';
