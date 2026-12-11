-- Some Russian shows are split by Kinopoisk into one mini-series per season
-- (for example «Изгой»: one KP card per season).  TMDB keeps them as one show
-- with numbered seasons.  This table maps a TMDB season to the KP card that
-- actually contains its episodes.

CREATE TABLE IF NOT EXISTS kp_season_cards (
  tmdb_id INTEGER NOT NULL,
  media_type TEXT NOT NULL DEFAULT 'tv' CHECK (media_type = 'tv'),
  season_number INTEGER NOT NULL CHECK (season_number > 0),
  kp_id BIGINT NOT NULL CHECK (kp_id > 0),
  kp_season_number INTEGER NOT NULL DEFAULT 1 CHECK (kp_season_number > 0),
  source TEXT NOT NULL DEFAULT 'manual',
  note TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (tmdb_id, media_type, season_number),
  FOREIGN KEY (tmdb_id, media_type) REFERENCES items_minimal(id, media_type) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kp_season_cards_kp
  ON kp_season_cards (kp_id);

COMMENT ON TABLE kp_season_cards IS
  'TMDB season -> separate Kinopoisk card mapping for split-season shows.';
COMMENT ON COLUMN kp_season_cards.kp_season_number IS
  'Season number inside the mapped Kinopoisk card, normally 1.';
COMMENT ON COLUMN kp_season_cards.source IS
  'manual, audit, or another importer name.';
