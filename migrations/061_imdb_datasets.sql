-- Official IMDb non-commercial dataset support (episode ratings and aliases).
--
-- Additive only: a nullable episode column plus UNLOGGED staging tables.  No
-- live data is deleted or rewritten by this migration.  The worker fills
-- episodes.imdb_id only when it is NULL, writes only positive ratings and
-- inserts aliases with ON CONFLICT DO NOTHING.

ALTER TABLE episodes ADD COLUMN IF NOT EXISTS imdb_id TEXT;

COMMENT ON COLUMN episodes.imdb_id IS
  'IMDb episode tconst (tt...) from the official title.episode dataset; NULL means not mapped yet.';

CREATE INDEX IF NOT EXISTS idx_episodes_imdb_id
  ON episodes (imdb_id)
  WHERE imdb_id IS NOT NULL;

CREATE UNLOGGED TABLE IF NOT EXISTS stg_imdb_ratings (
  tconst TEXT PRIMARY KEY,
  average_rating REAL NOT NULL CHECK (average_rating > 0 AND average_rating <= 10),
  num_votes BIGINT NOT NULL CHECK (num_votes >= 0)
);

COMMENT ON TABLE stg_imdb_ratings IS
  'Daily IMDb title.ratings staging rows; truncated before and after each sync.';

CREATE UNLOGGED TABLE IF NOT EXISTS stg_imdb_episodes (
  tconst TEXT PRIMARY KEY,
  parent_tconst TEXT NOT NULL,
  season_number INTEGER NOT NULL CHECK (season_number > 0),
  episode_number INTEGER NOT NULL CHECK (episode_number > 0)
);

COMMENT ON TABLE stg_imdb_episodes IS
  'Daily IMDb title.episode staging rows filtered to our parent series.';

CREATE INDEX IF NOT EXISTS idx_stg_imdb_episodes_parent
  ON stg_imdb_episodes (parent_tconst, season_number, episode_number);

CREATE UNLOGGED TABLE IF NOT EXISTS stg_imdb_akas (
  tconst TEXT NOT NULL,
  title TEXT NOT NULL CHECK (btrim(title) <> ''),
  region TEXT,
  language TEXT
);

COMMENT ON TABLE stg_imdb_akas IS
  'Daily IMDb title.akas staging rows filtered to our titles and useful locales.';

CREATE INDEX IF NOT EXISTS idx_stg_imdb_akas_tconst
  ON stg_imdb_akas (tconst);
