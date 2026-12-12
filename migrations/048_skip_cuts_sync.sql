-- Include cut variants in the database sync change log.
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
         'items_minimal','seasons','episodes','cast_crew','movie_cast','skip_timestamps','skip_timestamp_cuts'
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

SELECT install_database_sync_triggers();
