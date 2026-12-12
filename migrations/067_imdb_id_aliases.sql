-- IMDb occasionally has two IDs for the same title.  The old ID redirects
-- to the current one on imdb.com, but TMDB, OMDb and Alloha/Apbugall only
-- know the current ID.  Keep a small alias table so the API can resolve the
-- old links found on torrent trackers.
CREATE TABLE IF NOT EXISTS imdb_id_aliases (
  old_id TEXT PRIMARY KEY CHECK (old_id ~ '^tt[0-9]{5,12}$'),
  new_id TEXT NOT NULL CHECK (new_id ~ '^tt[0-9]{5,12}$'),
  source TEXT NOT NULL DEFAULT 'manual',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE imdb_id_aliases IS
  'Old IMDb IDs that redirect to another current ID; used by /titles/by/imdb.';

-- Known example: Only Murders in the Building.
INSERT INTO imdb_id_aliases (old_id, new_id, source)
VALUES ('tt12851524', 'tt11691774', 'manual')
ON CONFLICT (old_id) DO NOTHING;
