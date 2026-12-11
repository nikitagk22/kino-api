-- recommendation_features.refreshed_at is never read; the trigger only writes
-- source_updated_at. Drop the unused column to reduce row width and churn.
ALTER TABLE recommendation_features DROP COLUMN IF EXISTS refreshed_at;
