-- Provider media counters are kept for 30 days for analytics; the cleanup job
-- filters by day, so keep a dedicated index instead of scanning the table as
-- it grows by roughly 7k rows per day.
CREATE INDEX IF NOT EXISTS idx_provider_usage_media_day
  ON provider_usage_media (day);
