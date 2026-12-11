-- Remove indexes that the current workload never used.
--
-- The people-prefix indexes were not chosen by the search query (it combines
-- name_ru/name_en with OR and orders by both names); the full-scan and OMDb
-- status indexes have no reader.  Recreate them if those access paths return.
DROP INDEX IF EXISTS idx_cast_crew_name_en_prefix;
DROP INDEX IF EXISTS idx_cast_crew_name_ru_prefix;
DROP INDEX IF EXISTS idx_items_fully_scanned;
DROP INDEX IF EXISTS idx_items_minimal_omdb_status;
