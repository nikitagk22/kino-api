-- Queue marker for searching missing IMDb ids by title/year.  Popular cards
-- are processed first; checked rows are not retried until the marker ages out.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS imdb_search_checked_at TIMESTAMPTZ;

COMMENT ON COLUMN items_minimal.imdb_search_checked_at IS
  'Last title/year IMDb search attempt; NULL means still queued.';

CREATE INDEX IF NOT EXISTS idx_items_imdb_search_queue
  ON items_minimal (imdb_search_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE imdb_id IS NULL OR imdb_id = '';
