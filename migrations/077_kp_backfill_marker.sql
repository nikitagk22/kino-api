-- The ignored backfill needs its own cursor: without it, rows with no KP
-- candidate stay at the top of the popularity queue and every 400-row batch
-- re-searches the same titles instead of moving through the catalog.
ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS kp_backfill_checked_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_items_kp_backfill_queue
  ON items_minimal (kp_backfill_checked_at NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE kp_id IS NULL
    AND kp_status IN ('ignored', 'not_found');
