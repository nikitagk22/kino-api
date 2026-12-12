-- Exact catalog counters for /stats. The API reads one row instead of
-- counting 6.25M episodes on a cold cache miss.
CREATE TABLE IF NOT EXISTS catalog_stats (
  id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
  movies BIGINT NOT NULL DEFAULT 0,
  shows BIGINT NOT NULL DEFAULT 0,
  seasons BIGINT NOT NULL DEFAULT 0,
  episodes BIGINT NOT NULL DEFAULT 0,
  people BIGINT NOT NULL DEFAULT 0,
  markers BIGINT NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO catalog_stats (id, movies, shows, seasons, episodes, people, markers, updated_at)
SELECT TRUE,
       count(*) FILTER (WHERE media_type='movie'),
       count(*) FILTER (WHERE media_type='tv'),
       (SELECT count(*) FROM seasons),
       (SELECT count(*) FROM episodes),
       (SELECT count(*) FROM cast_crew),
       (SELECT count(*) FROM skip_timestamps),
       NOW()
FROM items_minimal WHERE tmdb_status='done'
ON CONFLICT (id) DO NOTHING;
