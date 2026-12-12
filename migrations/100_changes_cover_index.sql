-- no-transaction
-- /changes is the highest-volume endpoint. The existing cursor index reads
-- the heap for kp_id, so include it to serve the page index-only.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_changes_cursor_cover
  ON items_minimal (updated_at, id, media_type) INCLUDE (kp_id)
  WHERE tmdb_status IN ('done', 'ignored');

ANALYZE items_minimal;
