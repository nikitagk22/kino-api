CREATE TABLE IF NOT EXISTS api_metrics_hourly (
  bucket_hour TIMESTAMPTZ NOT NULL,
  key_prefix TEXT NOT NULL,
  endpoint_category TEXT NOT NULL,
  status_code INT NOT NULL,
  requests INT NOT NULL DEFAULT 1,
  total_duration_ms BIGINT NOT NULL DEFAULT 0,
  max_duration_ms INT NOT NULL DEFAULT 0,
  PRIMARY KEY (bucket_hour, key_prefix, endpoint_category, status_code)
);

CREATE INDEX IF NOT EXISTS idx_api_metrics_hourly_bucket
  ON api_metrics_hourly (bucket_hour DESC);

CREATE INDEX IF NOT EXISTS idx_api_metrics_hourly_prefix
  ON api_metrics_hourly (key_prefix, bucket_hour DESC);
