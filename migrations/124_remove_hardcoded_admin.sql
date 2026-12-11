-- Remove legacy hardcoded admin grants.
--
-- Admin access is environment-only now:
--   * ADMIN_TELEGRAM_IDS / ADMIN_USERNAMES.
--
-- users.is_admin is kept only as historical data; the application does not
-- read it for authorization.  Clear every legacy flag so no installation
-- keeps an administrator that is not listed in the environment.

UPDATE users
SET is_admin = FALSE
WHERE COALESCE(is_admin, FALSE);
