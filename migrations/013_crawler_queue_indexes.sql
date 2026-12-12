-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_shikimori_pending
  ON items_minimal (id, media_type)
  WHERE shikimori_status='pending';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_myanimelist_pending
  ON items_minimal (id, media_type)
  WHERE myanimelist_status='pending' AND myanimelist_id IS NOT NULL;
