-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_countries_array
  ON items_minimal USING GIN ((string_to_array(replace(countries_ru, ', ', ','), ',')))
  WHERE tmdb_status='done' AND countries_ru IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_best_rating_done
  ON items_minimal (
    GREATEST(COALESCE(rating_kp,0),COALESCE(rating_imdb,0),COALESCE(rating_tmdb,0)),
    popularity DESC NULLS LAST,id
  ) WHERE tmdb_status='done';
