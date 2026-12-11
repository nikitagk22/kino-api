-- Queue and outcome tracking for the standalone TMDB metadata worker.
--
-- The worker deliberately keeps its own freshness marker instead of touching
-- items_minimal.updated_at: that column drives the ongoing-series rotation and
-- the incremental /changes feed.  Enrichment changes are still captured by the
-- database sync triggers.

ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS metadata_checked_at TIMESTAMPTZ;
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS metadata_status VARCHAR(16);
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS metadata_version SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE items_minimal DROP CONSTRAINT IF EXISTS items_minimal_metadata_status_check;
ALTER TABLE items_minimal ADD CONSTRAINT items_minimal_metadata_status_check
  CHECK (
    metadata_status IS NULL
    OR metadata_status IN ('ok', 'fallback', 'not_found', 'error')
  );

CREATE INDEX IF NOT EXISTS idx_items_metadata_queue
  ON items_minimal (metadata_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST)
  WHERE id > 0 AND tmdb_status = 'done';

COMMENT ON COLUMN items_minimal.metadata_checked_at IS
  'Last TMDB metadata enrichment attempt; NULL means never processed by the metadata worker.';
COMMENT ON COLUMN items_minimal.metadata_status IS
  'Outcome of the last metadata enrichment: ok, fallback, not_found or error.';
COMMENT ON COLUMN items_minimal.metadata_version IS
  'Metadata enrichment rule version; bump it to requeue the whole catalog after a logic change.';
