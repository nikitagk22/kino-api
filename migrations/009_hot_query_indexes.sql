-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_popularity_done
  ON items_minimal (popularity DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_type_popularity_done
  ON items_minimal (media_type, popularity DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_year_sort_done
  ON items_minimal (year DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_updated_sort_done
  ON items_minimal (updated_at DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_rating_tmdb_sort_done
  ON items_minimal (rating_tmdb DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_rating_kp_sort_done
  ON items_minimal (rating_kp DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_rating_imdb_sort_done
  ON items_minimal (rating_imdb DESC NULLS LAST, id) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_name_ru_prefix
  ON cast_crew (lower(name_ru) text_pattern_ops) WHERE name_ru IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_name_en_prefix
  ON cast_crew (lower(name_en) text_pattern_ops) WHERE name_en IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_browse
  ON cast_crew (name_ru NULLS LAST, name_en NULLS LAST, id);
