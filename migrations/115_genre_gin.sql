-- no-transaction
-- Rare genres were scanning the whole popularity index because the query
-- expression did not match the old GIN expression. Both sides now use the
-- same lowercased, comma-normalized array.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_genres_lc_gin
  ON public.items_minimal
  USING gin (string_to_array(lower(replace(genres_ru, ', ', ',')), ','))
  WHERE tmdb_status IN ('done', 'ignored') AND genres_ru IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS idx_items_genres_array_visible;
