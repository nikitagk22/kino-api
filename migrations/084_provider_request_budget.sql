-- Persistent budget for a daily TMDB reconciliation run.  Update and
-- investigation requests share one total, so extra diagnostics cannot exceed
-- the daily allowance or starve the normal update phase.
CREATE TABLE IF NOT EXISTS provider_request_budget (
  provider text NOT NULL,
  day date NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
  total_limit integer NOT NULL CHECK (total_limit > 0),
  update_used integer NOT NULL DEFAULT 0 CHECK (update_used >= 0),
  investigation_used integer NOT NULL DEFAULT 0 CHECK (investigation_used >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (provider, day)
);
