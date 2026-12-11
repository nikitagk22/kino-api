-- Track the last Shikimori/MAL id audit for anime rows.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS anime_id_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_items_minimal_anime_id_checked_at
  ON items_minimal (anime_id_checked_at)
  WHERE shikimori_id IS NOT NULL OR myanimelist_id IS NOT NULL;
