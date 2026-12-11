-- Triggers normalize ratings, but a future trigger-order change must not be
-- able to leave a provider score without its external id.  These checks are a
-- database-level backstop.  Existing rows were verified to have zero
-- violations, so NOT VALID is enough for new writes; validate separately.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_imdb_rating_requires_id') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_imdb_rating_requires_id
      CHECK (rating_imdb IS NULL OR (imdb_id IS NOT NULL AND imdb_id <> '')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_imdb_votes_requires_id') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_imdb_votes_requires_id
      CHECK (votes_imdb IS NULL OR (imdb_id IS NOT NULL AND imdb_id <> '')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_kp_rating_requires_id') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_kp_rating_requires_id
      CHECK (rating_kp IS NULL OR kp_id IS NOT NULL) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_kp_votes_requires_id') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_kp_votes_requires_id
      CHECK (votes_kp IS NULL OR kp_id IS NOT NULL) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_imdb_rating_has_votes') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_imdb_rating_has_votes
      CHECK (rating_imdb IS NULL OR COALESCE(votes_imdb, 0) > 0) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_kp_rating_has_votes') THEN
    ALTER TABLE items_minimal
      ADD CONSTRAINT chk_kp_rating_has_votes
      CHECK (rating_kp IS NULL OR COALESCE(votes_kp, 0) > 0) NOT VALID;
  END IF;
END $$;
