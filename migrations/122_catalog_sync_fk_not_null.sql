-- Nullable foreign-key columns break the outbox id ordering guarantee.
--
-- A child row can be inserted with a NULL FK, then the parent is inserted,
-- then the child is linked by a later UPDATE.  The child keeps the lower
-- outbox id and would be exported before its parent.  These composite keys
-- include media_type.  Current data has no NULLs and every writer supplies a
-- value, so make the guarantee explicit in the schema.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM seasons WHERE media_type IS NULL) THEN
    RAISE EXCEPTION 'seasons.media_type contains NULL values; fix them before migration 122';
  END IF;
  IF EXISTS (SELECT 1 FROM skip_timestamps WHERE media_type IS NULL) THEN
    RAISE EXCEPTION 'skip_timestamps.media_type contains NULL values; fix them before migration 122';
  END IF;
  IF EXISTS (SELECT 1 FROM skip_timestamp_providers WHERE media_type IS NULL) THEN
    RAISE EXCEPTION 'skip_timestamp_providers.media_type contains NULL values; fix them before migration 122';
  END IF;
END;
$$;

ALTER TABLE seasons ALTER COLUMN media_type SET NOT NULL;
ALTER TABLE skip_timestamps ALTER COLUMN media_type SET NOT NULL;
ALTER TABLE skip_timestamp_providers ALTER COLUMN media_type SET NOT NULL;
