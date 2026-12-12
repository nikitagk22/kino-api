-- Search normalizes ё -> е before a prefix LIKE.  The old btree indexes were
-- on lower(column), so PostgreSQL could not use them and scanned the whole
-- catalog (and the whole alias table) for every query.
--
-- Keep the expression identical to lib/title-search.ts.

CREATE INDEX IF NOT EXISTS idx_items_title_ru_yo_prefix
  ON items_minimal ((replace(lower(title_ru), 'ё', 'е')) text_pattern_ops);

CREATE INDEX IF NOT EXISTS idx_items_title_en_yo_prefix
  ON items_minimal ((replace(lower(title_en), 'ё', 'е')) text_pattern_ops);

CREATE INDEX IF NOT EXISTS idx_items_original_title_yo_prefix
  ON items_minimal ((replace(lower(original_title), 'ё', 'е')) text_pattern_ops);

CREATE INDEX IF NOT EXISTS idx_item_title_aliases_yo_prefix
  ON item_title_aliases (
    tmdb_id,
    media_type,
    (replace(lower(alias), 'ё', 'е')) text_pattern_ops
  );

ANALYZE items_minimal;
ANALYZE item_title_aliases;
