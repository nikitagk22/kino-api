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
