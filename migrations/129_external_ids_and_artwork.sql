-- Optional external identifiers, localized TMDB artwork metadata and worker
-- diagnostics.  These columns are additive and hidden from the legacy
-- catalog-sync manifest shape so older targets can keep importing without
-- this migration.
ALTER TABLE public.titles
  ADD COLUMN IF NOT EXISTS tvdb_id BIGINT,
  ADD COLUMN IF NOT EXISTS tvmaze_id BIGINT,
  ADD COLUMN IF NOT EXISTS tmdb_artwork JSONB;

CREATE INDEX IF NOT EXISTS idx_titles_tvdb_id
  ON public.titles (tvdb_id) WHERE tvdb_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_titles_tvmaze_id
  ON public.titles (tvmaze_id) WHERE tvmaze_id IS NOT NULL;

COMMENT ON COLUMN public.titles.tvdb_id IS
  'TheTVDB numeric id from TMDB external ids or validated mapping datasets.';
COMMENT ON COLUMN public.titles.tvmaze_id IS
  'TVmaze numeric id for series from validated mapping datasets.';
COMMENT ON COLUMN public.titles.tmdb_artwork IS
  'Compact language/vote-ranked TMDB posters, backdrops and logos.';

ALTER TABLE public.scheduled_job_runs
  ADD COLUMN IF NOT EXISTS details JSONB;

COMMENT ON COLUMN public.scheduled_job_runs.details IS
  'Structured worker diagnostics and counters; technical table, never synced.';
