-- An IMDb rating without an IMDb id is misleading: the API cannot link it to
-- a title and clients see a score with no source.  Several import paths write
-- provider ratings before the id is resolved.  Normalize every insert/update
-- and clear the ratings that already exist without an id.
CREATE OR REPLACE FUNCTION normalize_imdb_rating() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.imdb_id IS DISTINCT FROM OLD.imdb_id THEN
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

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_normalize_imdb_rating ON items_minimal;
CREATE TRIGGER trg_normalize_imdb_rating
BEFORE INSERT OR UPDATE OF imdb_id, rating_imdb, votes_imdb
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION normalize_imdb_rating();

UPDATE items_minimal
SET rating_imdb = NULL, votes_imdb = NULL, omdb_ratings = NULL
WHERE (imdb_id IS NULL OR imdb_id = '')
  AND (rating_imdb IS NOT NULL OR votes_imdb IS NOT NULL OR omdb_ratings IS NOT NULL);

UPDATE items_minimal
SET rating_imdb = NULL, votes_imdb = NULL, omdb_ratings = NULL
WHERE rating_imdb IS NOT NULL AND COALESCE(votes_imdb, 0) <= 0;

UPDATE items_minimal
SET rating_kp = NULL, votes_kp = NULL
WHERE rating_kp IS NOT NULL AND COALESCE(votes_kp, 0) <= 0;
