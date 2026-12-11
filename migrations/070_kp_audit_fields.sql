-- Kinopoisk audit/refresh state.  These fields are filled by the dedicated
-- KP audit worker and let the API expose Kinopoisk's year/date separately
-- from TMDB without changing the existing release contract.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS kp_rating_checked_at TIMESTAMPTZ;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS kp_year SMALLINT;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS kp_release_date DATE;

COMMENT ON COLUMN items_minimal.kp_rating_checked_at IS
  'Last successful Kinopoisk audit/refresh attempt.';
COMMENT ON COLUMN items_minimal.kp_year IS
  'Kinopoisk premiere year, kept separately from TMDB year.';
COMMENT ON COLUMN items_minimal.kp_release_date IS
  'Kinopoisk premiere date when the provider returns one.';

CREATE INDEX IF NOT EXISTS idx_items_kp_rating_queue
  ON items_minimal (kp_rating_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE kp_id IS NOT NULL AND kp_status = 'done';
