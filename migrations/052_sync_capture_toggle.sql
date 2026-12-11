-- Toggle database sync change capture without dropping trigger definitions.
--
-- The daily updater uses this when SYNC_ENABLED is false: the mirror queue must
-- not grow on a machine that is not allowed to send changes anywhere. Turning
-- capture back on only enables the existing triggers; changes made while it was
-- off are intentionally not recovered, so the target must be re-seeded.

CREATE OR REPLACE FUNCTION set_database_sync_capture(p_enabled BOOLEAN)
RETURNS INTEGER LANGUAGE plpgsql AS $$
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
     WHERE t.tgname = 'trg_capture_database_sync_change'
       AND NOT t.tgisinternal
       AND n.nspname = 'public'
  LOOP
    IF enable_capture AND target.tgenabled = 'D' THEN
      EXECUTE format('ALTER TABLE %s ENABLE TRIGGER trg_capture_database_sync_change', target.relation);
      changed := changed + 1;
    ELSIF NOT enable_capture AND target.tgenabled <> 'D' THEN
      EXECUTE format('ALTER TABLE %s DISABLE TRIGGER trg_capture_database_sync_change', target.relation);
      changed := changed + 1;
    END IF;
  END LOOP;
  RETURN changed;
END;
$$;
