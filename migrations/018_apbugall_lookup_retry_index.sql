-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_apbugall_lookup_due
  ON items_minimal (apbugall_lookup_next_at)
  WHERE apbugall_catalog_seen_at IS NOT NULL
    AND apbugall_lookup_started_at IS NOT NULL
    AND apbugall_lookup_next_at IS NOT NULL;
