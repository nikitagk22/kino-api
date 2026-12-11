-- Known title aliases used when a provider names the same title differently.
--
-- The first consumer is OMDb: IMDb often uses an English title ("Red Roses")
-- while TMDB stores the original title ("Rote Rosen").  Aliases are kept in a
-- separate table so they can be reviewed and reused by other providers.

CREATE TABLE IF NOT EXISTS item_title_aliases (
  tmdb_id INTEGER NOT NULL,
  media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
  alias TEXT NOT NULL CHECK (btrim(alias) <> ''),
  source TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (tmdb_id, media_type, alias, source),
  FOREIGN KEY (tmdb_id, media_type) REFERENCES items_minimal(id, media_type) ON DELETE CASCADE
);

COMMENT ON TABLE item_title_aliases IS
  'Alternative provider titles for a TMDB title, used for provider matching.';
COMMENT ON COLUMN item_title_aliases.source IS
  'Who supplied the alias, for example manual, tmdb or omdb.';
