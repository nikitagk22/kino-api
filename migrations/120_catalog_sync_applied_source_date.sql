-- The importer needs to distinguish a long-running target from a fresh target
-- with an old base.  Keep the source file creation time on every applied file.

ALTER TABLE catalog_sync_applied
  ADD COLUMN IF NOT EXISTS source_created_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_catalog_sync_applied_source
  ON catalog_sync_applied (source_created_at);
