-- Remove empty cut rows left by older provider writes. A cut with no markers
-- and no confirmed no_* flag carries no information and shadows real variants.
DELETE FROM skip_timestamp_cuts
WHERE intro_start IS NULL
  AND recap_start IS NULL
  AND credits_start IS NULL
  AND preview_start IS NULL
  AND NOT (no_intro OR no_recap OR no_credits OR no_preview);
