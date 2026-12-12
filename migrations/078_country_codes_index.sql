-- ISO country filters use ``country_codes @> ARRAY['US']``.  Without a GIN
-- index this becomes a full catalog scan once the backfill fills the column.
CREATE INDEX IF NOT EXISTS idx_items_country_codes_gin
  ON items_minimal USING gin (country_codes)
  WHERE country_codes IS NOT NULL;
