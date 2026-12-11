-- Catalog sync hardening.
--
-- The target-side triggers must not rewrite imported rows: the outbox already
-- carries the final source image, so a transaction marked with
-- kino.catalog_sync_applying returns NEW unchanged from the three
-- transition-sensitive guards.  Do not use session_replication_role here: it
-- also disables the internal foreign-key triggers and requires a superuser.
--
-- The source keeps a stable source_id and a published file sequence.  Targets
-- store both with every applied file so a source reset, a source rollback, a
-- poisoned file or a retention gap is detected instead of silently skipped.

CREATE TABLE IF NOT EXISTS catalog_sync_state (
  singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
  source_id UUID NOT NULL DEFAULT gen_random_uuid(),
  last_export_seq BIGINT NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO catalog_sync_state (singleton)
VALUES (TRUE)
ON CONFLICT (singleton) DO NOTHING;

ALTER TABLE catalog_sync_applied
  ADD COLUMN IF NOT EXISTS source_id UUID,
  ADD COLUMN IF NOT EXISTS export_seq BIGINT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_sync_applied_seq
  ON catalog_sync_applied (source_id, export_seq)
  WHERE export_seq IS NOT NULL;

-- The exporter makes one delete pass and one upsert pass, both ordered by id.
CREATE INDEX IF NOT EXISTS idx_catalog_sync_outbox_operation_table_id
  ON catalog_sync_outbox (operation, table_name, id);

CREATE OR REPLACE FUNCTION prevent_duplicate_external_ids()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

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
$$;

CREATE OR REPLACE FUNCTION normalize_imdb_rating()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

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
$$;

CREATE OR REPLACE FUNCTION set_is_fully_scanned()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

  NEW.is_fully_scanned := compute_is_fully_scanned(
    NEW.tmdb_status,
    NEW.metadata_status,
    NEW.metadata_checked_at,
    NEW.apbugall_status,
    NEW.kp_status,
    NEW.shikimori_status,
    NEW.myanimelist_status
  );
  RETURN NEW;
END;
$$;
