-- Restore canonical skip_timestamps rows that were removed by an older
-- skip_sync.py deletion.  The canonical row is the merged cache and must not
-- be deleted when SkipDB provider data is refreshed.
--
-- Rebuild missing identities from their provider cuts.  Only cuts with real
-- markers or confirmed no_* flags are considered; empty cuts carry no data.

INSERT INTO skip_timestamps (
  tmdb_id, media_type, season_number, episode_number,
  intro_start, intro_end, recap_start, recap_end, credits_start, credits_end,
  preview_start, preview_end, source, updated_at, duration_ms, variants,
  no_intro, no_recap, no_credits, no_preview, segment_sources
)
SELECT DISTINCT ON (c.tmdb_id, c.media_type, c.season_number, c.episode_number)
  c.tmdb_id, c.media_type, c.season_number, c.episode_number,
  c.intro_start, c.intro_end, c.recap_start, c.recap_end, c.credits_start, c.credits_end,
  c.preview_start, c.preview_end, c.provider, c.updated_at, c.duration_ms, c.variants,
  c.no_intro, c.no_recap, c.no_credits, c.no_preview,
  jsonb_strip_nulls(jsonb_build_object(
    'intro', CASE WHEN c.intro_start IS NOT NULL OR c.no_intro THEN c.provider END,
    'recap', CASE WHEN c.recap_start IS NOT NULL OR c.no_recap THEN c.provider END,
    'credits', CASE WHEN c.credits_start IS NOT NULL OR c.no_credits THEN c.provider END,
    'preview', CASE WHEN c.preview_start IS NOT NULL OR c.no_preview THEN c.provider END
  ))
FROM skip_timestamp_cuts c
WHERE NOT EXISTS (
    SELECT 1
    FROM skip_timestamps s
    WHERE s.tmdb_id = c.tmdb_id
      AND s.media_type = c.media_type
      AND s.season_number IS NOT DISTINCT FROM c.season_number
      AND s.episode_number IS NOT DISTINCT FROM c.episode_number
  )
  AND (
    c.intro_start IS NOT NULL OR c.recap_start IS NOT NULL
    OR c.credits_start IS NOT NULL OR c.preview_start IS NOT NULL
    OR c.no_intro OR c.no_recap OR c.no_credits OR c.no_preview
  )
ORDER BY
  c.tmdb_id, c.media_type, c.season_number, c.episode_number,
  c.confidence DESC NULLS LAST, c.updated_at DESC NULLS LAST, c.id DESC
ON CONFLICT (tmdb_id, media_type, season_number, episode_number) DO NOTHING;
