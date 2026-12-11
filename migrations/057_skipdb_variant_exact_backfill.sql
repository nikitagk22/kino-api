-- Older SkipDB cuts stored exactness only at the cut level.  Copy that flag
-- into every variant that does not carry its own `exact` value so the
-- per-segment merge no longer needs the legacy fallback for these rows.
-- Variants that already have `exact` keep their value; empty arrays are
-- skipped because jsonb_agg() would turn them into NULL.

UPDATE skip_timestamp_cuts AS c
SET variants = (
  SELECT jsonb_agg(
           CASE WHEN v ? 'exact' THEN v ELSE v || jsonb_build_object('exact', c.exact) END
           ORDER BY ord
         )
  FROM jsonb_array_elements(c.variants) WITH ORDINALITY AS t(v, ord)
)
WHERE c.provider = 'skipdb'
  AND c.exact IS NOT NULL
  AND jsonb_array_length(c.variants) > 0
  AND EXISTS (
    SELECT 1
    FROM jsonb_array_elements(c.variants) AS v
    WHERE NOT (v ? 'exact')
  );
