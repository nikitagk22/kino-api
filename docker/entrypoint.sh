#!/bin/sh
set -eu

if [ "${RUN_MIGRATIONS_ON_START:-true}" = "true" ]; then
  sql_count=$(find migrations -maxdepth 1 -type f -name '*.sql' 2>/dev/null | wc -l)
  if [ "$sql_count" -gt 0 ]; then
    echo "[entrypoint] applying $sql_count database migrations"
    node scripts/migrate.mjs
  else
    echo "[entrypoint] no migrations in the image; skipping"
  fi
fi

exec "$@"
