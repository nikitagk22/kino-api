-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_browse ON items_minimal (media_type, year DESC, popularity DESC NULLS LAST) WHERE tmdb_status = 'done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_title_ru_search ON items_minimal (lower(title_ru) text_pattern_ops) WHERE title_ru IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_title_en_search ON items_minimal (lower(title_en) text_pattern_ops) WHERE title_en IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_original_title_search ON items_minimal (lower(original_title) text_pattern_ops) WHERE original_title IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_movie_cast_person ON movie_cast (person_id, movie_id, media_type);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_skip_timestamps_identity_nullsafe ON skip_timestamps (tmdb_id, media_type, season_number, episode_number) NULLS NOT DISTINCT;
