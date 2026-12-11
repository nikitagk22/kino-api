-- Keep outbox ids stable and acknowledge rows by revision.
--
-- Moving the id on every repeated change let a parent row jump behind its
-- children.  With a small batch size the children could be exported in an
-- earlier file than the parent and fail with a foreign-key error on a target
-- that did not have the parent yet.  The id now stays at its first position,
-- while revision detects a change that happened during export.

ALTER TABLE catalog_sync_outbox
  ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION capture_catalog_sync_change()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  source_row JSONB;
  primary_key JSONB;
  old_row JSONB;
  old_primary_key JSONB;
BEGIN
  IF current_setting('kino.catalog_sync_applying', TRUE) = 'true' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
  END IF;

  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN
    source_row := to_jsonb(OLD);
  ELSE
    source_row := to_jsonb(NEW);
  END IF;

  SELECT jsonb_object_agg(entry.key, entry.value)
    INTO primary_key
    FROM jsonb_each(source_row) AS entry
   WHERE entry.key = ANY(TG_ARGV);

  IF primary_key IS NULL OR jsonb_object_length(primary_key) <> array_length(TG_ARGV, 1) THEN
    RAISE EXCEPTION 'Could not capture primary key for %.%', TG_TABLE_SCHEMA, TG_TABLE_NAME;
  END IF;

  IF TG_OP = 'UPDATE' THEN
    old_row := to_jsonb(OLD);
    SELECT jsonb_object_agg(entry.key, entry.value)
      INTO old_primary_key
      FROM jsonb_each(old_row) AS entry
     WHERE entry.key = ANY(TG_ARGV);
    IF old_primary_key IS DISTINCT FROM primary_key THEN
      INSERT INTO catalog_sync_outbox (table_name, operation, key_data, row_data)
      VALUES (TG_TABLE_NAME, 'delete', old_primary_key, NULL)
      ON CONFLICT (table_name, key_data) DO UPDATE SET
        revision = catalog_sync_outbox.revision + 1,
        operation = 'delete',
        row_data = NULL,
        changed_at = NOW();
    END IF;
  END IF;

  INSERT INTO catalog_sync_outbox (table_name, operation, key_data, row_data)
  VALUES (
    TG_TABLE_NAME,
    CASE WHEN TG_OP = 'DELETE' THEN 'delete' ELSE 'upsert' END,
    primary_key,
    CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE source_row END
  )
  ON CONFLICT (table_name, key_data) DO UPDATE SET
    revision = catalog_sync_outbox.revision + 1,
    operation = EXCLUDED.operation,
    row_data = EXCLUDED.row_data,
    changed_at = NOW();

  IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END;
$$;

-- The no-argument helper carried a fixed list of nineteen tables and silently
-- missed kp_persons and aniskip_segments.  Require the caller to pass the same
-- list it gives the worker.
DROP FUNCTION IF EXISTS install_catalog_sync_triggers();

CREATE OR REPLACE FUNCTION install_catalog_sync_triggers(p_tables TEXT[])
RETURNS INTEGER
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  target_table TEXT;
  trigger_arguments TEXT;
  installed INTEGER := 0;
BEGIN
  IF p_tables IS NULL OR array_length(p_tables, 1) IS NULL THEN
    RAISE EXCEPTION 'install_catalog_sync_triggers requires a non-empty table array';
  END IF;

  FOREACH target_table IN ARRAY p_tables LOOP
    IF to_regclass(format('public.%I', target_table)) IS NULL THEN
      RAISE EXCEPTION 'Sync table public.% does not exist', target_table;
    END IF;

    SELECT string_agg(quote_literal(a.attname), ',' ORDER BY k.ord)
      INTO trigger_arguments
      FROM pg_index i
      JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
     WHERE i.indrelid = format('public.%I', target_table)::regclass
       AND i.indisprimary;

    IF trigger_arguments IS NULL THEN
      RAISE EXCEPTION 'Sync table public.% has no primary key', target_table;
    END IF;

    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger t
       WHERE t.tgrelid = format('public.%I', target_table)::regclass
         AND t.tgname = 'trg_catalog_sync_capture'
         AND NOT t.tgisinternal
    ) THEN
      EXECUTE format(
        'CREATE TRIGGER trg_catalog_sync_capture AFTER INSERT OR UPDATE OR DELETE ON public.%I FOR EACH ROW EXECUTE FUNCTION capture_catalog_sync_change(%s)',
        target_table,
        trigger_arguments
      );
      installed := installed + 1;
    END IF;
  END LOOP;
  RETURN installed;
END;
$$;

-- A row trigger cannot see TRUNCATE.  Refuse it on catalog tables unless the
-- operator explicitly allows it for a controlled re-seed.
CREATE OR REPLACE FUNCTION block_catalog_sync_truncate()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF current_setting('kino.catalog_sync_truncate_allowed', TRUE) = 'true' THEN
    RETURN NULL;
  END IF;
  RAISE EXCEPTION
    'TRUNCATE is forbidden on catalog sync table % (set kino.catalog_sync_truncate_allowed=true to override)',
    TG_TABLE_NAME;
END;
$$;

DO $$
DECLARE
  target_table TEXT;
  catalog_tables TEXT[] := ARRAY[
    'items_minimal',
    'seasons',
    'episodes',
    'cast_crew',
    'movie_cast',
    'title_kp_rich',
    'item_title_aliases',
    'title_tmdb_links',
    'kp_collections',
    'kp_external_ids',
    'kp_season_cards',
    'kp_persons',
    'aniskip_segments',
    'skip_timestamps',
    'skip_timestamp_cuts',
    'skip_timestamp_providers',
    'anime_mappings',
    'anime_fillers',
    'xem_series',
    'xem_episode_mappings',
    'imdb_id_aliases'
  ];
BEGIN
  FOREACH target_table IN ARRAY catalog_tables LOOP
    IF to_regclass(format('public.%I', target_table)) IS NULL THEN
      CONTINUE;
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger
       WHERE tgrelid = format('public.%I', target_table)::regclass
         AND tgname = 'trg_catalog_sync_block_truncate'
         AND NOT tgisinternal
    ) THEN
      EXECUTE format(
        'CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.%I FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate()',
        target_table
      );
    END IF;
  END LOOP;
END;
$$;
