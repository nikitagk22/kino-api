-- Supporting indexes for content-based recommendations.
-- The first index is used when expanding a title's related people; the
-- second one keeps the candidate lookup by person selective.
CREATE INDEX IF NOT EXISTS idx_movie_cast_title_profession_person
  ON movie_cast (movie_id, media_type, profession, person_id);

CREATE INDEX IF NOT EXISTS idx_movie_cast_person_profession_title
  ON movie_cast (person_id, profession, movie_id, media_type);
