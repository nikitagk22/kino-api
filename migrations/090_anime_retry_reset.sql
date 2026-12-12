-- Rows that failed the first Shikimori/MAL lookup used to get
-- anime_lookup_next_at = NULL and never returned to the queue.  Re-open them
-- once with a fresh 14-day lookup window; after that the updater retries
-- failed sources every 30 days instead of closing them forever.

UPDATE items_minimal
SET anime_lookup_started_at = COALESCE(anime_lookup_started_at, NOW()),
    anime_lookup_expires_at = CASE
      WHEN anime_lookup_expires_at IS NULL OR anime_lookup_expires_at <= NOW()
        THEN NOW() + INTERVAL '14 days'
      ELSE anime_lookup_expires_at
    END,
    anime_lookup_next_at = NOW()
WHERE (
        shikimori_status IN ('failed', 'pending')
        OR myanimelist_status IN ('failed', 'pending')
      )
  AND anime_lookup_next_at IS NULL;
