-- Track Kinopoisk description backfill so rows without a Russian description
-- are not requested forever.  The column is additive and nullable.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS kp_description_checked_at TIMESTAMPTZ;

COMMENT ON COLUMN items_minimal.kp_description_checked_at IS
  'Last Kinopoisk description backfill attempt; NULL means still queued.';

CREATE INDEX IF NOT EXISTS idx_items_kp_description_queue
  ON items_minimal (kp_description_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE kp_id IS NOT NULL AND kp_description_checked_at IS NULL;
