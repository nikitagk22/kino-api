-- Reviewed external ids for Kinopoisk cards that do not exist in
-- items_minimal yet (for example collection entries). The API never trusts a
-- Kinopoisk imdbId unless this table marks it as verified.
CREATE TABLE IF NOT EXISTS kp_external_ids (
  kp_id BIGINT PRIMARY KEY,
  imdb_id TEXT,
  tmdb_id BIGINT,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'verified', 'invalid', 'not_found')),
  source TEXT,
  note TEXT,
  checked_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kp_external_ids_status_checked
  ON kp_external_ids (status, checked_at);
