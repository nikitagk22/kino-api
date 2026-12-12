-- Kinopoisk age rating is kept separately from the existing age_rating field:
-- sources use different scales, and the catalogue must not overwrite a
-- verified TMDB/RU rating with a conflicting provider value.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS kp_age_rating text;

COMMENT ON COLUMN items_minimal.kp_age_rating IS
  'Age rating from Kinopoisk (normalized to 0+/6+/12+/16+/18+).';
