-- Track the last TMDB rating refresh separately from updated_at.
--
-- updated_at is bumped by many unrelated maintenance paths (episodes, KP
-- enrichment, Apbugall imports), so using it to rotate the rating backlog
-- would starve rows that are frequently touched for other reasons.  A NULL
-- value means "never checked"; the daily updater fills it after every
-- successful refresh (and after a permanent 404).
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS rating_checked_at TIMESTAMPTZ;

COMMENT ON COLUMN items_minimal.rating_checked_at IS
  'Last TMDB rating refresh attempt used to rotate the recent-release rating queue; NULL means never checked.';
