-- Refresh dubbing options from Alloha cards. The Alloha catalog already
-- returns translations, so the weekly import can keep voiceovers current
-- without an extra provider request.

ALTER TABLE items_minimal
  ADD COLUMN IF NOT EXISTS alloha_voiceovers_checked_at timestamptz;

COMMENT ON COLUMN items_minimal.alloha_voiceovers_checked_at IS
  'When voiceovers were last replaced from the Alloha translations list.';
