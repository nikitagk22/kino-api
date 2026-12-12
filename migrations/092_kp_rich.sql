-- Rich Kinopoisk metadata: facts, awards, box office, premieres, relations,
-- streaming sources, videos and credits.  One row per title keeps the hot
-- items_minimal table small, while the scalar columns below are cheap and are
-- returned with every title card.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS rating_mpaa text,
  ADD COLUMN IF NOT EXISTS has_imax boolean,
  ADD COLUMN IF NOT EXISTS has_3d boolean,
  ADD COLUMN IF NOT EXISTS editor_annotation text,
  ADD COLUMN IF NOT EXISTS production_status text,
  ADD COLUMN IF NOT EXISTS start_year smallint,
  ADD COLUMN IF NOT EXISTS end_year smallint,
  ADD COLUMN IF NOT EXISTS completed boolean,
  ADD COLUMN IF NOT EXISTS reviews_count integer,
  ADD COLUMN IF NOT EXISTS rating_good_review real,
  ADD COLUMN IF NOT EXISTS rating_good_review_votes integer,
  ADD COLUMN IF NOT EXISTS rating_rf_critics real,
  ADD COLUMN IF NOT EXISTS votes_rf_critics integer,
  ADD COLUMN IF NOT EXISTS kp_hd_id text,
  ADD COLUMN IF NOT EXISTS kp_premiere_world date,
  ADD COLUMN IF NOT EXISTS kp_premiere_ru date,
  ADD COLUMN IF NOT EXISTS kp_premiere_digital date,
  ADD COLUMN IF NOT EXISTS kp_premiere_dvd date,
  ADD COLUMN IF NOT EXISTS kp_premiere_bluray date,
  ADD COLUMN IF NOT EXISTS kp_distributors jsonb,
  ADD COLUMN IF NOT EXISTS kp_details_checked_at timestamptz;

CREATE TABLE IF NOT EXISTS title_kp_rich (
  item_id integer NOT NULL,
  media_type text NOT NULL CHECK (media_type IN ('movie', 'tv')),
  kp_id integer NOT NULL,
  facts jsonb,
  awards jsonb,
  box_office jsonb,
  distributions jsonb,
  relations jsonb,
  watch_sources jsonb,
  videos jsonb,
  staff jsonb,
  staff_total integer,
  facts_checked_at timestamptz,
  awards_checked_at timestamptz,
  box_office_checked_at timestamptz,
  distributions_checked_at timestamptz,
  relations_checked_at timestamptz,
  watch_checked_at timestamptz,
  videos_checked_at timestamptz,
  staff_checked_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT NOW(),
  PRIMARY KEY (item_id, media_type)
);

CREATE INDEX IF NOT EXISTS idx_title_kp_rich_kp_id
  ON title_kp_rich (kp_id);
CREATE INDEX IF NOT EXISTS idx_title_kp_rich_updated_at
  ON title_kp_rich (updated_at DESC);

COMMENT ON TABLE title_kp_rich IS
  'Rich Kinopoisk payloads (facts, awards, box office, premieres, relations, watch sources, videos, credits).';
COMMENT ON COLUMN title_kp_rich.staff IS
  'Kinopoisk staff capped by KP_RICH_STAFF_LIMIT; staff_total keeps the original count.';

CREATE TABLE IF NOT EXISTS kp_persons (
  kp_person_id integer PRIMARY KEY,
  name_ru text,
  name_en text,
  sex text,
  web_url text,
  poster_url text,
  growth smallint,
  birthday date,
  death date,
  age smallint,
  birthplace text,
  deathplace text,
  spouses jsonb,
  has_awards integer,
  profession text,
  facts jsonb,
  films jsonb,
  checked_at timestamptz NOT NULL DEFAULT NOW(),
  updated_at timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kp_persons_checked_at
  ON kp_persons (checked_at);

COMMENT ON TABLE kp_persons IS
  'Kinopoisk person profiles cached on demand by /api/v1/people/by/kinopoisk/{id}.';
