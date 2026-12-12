-- External-ID mapping integrity.
--
-- kp_id is not an independent key: it must belong to the same title as the
-- (tmdb id, media_type) row.  A secondary provider can return a KP id for
-- the wrong namespace or for another edition, so every new mapping goes
-- through mapping_validation.py before it is exposed by the API.

ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS mapping_status TEXT;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS mapping_conflict TEXT;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS mapping_checked_at TIMESTAMPTZ;

-- Small partial index: only rejected mappings are indexed.
CREATE INDEX IF NOT EXISTS idx_items_mapping_conflict
  ON items_minimal (id, media_type)
  WHERE mapping_status = 'conflict';

CREATE OR REPLACE VIEW mapping_conflicts AS
SELECT
  id,
  media_type,
  title_ru,
  original_title,
  year,
  kp_id,
  imdb_id,
  mapping_conflict,
  mapping_checked_at
FROM items_minimal
WHERE mapping_status = 'conflict';
