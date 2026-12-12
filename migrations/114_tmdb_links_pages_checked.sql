-- no-transaction
ALTER TABLE title_tmdb_links
  ADD COLUMN IF NOT EXISTS pages_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_title_tmdb_links_pages_checked_at
  ON title_tmdb_links (pages_checked_at);
