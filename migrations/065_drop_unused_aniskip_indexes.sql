-- Remove two indexes with no useful access path.
--
-- idx_aniskip_length repeats the (anime_id, episode_number, skip_type) prefix
-- of idx_aniskip_lookup and is never used for episode_length filtering.
-- anime_slug in anime_fillers is write-only for this application.
DROP INDEX IF EXISTS idx_aniskip_length;
DROP INDEX IF EXISTS idx_anime_fillers_slug;
