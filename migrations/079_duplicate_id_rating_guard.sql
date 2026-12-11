-- prevent_duplicate_external_ids runs after the rating guard and may null a
-- duplicated imdb_id/kp_id.  It must clear the ratings too, otherwise the row
-- keeps a provider score with no external id.
CREATE OR REPLACE FUNCTION prevent_duplicate_external_ids() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.kp_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM items_minimal
      WHERE kp_id = NEW.kp_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.kp_id := NULL;
      NEW.kp_status := 'conflict';
      NEW.mapping_status := 'conflict';
      NEW.mapping_conflict := 'duplicate_kp';
      NEW.rating_kp := NULL;
      NEW.votes_kp := NULL;
    END IF;

    IF NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> '' AND EXISTS (
      SELECT 1 FROM items_minimal
      WHERE imdb_id = NEW.imdb_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.imdb_id := NULL;
      NEW.rating_imdb := NULL;
      NEW.votes_imdb := NULL;
      NEW.omdb_ratings := NULL;
    END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW.kp_id IS DISTINCT FROM OLD.kp_id AND NEW.kp_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM items_minimal
      WHERE kp_id = NEW.kp_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.kp_id := NULL;
      NEW.kp_status := 'conflict';
      NEW.mapping_status := 'conflict';
      NEW.mapping_conflict := 'duplicate_kp';
      NEW.rating_kp := NULL;
      NEW.votes_kp := NULL;
    END IF;

    IF NEW.imdb_id IS DISTINCT FROM OLD.imdb_id
       AND NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> ''
       AND EXISTS (
         SELECT 1 FROM items_minimal
         WHERE imdb_id = NEW.imdb_id
           AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
       ) THEN
      NEW.imdb_id := NULL;
      NEW.rating_imdb := NULL;
      NEW.votes_imdb := NULL;
      NEW.omdb_ratings := NULL;
    END IF;
  END IF;

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Remove existing orphan ratings.  The cards and every other field stay.
UPDATE items_minimal
SET rating_imdb = NULL, votes_imdb = NULL, omdb_ratings = NULL
WHERE (imdb_id IS NULL OR imdb_id = '')
  AND (rating_imdb IS NOT NULL OR votes_imdb IS NOT NULL OR omdb_ratings IS NOT NULL);
