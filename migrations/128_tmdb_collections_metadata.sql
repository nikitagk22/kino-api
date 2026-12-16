-- Optional TMDB metadata and movie franchise collection reference.
-- These columns are additive and are hidden from the legacy catalog-sync
-- manifest shape so older targets can keep importing without this migration.
ALTER TABLE public.titles
  ADD COLUMN IF NOT EXISTS tmdb_collection JSONB,
  ADD COLUMN IF NOT EXISTS production_companies JSONB,
  ADD COLUMN IF NOT EXISTS networks JSONB,
  ADD COLUMN IF NOT EXISTS spoken_languages JSONB,
  ADD COLUMN IF NOT EXISTS original_language TEXT,
  ADD COLUMN IF NOT EXISTS keywords JSONB,
  ADD COLUMN IF NOT EXISTS creators JSONB;
