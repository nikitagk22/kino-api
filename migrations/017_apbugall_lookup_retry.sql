ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS apbugall_catalog_seen_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS apbugall_lookup_started_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS apbugall_lookup_next_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS apbugall_lookup_expires_at TIMESTAMPTZ;
