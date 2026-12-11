CREATE TABLE IF NOT EXISTS scheduled_job_runs (
  job_name TEXT NOT NULL,
  run_date DATE NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('running','succeeded','failed')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  error_message TEXT,
  PRIMARY KEY (job_name, run_date)
);
CREATE INDEX IF NOT EXISTS idx_scheduled_job_runs_finished
  ON scheduled_job_runs (finished_at)
  WHERE finished_at IS NOT NULL;
