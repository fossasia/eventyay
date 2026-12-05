#!/bin/sh
# Apply VIDEO_SERVER_TEST_MODE from .env.dev to local Janus, Coturn, and Jitsi.
# 1 starts them. 0 removes their containers, volumes, and images.
# Database, Redis, and app images are left in place.
# The dev Compose file runs this on `docker compose up`.

set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/../../.." && pwd)
ENV_FILE="$ROOT/.env.dev"
VIDEO_SERVICES="janus coturn jitsi-prosody jitsi-jicofo jitsi-jvb jitsi-web"

compose() {
  docker compose -f "$ROOT/docker-compose.yml" --project-directory "$ROOT" "$@"
}

MODE=0
if [ -f "$ENV_FILE" ]; then
  value=$(grep -E '^[[:space:]]*(export[[:space:]]+)?VIDEO_SERVER_TEST_MODE=' "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)
  value=$(printf '%s' "$value" | sed 's/[[:space:]]*#.*//; s/["'\'']//g; s/[[:space:]]//g')
  if [ -n "$value" ]; then
    MODE=$value
  fi
elif [ -n "${VIDEO_SERVER_TEST_MODE:-}" ]; then
  MODE=$VIDEO_SERVER_TEST_MODE
fi

if [ "$MODE" != "0" ] && [ "$MODE" != "1" ]; then
  echo "VIDEO_SERVER_TEST_MODE must be 0 or 1 (found: ${MODE})" >&2
  exit 1
fi

profile_only() {
  flag=$1
  core=$(mktemp)
  all=$(mktemp)
  compose config "$flag" | sort -u > "$core"
  compose --profile video config "$flag" | sort -u > "$all"
  comm -13 "$core" "$all"
  rm -f "$core" "$all"
}

if [ "$MODE" = "1" ]; then
  echo "VIDEO_SERVER_TEST_MODE=1 — adding local video test servers..."
  # shellcheck disable=SC2086
  compose --profile video up -d --no-build $VIDEO_SERVICES
  sync_flag="--enable"
else
  echo "VIDEO_SERVER_TEST_MODE=0 — removing local video test servers, volumes, and images..."
  # shellcheck disable=SC2086
  compose --profile video stop $VIDEO_SERVICES
  # shellcheck disable=SC2086
  compose --profile video rm -f $VIDEO_SERVICES

  project=$(awk '$1 == "name:" { print $2; exit }' "$ROOT/docker-compose.yml")
  vols=$(mktemp)
  images=$(mktemp)
  profile_only --volumes > "$vols"
  profile_only --images > "$images"

  while IFS= read -r vol; do
    [ -n "$vol" ] || continue
    docker volume rm "${project}_${vol}" 2>/dev/null || true
  done < "$vols"

  while IFS= read -r image; do
    [ -n "$image" ] || continue
    docker image rm "$image" || true
  done < "$images"

  rm -f "$vols" "$images"
  sync_flag="--disable"
fi

if compose ps --status running --services | grep -qx web; then
  compose exec -T web python manage.py sync_video_test_servers "$sync_flag" || true
else
  echo "eventyay-next-web is not running. Admin rows update the next time it starts."
fi

# The one-shot container exits successfully and would stay visible as stopped.
# A second container waits for that exit, deletes it, and removes itself.
if [ "${VIDEO_TEST_SYNC_SELF_REMOVE:-}" = "1" ]; then
  docker run --rm -d \
    -v /var/run/docker.sock:/var/run/docker.sock \
    docker:cli \
    sh -c 'while docker inspect -f "{{.State.Running}}" eventyay-video-test-sync 2>/dev/null | grep -q true; do sleep 0.5; done; docker rm -f eventyay-video-test-sync >/dev/null 2>&1 || true' \
    >/dev/null 2>&1 || true
fi
