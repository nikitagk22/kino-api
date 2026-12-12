-- 029_introdb_retry_and_updated_at.sql
-- Add introdb_updated_at to track when TheIntroDB was last checked for titles and episodes
ALTER TABLE items_minimal ADD COLUMN IF NOT EXISTS introdb_updated_at TIMESTAMPTZ DEFAULT NOW();
ALTER TABLE episodes ADD COLUMN IF NOT EXISTS introdb_updated_at TIMESTAMPTZ DEFAULT NOW();

-- Initialize existing 'not_found' records to 35 days ago so that older titles
-- immediately become eligible for monthly rolling re-checks
UPDATE items_minimal
SET introdb_updated_at = NOW() - INTERVAL '35 days'
WHERE introdb_status = 'not_found';

UPDATE episodes
SET introdb_updated_at = NOW() - INTERVAL '35 days'
WHERE introdb_status = 'not_found';

-- Partial indexes for fast periodic lookup and reset of expired 'not_found' titles
CREATE INDEX IF NOT EXISTS idx_items_intro_not_found_updated
  ON items_minimal (introdb_updated_at)
  WHERE introdb_status = 'not_found';

CREATE INDEX IF NOT EXISTS idx_episodes_intro_not_found_updated
  ON episodes (introdb_updated_at)
  WHERE introdb_status = 'not_found';
