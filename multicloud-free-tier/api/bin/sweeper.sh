#!/usr/bin/env bash
# Hourly: flag every active resource past its 24h safety window for teardown.
# The worker then destroys them. Replaces Celery beat + sweep_expired_resources.
#
# Because this runs hourly, a resource lives 24-25h, not exactly 24 — well
# inside every provider's monthly free allowance.
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$here/pgenv.sh"

sweep_sql="
WITH expired AS (
    UPDATE resources
    SET status='destroying', claimed_at=NULL, updated_at=now()
    WHERE status='active'
      AND (
        (auto_destroy_at IS NOT NULL AND auto_destroy_at <= now())
        OR (expires_at IS NOT NULL AND expires_at <= now())
      )
    RETURNING 1
),
-- A live run is killed well inside worker.sh's 30-minute claim window, so a row
-- still 'provisioning' past it was left by a dead worker: surface it as an
-- error so the dashboard's Destroy button can clean up whatever was built.
orphaned AS (
    UPDATE resources
    SET status='error', claimed_at=NULL, updated_at=now(),
        error_message='worker died mid-provision; destroy to clean up'
    WHERE status='provisioning'
      AND claimed_at < now() - interval '30 minutes'
)
SELECT count(*) FROM expired;
"

echo "[sweeper] started"
while true; do
  n="$(psql -XqtAc "$sweep_sql" || echo '?')"
  echo "[sweeper] flagged ${n} expired resource(s) at $(date -u +%FT%TZ)"
  sleep 3600
done
