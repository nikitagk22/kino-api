ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS omdb_ratings jsonb,
  ADD COLUMN IF NOT EXISTS omdb_status character varying(20) DEFAULT 'pending';

CREATE INDEX IF NOT EXISTS idx_items_minimal_omdb_status
  ON items_minimal (omdb_status)
  WHERE omdb_status = 'pending';
