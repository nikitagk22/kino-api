-- Speed up matching positive TMDB cards to hidden Apbugall rows by title.
-- The partial index covers only the candidates the orphan-merge worker reads.
CREATE INDEX IF NOT EXISTS idx_items_positive_title_lookup
  ON items_minimal (lower(btrim(title_ru)), media_type, year)
  WHERE id > 0 AND kp_id IS NULL AND tmdb_status = 'done';
