-- no-transaction
-- Alias-only search currently scans the whole index because the existing
-- expression index starts with (tmdb_id, media_type). A standalone expression
-- index turns alias-prefix lookups into a small range scan.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_item_title_aliases_alias_yo_prefix
  ON item_title_aliases (replace(lower(alias), 'ё', 'е') text_pattern_ops);

ANALYZE item_title_aliases;
