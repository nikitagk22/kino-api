-- Small state table for dataset jobs that should not run every day.
CREATE TABLE IF NOT EXISTS imdb_dataset_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE imdb_dataset_state IS
  'Last successful run markers for optional IMDb dataset imports.';
