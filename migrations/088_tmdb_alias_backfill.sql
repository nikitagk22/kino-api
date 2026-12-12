-- Rotate the TMDB alternative-title backfill so search aliases are eventually
-- populated for the whole catalog, not only for freshly updated titles.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS tmdb_alias_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_items_tmdb_alias_queue
  ON items_minimal (tmdb_alias_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE tmdb_status = 'done' AND id > 0;

COMMENT ON COLUMN items_minimal.tmdb_alias_checked_at IS
  'When TMDB alternative titles were last checked for this title.';
