-- Kinopoisk stills are stored separately from posters/backdrops.
-- `kp_images` keeps the KP poster/cover/logo map; `kp_stills` is a standalone
-- array of frame images (`[{url, previewUrl}]`) and must never be mixed into
-- the poster/backdrop arrays.
ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS kp_stills jsonb NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS kp_stills_checked_at timestamptz;
