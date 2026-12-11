-- Supporting columns and indexes for external person resolvers and the
-- recommendation/schedule endpoints. All indexes are partial where possible
-- to keep write amplification low on the crawler tables.
ALTER TABLE cast_crew
  ADD COLUMN IF NOT EXISTS kinopoisk_id BIGINT,
  ADD COLUMN IF NOT EXISTS imdb_id TEXT,
  ADD COLUMN IF NOT EXISTS shikimori_id BIGINT,
  ADD COLUMN IF NOT EXISTS myanimelist_id BIGINT;

CREATE INDEX IF NOT EXISTS idx_cast_crew_kinopoisk_id
  ON cast_crew (kinopoisk_id) WHERE kinopoisk_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cast_crew_imdb_id
  ON cast_crew (imdb_id) WHERE imdb_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cast_crew_shikimori_id
  ON cast_crew (shikimori_id) WHERE shikimori_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cast_crew_myanimelist_id
  ON cast_crew (myanimelist_id) WHERE myanimelist_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_episodes_schedule
  ON episodes (air_date, season_id, episode_number)
  WHERE air_date IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_items_recommendation_rating
  ON items_minimal (
    GREATEST(COALESCE(rating_kp,0), COALESCE(rating_imdb,0), COALESCE(rating_tmdb,0)),
    popularity DESC NULLS LAST,
    id
  ) WHERE tmdb_status='done';
