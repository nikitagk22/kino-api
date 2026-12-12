-- last_seen_at is updated on every API request. Keeping an index on it forces
-- non-HOT updates for the hot rate-limit row. Admin sorting and the nightly
-- cleanup can use a sequential scan on this small table instead.
DROP INDEX IF EXISTS ip_rate_limits_last_seen;
