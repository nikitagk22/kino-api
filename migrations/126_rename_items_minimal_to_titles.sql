-- The first parser named the core catalog table items_minimal.  It now stores
-- every movie and TV title, so rename it to titles and update the objects that
-- still spell the old name.  Historical migrations keep their old text: they
-- run before this one on a fresh database.

DO $$
BEGIN
  IF to_regclass('public.items_minimal') IS NOT NULL
     AND to_regclass('public.titles') IS NULL THEN
    ALTER TABLE public.items_minimal RENAME TO titles;
  ELSIF to_regclass('public.titles') IS NULL THEN
    RAISE EXCEPTION 'neither public.items_minimal nor public.titles exists';
  END IF;
END;
$$;

ALTER INDEX IF EXISTS public.items_minimal_pkey RENAME TO titles_pkey;
ALTER INDEX IF EXISTS public.idx_items_minimal_anime_id_checked_at
  RENAME TO idx_titles_anime_id_checked_at;
ALTER INDEX IF EXISTS public.idx_items_minimal_kp_imdb_bulk_checked_at
  RENAME TO idx_titles_kp_imdb_bulk_checked_at;

UPDATE public.catalog_sync_outbox
SET table_name = 'titles'
WHERE table_name = 'items_minimal';

UPDATE public.database_sync_changes
SET table_name = 'titles'
WHERE table_name = 'items_minimal';

CREATE OR REPLACE VIEW public.mapping_conflicts AS
SELECT id, media_type, title_ru, original_title, year, kp_id, imdb_id,
       mapping_conflict, mapping_checked_at
FROM public.titles
WHERE mapping_status = 'conflict';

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
      SELECT 1 FROM titles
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
      SELECT 1 FROM titles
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
      SELECT 1 FROM titles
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
         SELECT 1 FROM titles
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

CREATE OR REPLACE FUNCTION install_database_sync_triggers()
RETURNS INTEGER LANGUAGE plpgsql AS $$
DECLARE
  target RECORD;
  trigger_arguments TEXT;
  installed INTEGER := 0;
BEGIN
  FOR target IN
    SELECT n.nspname AS schema_name,c.relname AS table_name,
           array_agg(a.attname ORDER BY key_column.ord) AS primary_key
      FROM pg_class c
      JOIN pg_namespace n ON n.oid=c.relnamespace
      JOIN pg_index i ON i.indrelid=c.oid AND i.indisprimary
      JOIN unnest(i.indkey) WITH ORDINALITY AS key_column(attnum,ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=key_column.attnum
     WHERE n.nspname='public' AND c.relkind IN ('r','p')
       AND c.relname = ANY(ARRAY[
         'titles','seasons','episodes','cast_crew','movie_cast','skip_timestamps','skip_timestamp_cuts'
       ])
     GROUP BY n.nspname,c.relname
  LOOP
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger t
       WHERE t.tgrelid=format('%I.%I',target.schema_name,target.table_name)::regclass
         AND t.tgname='trg_capture_database_sync_change' AND NOT t.tgisinternal
    ) THEN
      SELECT string_agg(quote_literal(column_name),',') INTO trigger_arguments
        FROM unnest(target.primary_key) AS column_name;
      EXECUTE format(
        'CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR UPDATE OR DELETE ON %I.%I FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change(%s)',
        target.schema_name,target.table_name,trigger_arguments
      );
      installed := installed + 1;
    END IF;
  END LOOP;
  RETURN installed;
END;
$$;

DO $$
BEGIN
  IF to_regclass('public.titles') IS NOT NULL
     AND NOT EXISTS (
       SELECT 1 FROM pg_trigger
       WHERE tgrelid = 'public.titles'::regclass
         AND tgname = 'trg_catalog_sync_block_truncate'
         AND NOT tgisinternal
     ) THEN
    CREATE TRIGGER trg_catalog_sync_block_truncate
      BEFORE TRUNCATE ON public.titles
      FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
  END IF;
END;
$$;
