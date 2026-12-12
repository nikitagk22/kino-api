-- Single source of truth for the derived is_fully_scanned flag.
--
-- IntroDB is intentionally not part of the expression: its worker is optional
-- and disabled, so a pending IntroDB status must not keep the whole catalog
-- permanently incomplete.  All other provider statuses must be terminal.

CREATE OR REPLACE FUNCTION compute_is_fully_scanned(
  p_tmdb_status text,
  p_metadata_status text,
  p_metadata_checked_at timestamptz,
  p_apbugall_status text,
  p_kp_status text,
  p_shikimori_status text,
  p_myanimelist_status text
) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT
    COALESCE(p_tmdb_status IN ('done', 'ignored'), false)
    AND COALESCE(p_metadata_status IN ('ok', 'fallback'), false)
    AND p_metadata_checked_at IS NOT NULL
    AND COALESCE(p_apbugall_status IN ('done', 'not_found', 'ignored'), false)
    AND COALESCE(p_kp_status IN ('done', 'not_found', 'ignored'), false)
    AND COALESCE(p_shikimori_status IN ('done', 'ignored'), false)
    AND COALESCE(p_myanimelist_status IN ('done', 'ignored'), false);
$$;

CREATE OR REPLACE FUNCTION set_is_fully_scanned() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.is_fully_scanned := compute_is_fully_scanned(
    NEW.tmdb_status,
    NEW.metadata_status,
    NEW.metadata_checked_at,
    NEW.apbugall_status,
    NEW.kp_status,
    NEW.shikimori_status,
    NEW.myanimelist_status
  );
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_set_is_fully_scanned ON items_minimal;
CREATE TRIGGER trg_set_is_fully_scanned
BEFORE INSERT OR UPDATE OF
  tmdb_status, metadata_status, metadata_checked_at,
  apbugall_status, kp_status, shikimori_status, myanimelist_status
ON items_minimal
FOR EACH ROW EXECUTE FUNCTION set_is_fully_scanned();

COMMENT ON COLUMN items_minimal.is_fully_scanned IS
  'Computed from terminal provider statuses and metadata_checked_at; IntroDB is optional and excluded.';
