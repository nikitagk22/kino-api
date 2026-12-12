-- P0 follow-up: force a one-time refresh of rows written by the old parser and
-- remove cached episodes whose number is outside the season's known range.
-- The cache is derived, so deleting invalid rows is safe.

DELETE FROM skip_timestamps st
USING seasons s
WHERE s.tmdb_id = st.tmdb_id
  AND s.media_type = st.media_type
  AND s.season_number = st.season_number
  AND s.episode_count IS NOT NULL
  AND s.episode_count > 0
  AND st.episode_number IS NOT NULL
  AND st.episode_number > s.episode_count;

DELETE FROM skip_timestamp_providers p
USING seasons s
WHERE s.tmdb_id = p.tmdb_id
  AND s.media_type = p.media_type
  AND s.season_number = p.season_number
  AND s.episode_count IS NOT NULL
  AND s.episode_count > 0
  AND p.episode_number IS NOT NULL
  AND p.episode_number > s.episode_count;

-- Rows older than 20 days are already stale under the new TTL. Mark the recent
-- ones stale too so the first request after deploy re-fetches them with the new
-- parser, absolute AniSkip numbering and duration checks.
UPDATE skip_timestamps
SET updated_at = NOW() - INTERVAL '31 days'
WHERE updated_at > NOW() - INTERVAL '20 days';

UPDATE skip_timestamp_providers
SET updated_at = NOW() - INTERVAL '31 days'
WHERE updated_at > NOW() - INTERVAL '20 days';
