-- Shikimori/MAL ratings are filled on first anime enrichment, but never
-- refreshed afterwards.  This column rotates a separate rating refresh.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS anime_rating_checked_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_items_anime_rating_queue
  ON items_minimal (anime_rating_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id)
  WHERE tmdb_status = 'done' AND (shikimori_id IS NOT NULL OR myanimelist_id IS NOT NULL);

COMMENT ON COLUMN items_minimal.anime_rating_checked_at IS
  'When Shikimori/MAL ratings were last refreshed for this anime title.';
