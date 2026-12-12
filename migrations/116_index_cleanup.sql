-- no-transaction
-- Redundant/legacy indexes on the hot items_minimal table. Each replacement
-- was verified against pg_stat_user_indexes over the 82-day statistics window.
DROP INDEX CONCURRENTLY IF EXISTS idx_items_changes_cursor_visible;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_imdb_id;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_kp_id;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_recommendation_rating;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_title_ru_search;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_title_en_search;
DROP INDEX CONCURRENTLY IF EXISTS idx_items_original_title_search;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_user_api_keys_hash
  ON public.user_api_keys (key_hash)
  WHERE revoked_at IS NULL;
