-- Recommendation cache invalidation must depend only on fields that affect
-- scoring, not on every metadata update (poster, overview, title, etc.).
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS recommendation_updated_at TIMESTAMPTZ;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS recommendation_cache_valid BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE items_minimal i
SET recommendation_updated_at = i.updated_at,
    recommendation_cache_valid = EXISTS (
      SELECT 1
      FROM recommendation_cache c
      WHERE c.target_id = i.id
        AND c.target_media_type = i.media_type
        AND c.algorithm_version = 'ranking-v4'
        AND c.expires_at > NOW()
        AND abs(extract(epoch from (c.target_updated_at - i.updated_at))) < 2
    );

ALTER TABLE items_minimal ALTER COLUMN recommendation_updated_at SET DEFAULT NOW();
ALTER TABLE items_minimal ALTER COLUMN recommendation_updated_at SET NOT NULL;

CREATE OR REPLACE FUNCTION set_recommendation_updated_at()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.recommendation_updated_at = NOW();
  NEW.recommendation_cache_valid = FALSE;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_set_recommendation_updated_at ON items_minimal;
CREATE TRIGGER trg_set_recommendation_updated_at
BEFORE INSERT OR UPDATE OF
  tmdb_status, year, release_date,
  genres_ru, countries_ru,
  rating_kp, votes_kp,
  rating_imdb, votes_imdb,
  rating_tmdb, votes_tmdb,
  rating_critics, votes_critics,
  rating_shikimori, rating_mal,
  popularity
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION set_recommendation_updated_at();

-- The feature row only depends on the same scoring fields. Removing
-- updated_at avoids a feature upsert on every metadata refresh.
DROP TRIGGER IF EXISTS trg_refresh_recommendation_features ON items_minimal;
CREATE TRIGGER trg_refresh_recommendation_features
AFTER INSERT OR UPDATE OF
  genres_ru, countries_ru,
  rating_kp, votes_kp,
  rating_imdb, votes_imdb,
  rating_tmdb, votes_tmdb,
  rating_critics, votes_critics,
  rating_shikimori, rating_mal,
  popularity
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION refresh_recommendation_features();

CREATE INDEX IF NOT EXISTS idx_items_recommendation_cache_pending
  ON items_minimal (popularity DESC NULLS LAST, id)
  WHERE tmdb_status = 'done' AND NOT recommendation_cache_valid;
