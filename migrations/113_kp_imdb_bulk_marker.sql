-- Track the exact-IMDb KP lookup queue so not_found rows do not block it.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS kp_imdb_bulk_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_items_minimal_kp_imdb_bulk_checked_at
  ON items_minimal (kp_imdb_bulk_checked_at NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE kp_id IS NULL AND imdb_id IS NOT NULL;
