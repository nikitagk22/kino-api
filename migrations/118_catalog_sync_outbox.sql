-- Catalog sync outbox.
--
-- The source database captures changed catalog primary keys in this table.
-- A separate worker reads the latest row image, applies it to the target and
-- deletes acknowledged rows.  Triggers are installed explicitly on the source
-- only, so a target database never captures the API's own writes.

CREATE TABLE IF NOT EXISTS catalog_sync_outbox (
  id BIGSERIAL PRIMARY KEY,
  table_name TEXT NOT NULL,
  key_data JSONB NOT NULL,
  operation TEXT NOT NULL CHECK (operation IN ('upsert', 'delete')),
  row_data JSONB,
  changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (table_name, key_data)
);

CREATE INDEX IF NOT EXISTS idx_catalog_sync_outbox_changed
  ON catalog_sync_outbox (changed_at);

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
        id = EXCLUDED.id,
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
    id = EXCLUDED.id,
    operation = EXCLUDED.operation,
    row_data = EXCLUDED.row_data,
    changed_at = NOW();

  IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END;
$$;

CREATE OR REPLACE FUNCTION install_catalog_sync_triggers()
RETURNS INTEGER
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  target_table TEXT;
  trigger_arguments TEXT;
  installed INTEGER := 0;
  tables TEXT[] := ARRAY[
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
  FOREACH target_table IN ARRAY tables LOOP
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

CREATE OR REPLACE FUNCTION set_catalog_sync_capture(p_enabled BOOLEAN)
RETURNS INTEGER
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  target RECORD;
  enable_capture BOOLEAN := COALESCE(p_enabled, FALSE);
  changed INTEGER := 0;
BEGIN
  FOR target IN
    SELECT t.tgrelid::regclass AS relation, t.tgenabled
      FROM pg_trigger t
      JOIN pg_class c ON c.oid = t.tgrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE t.tgname = 'trg_catalog_sync_capture'
       AND NOT t.tgisinternal
       AND n.nspname = 'public'
  LOOP
    IF enable_capture AND target.tgenabled = 'D' THEN
      EXECUTE format('ALTER TABLE %s ENABLE TRIGGER trg_catalog_sync_capture', target.relation);
      changed := changed + 1;
    ELSIF NOT enable_capture AND target.tgenabled <> 'D' THEN
      EXECUTE format('ALTER TABLE %s DISABLE TRIGGER trg_catalog_sync_capture', target.relation);
      changed := changed + 1;
    END IF;
  END LOOP;
  RETURN changed;
END;
$$;
