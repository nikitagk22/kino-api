-- Record the outcome of the last OMDb season check.  A `rejected` response
-- (title or season mismatch) is almost always deterministic, so it is not
-- retried automatically: it is marked checked like any other response and can
-- be requeued after a matcher/data fix with:
--
--   UPDATE seasons
--   SET imdb_rating_checked_at = NULL,
--       imdb_rating_status = NULL,
--       imdb_rating_reject_reason = NULL
--   WHERE imdb_rating_status = 'rejected';

ALTER TABLE seasons ADD COLUMN IF NOT EXISTS imdb_rating_status TEXT;
ALTER TABLE seasons ADD COLUMN IF NOT EXISTS imdb_rating_reject_reason TEXT;

ALTER TABLE seasons DROP CONSTRAINT IF EXISTS seasons_imdb_rating_status_check;
ALTER TABLE seasons ADD CONSTRAINT seasons_imdb_rating_status_check
  CHECK (
    imdb_rating_status IS NULL
    OR imdb_rating_status IN ('ok', 'not_found', 'rejected')
  );

COMMENT ON COLUMN seasons.imdb_rating_status IS
  'Outcome of the last OMDb season check: ok, not_found or rejected. NULL means checked before status tracking.';
COMMENT ON COLUMN seasons.imdb_rating_reject_reason IS
  'Why OMDb rejected the season (title_mismatch, season_mismatch, ...); NULL unless status = rejected.';
