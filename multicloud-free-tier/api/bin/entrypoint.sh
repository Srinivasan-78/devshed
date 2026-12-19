#!/usr/bin/env bash
# Web service entrypoint: wait for Postgres, apply the idempotent schema, then
# exec the given command (gunicorn; `flask run --reload` under docker-compose.dev.yml).
set -euo pipefail

: "${SECRET_KEY:?}" "${FERNET_KEY:?}"
if [ "$SECRET_KEY" = "change-me-to-a-long-random-string" ]; then
  echo "[entrypoint] ERROR: SECRET_KEY must not be the example placeholder" >&2
  exit 1
fi

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$here/pgenv.sh"

echo "[entrypoint] waiting for $PGHOST:$PGPORT/$PGDATABASE"
until psql -tAc 'SELECT 1' >/dev/null 2>&1; do
  sleep 1
done

echo "[entrypoint] applying schema (idempotent)"
psql -v ON_ERROR_STOP=1 -f "$here/../db/schema.sql"

echo "[entrypoint] exec: $*"
exec "$@"
