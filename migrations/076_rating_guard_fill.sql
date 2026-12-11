-- Filling an id for the first time is not the same as replacing it.  The
-- previous guard cleared rating_kp/rating_imdb whenever the id changed,
-- including NULL -> new id, so APPLY_SQL lost the provider ratings it had just
-- copied.  Keep the stale-rating protection only for a real replacement.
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

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_normalize_imdb_rating ON items_minimal;
CREATE TRIGGER trg_normalize_imdb_rating
BEFORE INSERT OR UPDATE OF imdb_id, rating_imdb, votes_imdb, kp_id, rating_kp, votes_kp
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION normalize_imdb_rating();
