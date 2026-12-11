-- Fallback for Kinopoisk ids >= 15,000,000. The unofficial Kinopoisk API
-- rejects this range with HTTP 400, but Alloha/Apbugall still returns valid
-- base metadata for the same id.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS alloha_details jsonb,
  ADD COLUMN IF NOT EXISTS alloha_checked_at timestamptz;

COMMENT ON COLUMN items_minimal.alloha_details IS
  'Compact Alloha payload for KP ids >= 15M (no iframe/translations/token).';
COMMENT ON COLUMN items_minimal.alloha_checked_at IS
  'When the Alloha fallback was last checked for a KP id >= 15M.';
