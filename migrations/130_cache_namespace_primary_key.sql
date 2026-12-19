-- Cache keys are unique per namespace, not globally.  Migration 117 added the
-- namespace-aware unique index for rolling deploys but kept the legacy
-- cache_key primary key; cache epochs (namespace@eN) legitimately reuse the
-- same cache_key in a new namespace, so promote the composite index to PK.
DO $$
DECLARE
  pk_columns integer;
BEGIN
  SELECT array_length(c.conkey, 1)
    INTO pk_columns
    FROM pg_constraint c
   WHERE c.conrelid = 'public.api_response_cache'::regclass
     AND c.contype = 'p'
   LIMIT 1;

  IF pk_columns IS NULL OR pk_columns = 1 THEN
    IF to_regclass('public.api_response_cache_namespace_key') IS NULL THEN
      EXECUTE 'CREATE UNIQUE INDEX api_response_cache_namespace_key
                 ON public.api_response_cache (namespace, cache_key)';
    END IF;
  END IF;

  IF pk_columns = 1 THEN
    ALTER TABLE public.api_response_cache DROP CONSTRAINT api_response_cache_pkey;
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'public.api_response_cache'::regclass AND contype = 'p'
  ) THEN
    ALTER TABLE public.api_response_cache
      ADD CONSTRAINT api_response_cache_pkey PRIMARY KEY USING INDEX api_response_cache_namespace_key;
  END IF;
END $$;
