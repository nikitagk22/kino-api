-- Migration 032: Anime Fillers and Skip Markers enrichment
CREATE TABLE IF NOT EXISTS anime_fillers (
  id SERIAL PRIMARY KEY,
  mal_id INTEGER NOT NULL,
  episode_number INTEGER NOT NULL,
  filler_type VARCHAR(32) NOT NULL, -- 'manga_canon', 'anime_canon', 'mixed', 'filler'
  anime_slug VARCHAR(255),
  title VARCHAR(512),
  air_date DATE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_anime_fillers_mal_episode UNIQUE (mal_id, episode_number)
);

CREATE INDEX IF NOT EXISTS idx_anime_fillers_mal ON anime_fillers (mal_id, episode_number);
CREATE INDEX IF NOT EXISTS idx_anime_fillers_slug ON anime_fillers (anime_slug, episode_number);
CREATE INDEX IF NOT EXISTS idx_anime_fillers_type ON anime_fillers (filler_type);

-- Add source column to skip_timestamps to record provider ('introdb', 'aniskip')
ALTER TABLE skip_timestamps ADD COLUMN IF NOT EXISTS source VARCHAR(32) DEFAULT 'introdb';

-- Database replication triggers if sync is configured
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='database_sync_changes') THEN
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger
       WHERE tgrelid='public.anime_fillers'::regclass
         AND tgname='trg_capture_database_sync_change'
    ) THEN
      CREATE TRIGGER trg_capture_database_sync_change
        AFTER INSERT OR UPDATE OR DELETE ON anime_fillers
        FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
    END IF;
  END IF;
END $$;
