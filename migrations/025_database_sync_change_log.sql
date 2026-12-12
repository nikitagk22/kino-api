CREATE TABLE IF NOT EXISTS database_sync_changes (
  id BIGSERIAL PRIMARY KEY,
  table_name TEXT NOT NULL,
  operation TEXT NOT NULL CHECK (operation IN ('upsert','delete')),
  key_data JSONB NOT NULL,
  row_data JSONB,
  changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (table_name, key_data)
);

CREATE INDEX IF NOT EXISTS idx_database_sync_changes_order
  ON database_sync_changes (id);

CREATE OR REPLACE FUNCTION capture_database_sync_change()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  source_row JSONB;
  primary_key JSONB;
  old_row JSONB;
  old_primary_key JSONB;
BEGIN
  IF current_setting('kino.sync_applying', TRUE) = 'true' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
  END IF;

  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN source_row := to_jsonb(OLD); ELSE source_row := to_jsonb(NEW); END IF;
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
      INSERT INTO database_sync_changes (table_name,operation,key_data,row_data)
      VALUES (TG_TABLE_NAME,'delete',old_primary_key,NULL)
      ON CONFLICT (table_name,key_data) DO UPDATE SET
        id=EXCLUDED.id,operation='delete',row_data=NULL,changed_at=NOW();
    END IF;
  END IF;

  INSERT INTO database_sync_changes (table_name,operation,key_data,row_data)
  VALUES (TG_TABLE_NAME,CASE WHEN TG_OP='DELETE' THEN 'delete' ELSE 'upsert' END,primary_key,
          CASE WHEN TG_OP='DELETE' THEN NULL ELSE source_row END)
  ON CONFLICT (table_name,key_data) DO UPDATE SET
    id=EXCLUDED.id,
    operation=EXCLUDED.operation,
    row_data=EXCLUDED.row_data,
    changed_at=NOW();

  IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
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
         'items_minimal','seasons','episodes','cast_crew','movie_cast','skip_timestamps'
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
