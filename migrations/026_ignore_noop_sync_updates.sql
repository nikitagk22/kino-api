-- Keep the already-installed sync trigger function in sync with migration 025.
-- A SQL UPDATE that leaves every column unchanged must not create a patch.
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
