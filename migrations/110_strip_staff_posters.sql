-- Staff poster URLs are fully derivable from staffId:
-- https://st.kp.yandex.net/images/actor_iphone/iphone360_{staffId}.jpg
-- Drop the duplicated URL from stored JSON; the API rebuilds it on read.

UPDATE title_kp_rich
SET staff = (
  SELECT COALESCE(
    jsonb_agg(entry.value - 'posterUrl' ORDER BY entry.ordinality),
    '[]'::jsonb
  )
  FROM jsonb_array_elements(staff) WITH ORDINALITY AS entry(value, ordinality)
)
WHERE staff IS NOT NULL
  AND jsonb_array_length(staff) > 0;
