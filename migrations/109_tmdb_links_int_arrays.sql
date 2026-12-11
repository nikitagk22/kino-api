-- Store TMDB link ids as integer arrays.  JSONB arrays carry quotes, commas
-- and object overhead; int4 arrays are about 60% smaller for the same ids.

ALTER TABLE title_tmdb_links
  ADD COLUMN IF NOT EXISTS similar_id_array integer[],
  ADD COLUMN IF NOT EXISTS recommendation_id_array integer[];

UPDATE title_tmdb_links
SET similar_id_array = ARRAY(
      SELECT value::integer FROM jsonb_array_elements_text(similar_ids) AS value
    ),
    recommendation_id_array = ARRAY(
      SELECT value::integer FROM jsonb_array_elements_text(recommendation_ids) AS value
    );

ALTER TABLE title_tmdb_links
  DROP COLUMN similar_ids,
  DROP COLUMN recommendation_ids;

ALTER TABLE title_tmdb_links
  RENAME COLUMN similar_id_array TO similar_ids;

ALTER TABLE title_tmdb_links
  RENAME COLUMN recommendation_id_array TO recommendation_ids;

ALTER TABLE title_tmdb_links
  ALTER COLUMN similar_ids SET DEFAULT '{}'::integer[],
  ALTER COLUMN similar_ids SET NOT NULL,
  ALTER COLUMN recommendation_ids SET DEFAULT '{}'::integer[],
  ALTER COLUMN recommendation_ids SET NOT NULL;

COMMENT ON COLUMN title_tmdb_links.similar_ids IS
  'TMDB /similar ids (genres + plot keywords), integer array in TMDB order.';
COMMENT ON COLUMN title_tmdb_links.recommendation_ids IS
  'TMDB /recommendations ids (user ratings/favourites), integer array in TMDB order.';
