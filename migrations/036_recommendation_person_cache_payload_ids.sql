-- Pack recommendation person cache payload into int4[]:
-- positive id = movie, negative id = tv. The old jsonb column is kept
-- until the application reading payload_ids is rolled out, then 037 drops it.
ALTER TABLE recommendation_person_cache
  ADD COLUMN IF NOT EXISTS payload_ids INTEGER[] NOT NULL DEFAULT '{}';

-- Old application replicas still write payload, new replicas write only
-- payload_ids, so payload must be nullable during the rolling deploy.
ALTER TABLE recommendation_person_cache ALTER COLUMN payload DROP NOT NULL;

UPDATE recommendation_person_cache
SET payload_ids = COALESCE((
  SELECT array_agg(
    CASE COALESCE(item->>'type', 'movie')
      WHEN 'tv' THEN -((item->>'id')::integer)
      ELSE (item->>'id')::integer
    END
    ORDER BY ord
  )
  FROM jsonb_array_elements(payload) WITH ORDINALITY AS x(item, ord)
  WHERE item ? 'id'
), '{}')
WHERE jsonb_typeof(payload) = 'array';
