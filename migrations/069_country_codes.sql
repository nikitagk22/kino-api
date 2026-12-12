-- ISO 3166-1 alpha-2 production country codes from TMDB.  The column is
-- additive and nullable: legacy rows keep using countries_ru until the
-- targeted backfill has resolved their names.
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS country_codes text[];

COMMENT ON COLUMN items_minimal.country_codes IS
  'ISO 3166-1 alpha-2 production country codes; NULL means resolve from countries_ru.';
