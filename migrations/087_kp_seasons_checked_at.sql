-- Rotate the Kinopoisk seasons backfill so a scheduled daily/weekly run does
-- not keep re-fetching the same most-popular 500 shows.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS kp_seasons_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_items_kp_seasons_queue
  ON items_minimal (kp_seasons_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE media_type = 'tv' AND kp_id IS NOT NULL;

COMMENT ON COLUMN items_minimal.kp_seasons_checked_at IS
  'When Kinopoisk seasons/episodes were last checked for this TV title.';
