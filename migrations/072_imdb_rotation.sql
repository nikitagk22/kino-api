-- Rotation marker for the IMDb canonical-id audit.  Russian 2000+ cards are
-- checked weekly; all other cards rotate in small batches so old IMDb ids are
-- also found outside the Russian catalog without auditing the whole table.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS imdb_checked_at TIMESTAMPTZ;

COMMENT ON COLUMN items_minimal.imdb_checked_at IS
  'Last canonical IMDb id audit attempt; NULL means due in the rotation.';

CREATE INDEX IF NOT EXISTS idx_items_imdb_rotation
  ON items_minimal (imdb_checked_at ASC NULLS FIRST, id)
  WHERE imdb_id ~ '^tt[0-9]{5,12}$';
