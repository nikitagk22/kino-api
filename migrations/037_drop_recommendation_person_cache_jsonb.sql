-- Applied only after the application reads recommendation_person_cache.payload_ids.
ALTER TABLE recommendation_person_cache DROP COLUMN IF EXISTS payload;
ALTER TABLE recommendation_person_cache DROP COLUMN IF EXISTS hit_count;
ALTER TABLE recommendation_person_cache DROP COLUMN IF EXISTS last_accessed_at;
