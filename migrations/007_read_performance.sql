-- no-transaction
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_changes_cursor ON items_minimal (updated_at, id, media_type) WHERE tmdb_status='done';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_release_calendar ON items_minimal (release_date, media_type, popularity DESC NULLS LAST, id) WHERE tmdb_status='done' AND release_date IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_items_genres_array ON items_minimal USING GIN ((string_to_array(replace(genres_ru, ', ', ','), ','))) WHERE tmdb_status='done' AND genres_ru IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_seasons_tmdb_number ON seasons (tmdb_id, media_type, season_number);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_episodes_season_air ON episodes (season_id, air_date, episode_number);
