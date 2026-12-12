-- Durable Kinopoisk collection pages. The API writes every successful
-- response here and serves the stored copy when Kinopoisk is unavailable, so
-- an outage does not turn the collections into empty lists or 503s.
CREATE TABLE IF NOT EXISTS kp_collections (
  collection TEXT NOT NULL,
  page INTEGER NOT NULL CHECK (page BETWEEN 1 AND 50),
  payload JSONB NOT NULL,
  item_count INTEGER NOT NULL DEFAULT 0,
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_error_at TIMESTAMPTZ,
  last_error TEXT,
  PRIMARY KEY (collection, page)
);

-- The old one-hour cache held the same payloads with a hard expiry and no
-- stale fallback. Durable rows replace it.
DELETE FROM api_response_cache WHERE namespace = 'collection';
