-- An empty imdb_id is not a missing id and bypasses the partial unique index;
-- a non-positive kp_id is never a valid Kinopoisk id.  Keep both out at the
-- database level.
UPDATE items_minimal SET imdb_id = NULL WHERE imdb_id = '';

ALTER TABLE items_minimal
  ADD CONSTRAINT chk_imdb_id_format
  CHECK (imdb_id IS NULL OR imdb_id ~ '^tt[0-9]{5,12}$') NOT VALID;

ALTER TABLE items_minimal
  ADD CONSTRAINT chk_kp_id_positive
  CHECK (kp_id IS NULL OR kp_id > 0) NOT VALID;
