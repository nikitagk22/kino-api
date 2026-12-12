-- Do not let the target-side recommendation trigger rewrite synced values.
-- During catalog import the importer sets kino.catalog_sync_applying=true;
-- the trigger must leave recommendation_updated_at/recommendation_cache_valid
-- exactly as the source sent them.  Normal worker writes still invalidate the
-- cache because the setting is false outside the import transaction.

CREATE OR REPLACE FUNCTION set_recommendation_updated_at()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;
  NEW.recommendation_updated_at = NOW();
  NEW.recommendation_cache_valid = FALSE;
  RETURN NEW;
END;
$$;
