-- Materialized, read-optimized features used by recommendation ranking.
CREATE TABLE IF NOT EXISTS recommendation_features (
  title_id INTEGER NOT NULL,
  media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
  genres TEXT[] NOT NULL DEFAULT '{}',
  countries TEXT[] NOT NULL DEFAULT '{}',
  quality_score REAL NOT NULL DEFAULT 0,
  popularity_score REAL NOT NULL DEFAULT 0,
  source_updated_at TIMESTAMPTZ NOT NULL,
  refreshed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (title_id, media_type)
);

CREATE INDEX IF NOT EXISTS idx_recommendation_features_genres
  ON recommendation_features USING GIN (genres);
CREATE INDEX IF NOT EXISTS idx_recommendation_features_countries
  ON recommendation_features USING GIN (countries);
CREATE INDEX IF NOT EXISTS idx_recommendation_features_quality
  ON recommendation_features (media_type, quality_score DESC, title_id);

-- Fill existing catalogue rows once. The trigger below keeps future writes in sync.
INSERT INTO recommendation_features
  (title_id,media_type,genres,countries,quality_score,popularity_score,source_updated_at)
SELECT i.id, i.media_type,
  COALESCE(NULLIF(string_to_array(replace(COALESCE(i.genres_ru,''), ', ', ','), ','), ARRAY['']::text[]), ARRAY[]::text[]),
  COALESCE(NULLIF(string_to_array(replace(COALESCE(i.countries_ru,''), ', ', ','), ','), ARRAY['']::text[]), ARRAY[]::text[]),
  (
    CASE WHEN i.rating_kp BETWEEN 0.1 AND 10 THEN i.rating_kp * GREATEST(SQRT(COALESCE(i.votes_kp,0)),1) ELSE 0 END
    + CASE WHEN i.rating_imdb BETWEEN 0.1 AND 10 THEN i.rating_imdb * GREATEST(SQRT(COALESCE(i.votes_imdb,0)),1) ELSE 0 END
    + CASE WHEN i.rating_tmdb BETWEEN 0.1 AND 10 THEN i.rating_tmdb * GREATEST(SQRT(COALESCE(i.votes_tmdb,0)),1) ELSE 0 END
    + CASE WHEN i.rating_critics BETWEEN 0.1 AND 10 THEN i.rating_critics * GREATEST(SQRT(COALESCE(i.votes_critics,0)),1) ELSE 0 END
    + CASE WHEN i.rating_shikimori BETWEEN 0.1 AND 10 THEN i.rating_shikimori * 25 ELSE 0 END
    + CASE WHEN i.rating_mal BETWEEN 0.1 AND 10 THEN i.rating_mal * 25 ELSE 0 END
    + 6.5 * 25
  ) / NULLIF(
    CASE WHEN i.rating_kp BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(i.votes_kp,0)),1) ELSE 0 END
    + CASE WHEN i.rating_imdb BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(i.votes_imdb,0)),1) ELSE 0 END
    + CASE WHEN i.rating_tmdb BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(i.votes_tmdb,0)),1) ELSE 0 END
    + CASE WHEN i.rating_critics BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(i.votes_critics,0)),1) ELSE 0 END
    + CASE WHEN i.rating_shikimori BETWEEN 0.1 AND 10 THEN 25 ELSE 0 END
    + CASE WHEN i.rating_mal BETWEEN 0.1 AND 10 THEN 25 ELSE 0 END
    + 25, 0) / 10.0,
  LEAST(1.0, LN(1 + GREATEST(COALESCE(i.popularity,0),0)) / LN(1001)),
  i.updated_at
FROM items_minimal i
ON CONFLICT (title_id,media_type) DO UPDATE SET
  genres=EXCLUDED.genres, countries=EXCLUDED.countries,
  quality_score=EXCLUDED.quality_score, popularity_score=EXCLUDED.popularity_score,
  source_updated_at=EXCLUDED.source_updated_at, refreshed_at=NOW();

CREATE OR REPLACE FUNCTION refresh_recommendation_features()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO recommendation_features
    (title_id,media_type,genres,countries,quality_score,popularity_score,source_updated_at)
  SELECT NEW.id, NEW.media_type,
    COALESCE(NULLIF(string_to_array(replace(COALESCE(NEW.genres_ru,''), ', ', ','), ','), ARRAY['']::text[]), ARRAY[]::text[]),
    COALESCE(NULLIF(string_to_array(replace(COALESCE(NEW.countries_ru,''), ', ', ','), ','), ARRAY['']::text[]), ARRAY[]::text[]),
    (
      CASE WHEN NEW.rating_kp BETWEEN 0.1 AND 10 THEN NEW.rating_kp * GREATEST(SQRT(COALESCE(NEW.votes_kp,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_imdb BETWEEN 0.1 AND 10 THEN NEW.rating_imdb * GREATEST(SQRT(COALESCE(NEW.votes_imdb,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_tmdb BETWEEN 0.1 AND 10 THEN NEW.rating_tmdb * GREATEST(SQRT(COALESCE(NEW.votes_tmdb,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_critics BETWEEN 0.1 AND 10 THEN NEW.rating_critics * GREATEST(SQRT(COALESCE(NEW.votes_critics,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_shikimori BETWEEN 0.1 AND 10 THEN NEW.rating_shikimori * 25 ELSE 0 END
      + CASE WHEN NEW.rating_mal BETWEEN 0.1 AND 10 THEN NEW.rating_mal * 25 ELSE 0 END
      + 6.5 * 25
    ) / NULLIF(
      CASE WHEN NEW.rating_kp BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(NEW.votes_kp,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_imdb BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(NEW.votes_imdb,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_tmdb BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(NEW.votes_tmdb,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_critics BETWEEN 0.1 AND 10 THEN GREATEST(SQRT(COALESCE(NEW.votes_critics,0)),1) ELSE 0 END
      + CASE WHEN NEW.rating_shikimori BETWEEN 0.1 AND 10 THEN 25 ELSE 0 END
      + CASE WHEN NEW.rating_mal BETWEEN 0.1 AND 10 THEN 25 ELSE 0 END
      + 25, 0) / 10.0,
    LEAST(1.0, LN(1 + GREATEST(COALESCE(NEW.popularity,0),0)) / LN(1001)), NEW.updated_at
  ON CONFLICT (title_id, media_type) DO UPDATE SET
    genres = EXCLUDED.genres,
    countries = EXCLUDED.countries,
    quality_score = EXCLUDED.quality_score,
    popularity_score = EXCLUDED.popularity_score,
    source_updated_at = EXCLUDED.source_updated_at;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_refresh_recommendation_features ON items_minimal;
CREATE TRIGGER trg_refresh_recommendation_features
AFTER INSERT OR UPDATE OF genres_ru,countries_ru,rating_kp,votes_kp,rating_imdb,votes_imdb,
  rating_tmdb,votes_tmdb,rating_critics,votes_critics,rating_shikimori,rating_mal,popularity,updated_at
ON items_minimal FOR EACH ROW EXECUTE FUNCTION refresh_recommendation_features();

-- Shared API response cache for catalog and title-card payloads.
CREATE TABLE IF NOT EXISTS api_response_cache (
  cache_key TEXT PRIMARY KEY,
  namespace TEXT NOT NULL,
  payload JSONB NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_api_response_cache_namespace_expires
  ON api_response_cache (namespace, expires_at);

-- On-demand cache for only hot people; payload is an array of related title keys.
CREATE TABLE IF NOT EXISTS recommendation_person_cache (
  person_id INTEGER NOT NULL,
  profession TEXT NOT NULL,
  payload JSONB NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  hit_count INTEGER NOT NULL DEFAULT 0,
  last_accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (person_id, profession)
);
CREATE INDEX IF NOT EXISTS idx_recommendation_person_cache_hot
  ON recommendation_person_cache (last_accessed_at DESC, hit_count DESC);
