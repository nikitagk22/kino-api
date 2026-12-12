CREATE OR REPLACE FUNCTION jsonb_object_length(j jsonb)
RETURNS integer
LANGUAGE sql
IMMUTABLE
RETURN (SELECT count(*)::integer FROM jsonb_object_keys(j));

CREATE TABLE IF NOT EXISTS anime_mappings (
  id SERIAL PRIMARY KEY,
  tmdb_id INTEGER NOT NULL,
  media_type VARCHAR(10) NOT NULL DEFAULT 'tv',
  season_number INTEGER,
  episode_offset INTEGER NOT NULL DEFAULT 0,
  mal_id INTEGER NOT NULL,
  anidb_id INTEGER,
  anilist_id INTEGER,
  kitsu_id INTEGER,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT anime_mappings_mal_tmdb_unique UNIQUE (mal_id, tmdb_id, media_type)
);

CREATE INDEX IF NOT EXISTS idx_anime_mappings_tmdb ON anime_mappings (tmdb_id, media_type, season_number);
CREATE INDEX IF NOT EXISTS idx_anime_mappings_mal_id ON anime_mappings (mal_id);
CREATE INDEX IF NOT EXISTS idx_anime_mappings_anilist_id ON anime_mappings (anilist_id) WHERE anilist_id IS NOT NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='database_sync_changes') THEN
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger
       WHERE tgrelid='public.anime_mappings'::regclass
         AND tgname='trg_capture_database_sync_change'
    ) THEN
      CREATE TRIGGER trg_capture_database_sync_change
        AFTER INSERT OR UPDATE OR DELETE ON anime_mappings
        FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
    END IF;
  END IF;
END $$;
