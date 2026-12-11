-- Public list endpoints filter tmdb_status IN ('done','ignored'), while
-- recommendation endpoints filter tmdb_status='done'. An index predicate
-- IN ('done','ignored') is usable by both kinds of queries, so keep one
-- set of indexes instead of duplicating them.
DROP INDEX IF EXISTS idx_items_popularity_done;
DROP INDEX IF EXISTS idx_items_type_popularity_done;
DROP INDEX IF EXISTS idx_items_year_sort_done;
DROP INDEX IF EXISTS idx_items_updated_sort_done;
DROP INDEX IF EXISTS idx_items_changes_cursor;
DROP INDEX IF EXISTS idx_items_release_calendar;
DROP INDEX IF EXISTS idx_items_browse;
DROP INDEX IF EXISTS idx_items_genres_array;

CREATE INDEX IF NOT EXISTS idx_items_popularity_visible
  ON items_minimal (popularity DESC NULLS LAST, id)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_type_popularity_visible
  ON items_minimal (media_type, popularity DESC NULLS LAST, id)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_year_sort_visible
  ON items_minimal (year DESC NULLS LAST, id)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_updated_sort_visible
  ON items_minimal (updated_at DESC NULLS LAST, id)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_changes_cursor_visible
  ON items_minimal (updated_at, id, media_type)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_release_calendar_visible
  ON items_minimal (release_date, media_type, popularity DESC NULLS LAST, id)
  WHERE tmdb_status IN ('done','ignored') AND release_date IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_items_browse_visible
  ON items_minimal (media_type, year DESC, popularity DESC NULLS LAST)
  WHERE tmdb_status IN ('done','ignored');

CREATE INDEX IF NOT EXISTS idx_items_genres_array_visible
  ON items_minimal USING gin (string_to_array(replace(genres_ru, ', ', ','), ','))
  WHERE tmdb_status IN ('done','ignored') AND genres_ru IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_items_countries_array_visible
  ON items_minimal USING gin (string_to_array(replace(countries_ru, ', ', ','), ','))
  WHERE tmdb_status IN ('done','ignored') AND countries_ru IS NOT NULL;
