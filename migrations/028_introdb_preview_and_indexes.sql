-- 028_introdb_preview_and_indexes.sql
-- Add preview segment columns to skip_timestamps (matching TheIntroDB OpenAPI v3.0.0 specification)
ALTER TABLE skip_timestamps ADD COLUMN IF NOT EXISTS preview_start REAL;
ALTER TABLE skip_timestamps ADD COLUMN IF NOT EXISTS preview_end REAL;

-- Reset any stale rows left in 'processing' state back to 'pending'
UPDATE items_minimal SET introdb_status = 'pending' WHERE introdb_status = 'processing';
UPDATE episodes SET introdb_status = 'pending' WHERE introdb_status = 'processing';

-- High-performance partial indexes for sorting by rating descending
CREATE INDEX IF NOT EXISTS idx_items_movie_intro_rating
  ON items_minimal (GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) DESC, popularity DESC NULLS LAST, id)
  WHERE media_type = 'movie' AND introdb_status = 'pending';

CREATE INDEX IF NOT EXISTS idx_items_tv_intro_rating
  ON items_minimal (GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) DESC, popularity DESC NULLS LAST, id)
  WHERE media_type = 'tv' AND introdb_status = 'pending';
