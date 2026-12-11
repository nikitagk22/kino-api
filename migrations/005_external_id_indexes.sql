-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_shikimori_id ON items_minimal (shikimori_id) WHERE shikimori_id IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_myanimelist_id ON items_minimal (myanimelist_id) WHERE myanimelist_id IS NOT NULL;
