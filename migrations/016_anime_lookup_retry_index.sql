-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_anime_lookup_due
  ON items_minimal (anime_lookup_next_at)
  WHERE anime_lookup_started_at IS NOT NULL
    AND anime_lookup_next_at IS NOT NULL;
