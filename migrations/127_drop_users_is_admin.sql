-- Admin rights are environment-only.  The legacy users.is_admin flag was
-- already ignored by the application; remove it from the schema so it cannot
-- be mistaken for an authorization source.
ALTER TABLE users DROP COLUMN IF EXISTS is_admin;
