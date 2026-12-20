-- no-transaction
-- Performance indexes for people prefix lookup and global cache-expiry cleanup.
--
-- The /people?q= query matches a case-insensitive prefix on name_ru OR name_en
-- and orders by names. Functional btree indexes on lower(name_*) let the planner
-- use a BitmapOr over range conditions instead of a sequential scan. The browse
-- ordering index idx_cast_crew_browse remains available for unfiltered pages.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_name_ru_lower
  ON cast_crew (lower(name_ru));
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_name_en_lower
  ON cast_crew (lower(name_en));

-- Global expiry sweep for api_response_cache (maintenance deletion of expired
-- rows). The existing (namespace, expires_at) index cannot serve a sweep
-- without a namespace predicate.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_api_response_cache_expires_at
  ON api_response_cache (expires_at);

-- Expired recommendation-person cache rows are swept by maintenance too. The
-- table has no secondary index on expires_at.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_recommendation_person_cache_expires_at
  ON recommendation_person_cache (expires_at);
