-- TMDB uses 0 for "no rating"; storing it as a real score confuses sorting and
-- the API.  Normalize zeros to NULL and enforce a positive 0-10 rating.
CREATE OR REPLACE FUNCTION normalize_imdb_rating() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE'
     AND OLD.imdb_id IS NOT NULL AND OLD.imdb_id <> ''
     AND NEW.imdb_id IS DISTINCT FROM OLD.imdb_id THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  END IF;

  IF NEW.imdb_id IS NULL OR NEW.imdb_id = '' THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  ELSIF NEW.rating_imdb IS NOT NULL AND COALESCE(NEW.votes_imdb, 0) <= 0 THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  END IF;

  IF TG_OP = 'UPDATE'
     AND OLD.kp_id IS NOT NULL AND OLD.kp_id > 0
     AND NEW.kp_id IS DISTINCT FROM OLD.kp_id THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  END IF;

  IF NEW.kp_id IS NULL OR NEW.kp_id <= 0 THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  ELSIF NEW.rating_kp IS NOT NULL AND COALESCE(NEW.votes_kp, 0) <= 0 THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  END IF;

  IF NEW.rating_tmdb IS NOT NULL AND NEW.rating_tmdb <= 0 THEN
    NEW.rating_tmdb := NULL;
  END IF;

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_normalize_imdb_rating ON items_minimal;
CREATE TRIGGER trg_normalize_imdb_rating
BEFORE INSERT OR UPDATE OF imdb_id, rating_imdb, votes_imdb, kp_id, rating_kp, votes_kp, rating_tmdb
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION normalize_imdb_rating();

UPDATE items_minimal
SET rating_tmdb = NULL
WHERE rating_tmdb IS NOT NULL AND rating_tmdb <= 0;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_tmdb_rating_positive') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_tmdb_rating_positive
      CHECK (rating_tmdb IS NULL OR (rating_tmdb > 0 AND rating_tmdb <= 10)) NOT VALID;
  END IF;
END $$;
