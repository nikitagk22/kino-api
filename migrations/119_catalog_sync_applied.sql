-- Target-side state for the catalog sync importer.
-- The source writes gzipped change files and a manifest.  The target records
-- every file it has applied so a restart or a repeated poll does not replay it.

CREATE TABLE IF NOT EXISTS catalog_sync_applied (
  file_name TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL,
  applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_catalog_sync_applied_at
  ON catalog_sync_applied (applied_at);
