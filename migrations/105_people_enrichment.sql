-- no-transaction
-- Person profiles enriched from TMDB.  cast_crew.id remains the TMDB person
-- id, so no identifier from Kinopoisk is mixed into this table.

ALTER TABLE cast_crew
  ADD COLUMN IF NOT EXISTS death_date text,
  ADD COLUMN IF NOT EXISTS place_of_birth text,
  ADD COLUMN IF NOT EXISTS gender smallint,
  ADD COLUMN IF NOT EXISTS known_for_department text,
  ADD COLUMN IF NOT EXISTS popularity real,
  ADD COLUMN IF NOT EXISTS tmdb_person_checked_at timestamptz,
  ADD COLUMN IF NOT EXISTS tmdb_person_status varchar(20);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_cast_crew_tmdb_person_queue
  ON cast_crew (tmdb_person_checked_at, id);

COMMENT ON COLUMN cast_crew.birth_date IS
  'ISO date from TMDB person details.';
COMMENT ON COLUMN cast_crew.death_date IS
  'ISO date from TMDB person details.';
COMMENT ON COLUMN cast_crew.tmdb_person_checked_at IS
  'When the TMDB person profile was last checked.';
COMMENT ON COLUMN cast_crew.tmdb_person_status IS
  'ok, not_found or error for the last TMDB person request.';
