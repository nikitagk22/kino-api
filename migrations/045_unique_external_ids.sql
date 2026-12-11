-- One external id must belong to one row.
--
-- The unique indexes are the hard guarantee.  The trigger makes writers
-- behave gracefully: instead of aborting a transaction on a duplicate, it
-- clears the incoming duplicate and marks a duplicate kp_id as a conflict.
-- The weekly audit/reconcile can then find the correct mapping.

CREATE UNIQUE INDEX IF NOT EXISTS idx_items_kp_id_unique
  ON items_minimal (kp_id)
  WHERE kp_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_items_imdb_id_unique
  ON items_minimal (imdb_id)
  WHERE imdb_id IS NOT NULL AND imdb_id <> '';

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
    END IF;

    IF NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> '' AND EXISTS (
      SELECT 1 FROM items_minimal
      WHERE imdb_id = NEW.imdb_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.imdb_id := NULL;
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
    END IF;

    IF NEW.imdb_id IS DISTINCT FROM OLD.imdb_id
       AND NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> ''
       AND EXISTS (
         SELECT 1 FROM items_minimal
         WHERE imdb_id = NEW.imdb_id
           AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
       ) THEN
      NEW.imdb_id := NULL;
    END IF;
  END IF;

  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_duplicate_external_ids ON items_minimal;
CREATE TRIGGER trg_prevent_duplicate_external_ids
  BEFORE INSERT OR UPDATE OF kp_id, imdb_id ON items_minimal
  FOR EACH ROW EXECUTE FUNCTION prevent_duplicate_external_ids();
