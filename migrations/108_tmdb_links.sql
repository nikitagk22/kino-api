-- TMDB's own similar/recommendations lists, fetched in the existing details
-- request.  They are different algorithms: similar uses genres/keywords,
-- recommendations uses user ratings/favourites.  Arrays are TMDB ids in TMDB
-- order; local ids are resolved on read.

CREATE TABLE IF NOT EXISTS title_tmdb_links (
  item_id integer NOT NULL,
  media_type text NOT NULL CHECK (media_type IN ('movie', 'tv')),
  similar_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  recommendation_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  checked_at timestamptz NOT NULL DEFAULT NOW(),
  PRIMARY KEY (item_id, media_type)
);

CREATE INDEX IF NOT EXISTS idx_title_tmdb_links_checked_at
  ON title_tmdb_links (checked_at);

COMMENT ON TABLE title_tmdb_links IS
  'TMDB similar and recommendations id lists in TMDB order, refreshed by metadata enrichment.';
COMMENT ON COLUMN title_tmdb_links.similar_ids IS
  'TMDB /similar ids (genres + plot keywords).';
COMMENT ON COLUMN title_tmdb_links.recommendation_ids IS
  'TMDB /recommendations ids (user ratings/favourites).';
