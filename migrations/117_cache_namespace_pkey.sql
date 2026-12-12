-- The cache key is only unique inside its namespace. Add a namespace-aware
-- unique index without dropping the legacy cache_key primary key, so old and
-- new app replicas can write during a rolling deploy.
CREATE UNIQUE INDEX IF NOT EXISTS api_response_cache_namespace_key
  ON api_response_cache (namespace, cache_key);
