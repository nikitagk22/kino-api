-- Streaming providers are not part of the catalogue anymore. Remove the
-- Alloha/Kinopoisk watch links and their recheck timestamp.

ALTER TABLE title_kp_rich
  DROP COLUMN IF EXISTS watch_sources,
  DROP COLUMN IF EXISTS watch_checked_at;
