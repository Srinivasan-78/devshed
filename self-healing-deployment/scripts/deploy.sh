#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# Configuration with sensible defaults
APP_NAME="${APP_NAME:-demo-service}"
IMAGE_NAME="${IMAGE_NAME:-demo-service}"
TARGET_VERSION="${TARGET_VERSION:-${1:-v1}}"
FORCE_FAIL="${FORCE_FAIL:-false}"
HOST_PORT="${HOST_PORT:-8080}"
CONTAINER_PORT="${CONTAINER_PORT:-8080}"
HEALTH_ENDPOINT="${HEALTH_ENDPOINT:-/health}"
[[ "$HEALTH_ENDPOINT" == /* ]] || HEALTH_ENDPOINT="/$HEALTH_ENDPOINT"
LOG_PATH="${LOG_PATH:-$ROOT_DIR/deployment_log/deployments.json}"

restore_previous_container() {
  local failure_reason="$1"
  docker rm -f "$APP_NAME-active" 2>/dev/null || true
  if docker ps -aq --filter "name=^/${APP_NAME}-previous$" | grep -q .; then
    if docker rename "$APP_NAME-previous" "$APP_NAME-active" && docker start "$APP_NAME-active" >/dev/null; then
      python3 "$ROOT_DIR/scripts/log_event.py" --status rollback --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "$failure_reason" || true
      echo "Rollback restored successfully."
    else
      echo "Rollback failed while restoring $APP_NAME-previous!" >&2
      python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "${failure_reason}; rollback_restore_failed" || true
    fi
  else
    python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "${failure_reason}; no last-known-good" || true
    echo "No last-known-good container to restore."
  fi
}

# Any docker command that aborts the script (set -e) still leaves a log entry.
trap 'python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "script_error: $BASH_COMMAND"' ERR

echo "=== Deploying $APP_NAME:$TARGET_VERSION ==="

# 1. Build new image
if ! docker build -t "$IMAGE_NAME:$TARGET_VERSION" "$ROOT_DIR/app"; then
  echo "Image build failed. Current deployment left untouched."
  python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "docker_build_failed" || true
  exit 1
fi

# 2. Demote current active container to previous slot
docker rm -f "$APP_NAME-previous" 2>/dev/null || true
if docker ps -aq --filter "name=^/${APP_NAME}-active$" | grep -q .; then
  echo "Demoting current active container to previous..."
  if ! docker stop "$APP_NAME-active" >/dev/null; then
    echo "Failed to stop active container." >&2
    python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "demote_stop_failed" || true
    exit 1
  fi
  if ! docker rename "$APP_NAME-active" "$APP_NAME-previous"; then
    echo "Failed to rename active container to previous; restarting active container..." >&2
    docker start "$APP_NAME-active" >/dev/null || true
    python3 "$ROOT_DIR/scripts/log_event.py" --status failed --version "$TARGET_VERSION" --log-path "$LOG_PATH" --reason "demote_rename_failed" || true
    exit 1
  fi
fi

# 3. Run new container
echo "Starting new container on port $HOST_PORT..."
if ! docker run -d --name "$APP_NAME-active" -p "$HOST_PORT:$CONTAINER_PORT" \
  -e "APP_VERSION=$TARGET_VERSION" -e "FORCE_FAIL=$FORCE_FAIL" \
  -e "STARTUP_DELAY=${STARTUP_DELAY:-0}" \
  "$IMAGE_NAME:$TARGET_VERSION" >/dev/null; then
  echo "Container start failed! Restoring previous version..."
  restore_previous_container "container_start_failed"
  exit 1
fi

# 4. Health check validation gate
echo "Validating health check at http://localhost:$HOST_PORT$HEALTH_ENDPOINT..."
if python3 "$ROOT_DIR/healthcheck/validate.py" \
  --url "http://localhost:$HOST_PORT$HEALTH_ENDPOINT" \
  --retries 5 --delay 2 --timeout 3 --backoff 1.5 --max-response-ms 1500; then
  echo "Health check succeeded. Discarding previous container."
  docker rm -f "$APP_NAME-previous" 2>/dev/null || true
  python3 "$ROOT_DIR/scripts/log_event.py" --status success --version "$TARGET_VERSION" --log-path "$LOG_PATH"
  echo "=== Deployment succeeded: $TARGET_VERSION ==="
else
  echo "Health check failed! Rolling back to last-known-good..."
  restore_previous_container "health_check_failed"
  exit 1
fi
