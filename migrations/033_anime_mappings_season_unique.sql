-- Migration 033: Support multiple seasons per anime mapping in anime_mappings
ALTER TABLE anime_mappings DROP CONSTRAINT IF EXISTS anime_mappings_mal_tmdb_unique;
DROP INDEX IF EXISTS anime_mappings_mal_tmdb_unique;
DROP INDEX IF EXISTS anime_mappings_mal_tmdb_season_unique;

CREATE UNIQUE INDEX anime_mappings_mal_tmdb_season_unique 
  ON anime_mappings (mal_id, tmdb_id, media_type, season_number) NULLS NOT DISTINCT;
