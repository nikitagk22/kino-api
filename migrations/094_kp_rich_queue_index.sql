-- no-transaction
-- Speed up the rich-metadata queue. The worker orders Kinopoisk-linked rows by
-- popularity and stops after a batch. Without this index PostgreSQL reads all
-- ~80k KP rows and sorts them on every run.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_kp_rich_queue
  ON items_minimal (popularity DESC NULLS LAST, id)
  WHERE kp_id IS NOT NULL
    AND kp_id > 0
    AND kp_id < 15000000
    AND tmdb_status IN ('done', 'ignored');
