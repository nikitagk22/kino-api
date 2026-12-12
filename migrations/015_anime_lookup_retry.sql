ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS anime_lookup_started_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS anime_lookup_next_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS anime_lookup_expires_at TIMESTAMPTZ;
