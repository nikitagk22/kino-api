-- P0: shared provider quota accounting.
--
-- TheIntroDB allows 30 requests / 10 seconds and 5,000 per day per caller.
-- Several processes talk to it (API, introdb_worker, daily_updater), so the
-- token bucket and the daily counters must live in Postgres, not in a process.

-- TIDB daily usage resets at UTC midnight (x-usagelimit-reset is 0 for the
-- daily bucket), so the day key is intentionally UTC.
CREATE TABLE IF NOT EXISTS provider_usage (
  provider TEXT NOT NULL,
  day DATE NOT NULL DEFAULT ((NOW() AT TIME ZONE 'UTC')::date),
  requests INTEGER NOT NULL DEFAULT 0,
  background_requests INTEGER NOT NULL DEFAULT 0,
  remaining INTEGER,
  request_limit INTEGER,
  reset_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (provider, day)
);

CREATE INDEX IF NOT EXISTS idx_provider_usage_day ON provider_usage (day);

-- Per-episode cap (`x-usagelimit-specificmedia-*`). Movies use 0/0.
CREATE TABLE IF NOT EXISTS provider_usage_media (
  provider TEXT NOT NULL,
  tmdb_id INTEGER NOT NULL,
  season_number INTEGER NOT NULL DEFAULT 0,
  episode_number INTEGER NOT NULL DEFAULT 0,
  day DATE NOT NULL DEFAULT ((NOW() AT TIME ZONE 'UTC')::date),
  requests INTEGER NOT NULL DEFAULT 0,
  remaining INTEGER,
  request_limit INTEGER,
  reset_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (provider, tmdb_id, season_number, episode_number, day)
);

CREATE TABLE IF NOT EXISTS provider_token_buckets (
  provider TEXT PRIMARY KEY,
  tokens DOUBLE PRECISION NOT NULL,
  capacity INTEGER NOT NULL,
  refill_per_sec DOUBLE PRECISION NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Shared key cooldowns. Keys are stored as SHA-256 hashes, never in plaintext.
CREATE TABLE IF NOT EXISTS provider_key_state (
  provider TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  cooldown_until TIMESTAMPTZ,
  last_status TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (provider, key_hash)
);

CREATE INDEX IF NOT EXISTS idx_provider_key_state_cooldown
  ON provider_key_state (provider, cooldown_until);

-- Returns 0 when a token was taken, otherwise the number of seconds to wait.
CREATE OR REPLACE FUNCTION acquire_provider_token(
  p_provider TEXT,
  p_capacity INTEGER,
  p_refill_per_sec DOUBLE PRECISION
) RETURNS DOUBLE PRECISION
LANGUAGE plpgsql AS $$
DECLARE
  v_tokens DOUBLE PRECISION;
  v_updated TIMESTAMPTZ;
  v_now TIMESTAMPTZ;
BEGIN
  IF p_capacity IS NULL OR p_capacity <= 0 OR p_refill_per_sec IS NULL OR p_refill_per_sec <= 0 THEN
    RETURN 0;
  END IF;

  INSERT INTO provider_token_buckets (provider, tokens, capacity, refill_per_sec, updated_at)
  VALUES (p_provider, p_capacity, p_capacity, p_refill_per_sec, clock_timestamp())
  ON CONFLICT (provider) DO NOTHING;

  SELECT tokens, updated_at INTO v_tokens, v_updated
  FROM provider_token_buckets
  WHERE provider = p_provider
  FOR UPDATE;

  v_now := clock_timestamp();
  v_tokens := LEAST(
    p_capacity::double precision,
    v_tokens + GREATEST(0, EXTRACT(EPOCH FROM (v_now - v_updated))) * p_refill_per_sec
  );

  IF v_tokens >= 1 THEN
    UPDATE provider_token_buckets
    SET tokens = v_tokens - 1,
        capacity = p_capacity,
        refill_per_sec = p_refill_per_sec,
        updated_at = v_now
    WHERE provider = p_provider;
    RETURN 0;
  END IF;

  UPDATE provider_token_buckets
  SET tokens = v_tokens,
      capacity = p_capacity,
      refill_per_sec = p_refill_per_sec,
      updated_at = v_now
  WHERE provider = p_provider;

  RETURN (1 - v_tokens) / p_refill_per_sec;
END;
$$;

-- Reserves one HTTP request against the provider's daily budget.
-- Returns 'ok', 'exhausted' or 'background_exhausted'.
CREATE OR REPLACE FUNCTION reserve_provider_request(
  p_provider TEXT,
  p_background BOOLEAN,
  p_daily_limit INTEGER DEFAULT NULL,
  p_background_limit INTEGER DEFAULT NULL
) RETURNS TEXT
LANGUAGE plpgsql AS $$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
  v_row provider_usage%ROWTYPE;
  v_limit INTEGER;
  v_floor INTEGER;
  v_stop INTEGER;
BEGIN
  INSERT INTO provider_usage (provider, day, requests, background_requests, request_limit)
  VALUES (p_provider, v_day, 0, 0, p_daily_limit)
  ON CONFLICT (provider, day) DO NOTHING;

  SELECT * INTO v_row
  FROM provider_usage
  WHERE provider = p_provider AND day = v_day
  FOR UPDATE;

  v_limit := COALESCE(v_row.request_limit, p_daily_limit);
  v_floor := CASE WHEN p_background THEN 0.10 ELSE 0.05 END;

  IF v_limit IS NOT NULL AND v_limit > 0 THEN
    IF v_row.remaining IS NOT NULL AND v_row.remaining <= CEIL(v_limit * v_floor)::int THEN
      RETURN CASE WHEN p_background THEN 'background_exhausted' ELSE 'exhausted' END;
    END IF;

    v_stop := FLOOR(v_limit * (CASE WHEN p_background THEN 0.90 ELSE 0.95 END))::int;
    IF v_row.requests >= v_stop THEN
      RETURN CASE WHEN p_background THEN 'background_exhausted' ELSE 'exhausted' END;
    END IF;
  END IF;

  IF p_background AND p_background_limit IS NOT NULL AND v_row.background_requests >= p_background_limit THEN
    RETURN 'background_exhausted';
  END IF;

  UPDATE provider_usage
  SET requests = requests + 1,
      background_requests = background_requests + CASE WHEN p_background THEN 1 ELSE 0 END,
      request_limit = COALESCE(request_limit, p_daily_limit),
      updated_at = NOW()
  WHERE provider = p_provider AND day = v_day;

  RETURN 'ok';
END;
$$;

-- Records the authoritative remaining/limit/reset values from response headers.
CREATE OR REPLACE FUNCTION record_provider_response(
  p_provider TEXT,
  p_remaining INTEGER,
  p_limit INTEGER,
  p_reset_at TIMESTAMPTZ
) RETURNS VOID
LANGUAGE plpgsql AS $$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
BEGIN
  INSERT INTO provider_usage (provider, day, requests, remaining, request_limit, reset_at, updated_at)
  VALUES (p_provider, v_day, 0, p_remaining, p_limit, p_reset_at, NOW())
  ON CONFLICT (provider, day) DO UPDATE SET
    remaining = COALESCE(EXCLUDED.remaining, provider_usage.remaining),
    request_limit = COALESCE(EXCLUDED.request_limit, provider_usage.request_limit),
    reset_at = COALESCE(EXCLUDED.reset_at, provider_usage.reset_at),
    requests = CASE
      WHEN EXCLUDED.remaining IS NOT NULL AND EXCLUDED.request_limit IS NOT NULL
      THEN GREATEST(provider_usage.requests, GREATEST(0, EXCLUDED.request_limit - EXCLUDED.remaining))
      ELSE provider_usage.requests
    END,
    updated_at = NOW();
END;
$$;

CREATE OR REPLACE FUNCTION record_provider_media_response(
  p_provider TEXT,
  p_tmdb_id INTEGER,
  p_season INTEGER,
  p_episode INTEGER,
  p_remaining INTEGER,
  p_limit INTEGER,
  p_reset_at TIMESTAMPTZ
) RETURNS VOID
LANGUAGE plpgsql AS $$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
  v_season INTEGER := COALESCE(p_season, 0);
  v_episode INTEGER := COALESCE(p_episode, 0);
BEGIN
  INSERT INTO provider_usage_media (
    provider, tmdb_id, season_number, episode_number, day,
    requests, remaining, request_limit, reset_at, updated_at
  )
  VALUES (
    p_provider, p_tmdb_id, v_season, v_episode, v_day,
    1, p_remaining, p_limit, p_reset_at, NOW()
  )
  ON CONFLICT (provider, tmdb_id, season_number, episode_number, day) DO UPDATE SET
    requests = CASE
      WHEN EXCLUDED.remaining IS NOT NULL AND EXCLUDED.request_limit IS NOT NULL
      THEN GREATEST(provider_usage_media.requests, GREATEST(0, EXCLUDED.request_limit - EXCLUDED.remaining))
      ELSE provider_usage_media.requests + 1
    END,
    remaining = COALESCE(EXCLUDED.remaining, provider_usage_media.remaining),
    request_limit = COALESCE(EXCLUDED.request_limit, provider_usage_media.request_limit),
    reset_at = COALESCE(EXCLUDED.reset_at, provider_usage_media.reset_at),
    updated_at = NOW();
END;
$$;
