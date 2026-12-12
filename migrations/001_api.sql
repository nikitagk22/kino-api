CREATE TABLE IF NOT EXISTS enrichment_cache (
  cache_key TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ready', 'not_found', 'error')),
  payload JSONB,
  attempts INTEGER NOT NULL DEFAULT 1,
  last_error TEXT,
  expires_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_enrichment_cache_expires_at
  ON enrichment_cache (expires_at);
