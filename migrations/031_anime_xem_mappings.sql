-- Add TVDB ID to anime_mappings if not already present
ALTER TABLE anime_mappings ADD COLUMN IF NOT EXISTS tvdb_id INTEGER;
CREATE INDEX IF NOT EXISTS idx_anime_mappings_tvdb_id ON anime_mappings (tvdb_id) WHERE tvdb_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_anime_mappings_anidb_id ON anime_mappings (anidb_id) WHERE anidb_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_anime_mappings_kitsu_id ON anime_mappings (kitsu_id) WHERE kitsu_id IS NOT NULL;

-- TheXEM series-level metadata and alternative scene release names
CREATE TABLE IF NOT EXISTS xem_series (
  tvdb_id INTEGER PRIMARY KEY,
  anidb_id INTEGER,
  names JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_xem_series_anidb_id ON xem_series (anidb_id) WHERE anidb_id IS NOT NULL;

-- TheXEM per-episode mapping (scene <-> tvdb <-> anidb)
CREATE TABLE IF NOT EXISTS xem_episode_mappings (
  id SERIAL PRIMARY KEY,
  tvdb_id INTEGER NOT NULL,
  season_number INTEGER NOT NULL,
  episode_number INTEGER NOT NULL,
  absolute_number INTEGER,
  scene_season INTEGER,
  scene_episode INTEGER,
  scene_absolute INTEGER,
  anidb_id INTEGER,
  anidb_season INTEGER,
  anidb_episode INTEGER,
  anidb_absolute INTEGER,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT xem_episode_mappings_tvdb_season_ep UNIQUE (tvdb_id, season_number, episode_number)
);

CREATE INDEX IF NOT EXISTS idx_xem_episodes_tvdb_season ON xem_episode_mappings (tvdb_id, season_number);
CREATE INDEX IF NOT EXISTS idx_xem_episodes_anidb ON xem_episode_mappings (anidb_id) WHERE anidb_id IS NOT NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='database_sync_changes') THEN
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger
       WHERE tgrelid='public.xem_series'::regclass
         AND tgname='trg_capture_database_sync_change'
    ) THEN
      CREATE TRIGGER trg_capture_database_sync_change
        AFTER INSERT OR UPDATE OR DELETE ON xem_series
        FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('tvdb_id');
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger
       WHERE tgrelid='public.xem_episode_mappings'::regclass
         AND tgname='trg_capture_database_sync_change'
    ) THEN
      CREATE TRIGGER trg_capture_database_sync_change
        AFTER INSERT OR UPDATE OR DELETE ON xem_episode_mappings
        FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
    END IF;
  END IF;
END $$;
