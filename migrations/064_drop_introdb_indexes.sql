-- IntroDB background worker and daily sync are intentionally disabled to keep
-- the limited IntroDB quota for on-demand Lazy Cache requests.  Their partial
-- indexes are unused while the feature is off.
--
-- Recreate these indexes if ENABLE_INTRODB_WORKER or ENABLE_INTRODB_SYNC is
-- turned back on:
--   CREATE INDEX idx_episodes_intro_status ON episodes (introdb_status)
--     WHERE introdb_status = 'pending';
--   CREATE INDEX idx_items_movie_intro_rating ON items_minimal
--     (GREATEST(COALESCE(rating_kp,0), COALESCE(rating_imdb,0), COALESCE(rating_tmdb,0)) DESC,
--      popularity DESC NULLS LAST, id)
--     WHERE media_type = 'movie' AND introdb_status = 'pending';
--   CREATE INDEX idx_items_tv_intro_rating ON items_minimal
--     (GREATEST(COALESCE(rating_kp,0), COALESCE(rating_imdb,0), COALESCE(rating_tmdb,0)) DESC,
--      popularity DESC NULLS LAST, id)
--     WHERE media_type = 'tv' AND introdb_status = 'pending';
DROP INDEX IF EXISTS idx_episodes_intro_status;
DROP INDEX IF EXISTS idx_items_movie_intro_rating;
DROP INDEX IF EXISTS idx_items_tv_intro_rating;
