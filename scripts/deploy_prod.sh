#!/usr/bin/env bash
set -Eeuo pipefail

REPO_DIR="${REPO_DIR:-/srv/freshbalance}"
REMOTE_NAME="${REMOTE_NAME:-origin}"
DEPLOY_BRANCH="${DEPLOY_BRANCH:-deploy/prod}"
LOCAL_BRANCH="${LOCAL_BRANCH:-deploy-prod}"
BASE_URL="${BASE_URL:-http://127.0.0.1:18120}"
SEED_DEMO_DATA_ON_DEPLOY="${SEED_DEMO_DATA_ON_DEPLOY:-0}"
SEED_DEMO_MONTHS="${SEED_DEMO_MONTHS:-3}"

COMPOSE_CMD=(
  docker compose
  -f docker-compose.yml
  -f docker-compose.prod.yml
)

REQUIRED_SERVICES=(
  postgres
  redis
  web
  nginx
  celery_worker
  celery_beat
)

log() {
  printf '[deploy] %s\n' "$*"
}

stack_running() {
  local running_services
  local service

  running_services="$("${COMPOSE_CMD[@]}" ps --services --status running 2>/dev/null || true)"

  for service in "${REQUIRED_SERVICES[@]}"; do
    if ! grep -qx "$service" <<<"$running_services"; then
      return 1
    fi
  done

  return 0
}

assert_code() {
  local path="$1"
  local expected="$2"
  local code=""
  local attempt

  for attempt in {1..12}; do
    code="$(
      curl \
        --silent \
        --show-error \
        --output /dev/null \
        --write-out '%{http_code}' \
        --max-time 15 \
        "${BASE_URL}${path}" 2>/dev/null || printf '000'
    )"

    if [[ "$code" == "$expected" ]]; then
      return 0
    fi

    sleep 2
  done

  log "Unexpected HTTP ${code} for ${path}, expected ${expected}"
  exit 1
}

run_preflight() {
  "${COMPOSE_CMD[@]}" exec -T web python manage.py preflight_release --skip-deploy-check
}

maybe_seed_demo_data() {
  if [[ "${SEED_DEMO_DATA_ON_DEPLOY}" != "1" ]]; then
    return 0
  fi

  log "Refreshing demo dataset for ${SEED_DEMO_MONTHS} months"
  "${COMPOSE_CMD[@]}" exec -T web python manage.py seed_demo_data --reset --months "${SEED_DEMO_MONTHS}"
}

cd "$REPO_DIR"

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  log "Directory ${REPO_DIR} is not a git repository"
  exit 1
fi

log "Fetching ${REMOTE_NAME}/${DEPLOY_BRANCH}"
git fetch --prune "$REMOTE_NAME" "$DEPLOY_BRANCH"

target_sha="$(git rev-parse FETCH_HEAD)"
current_sha="$(git rev-parse HEAD 2>/dev/null || printf 'missing')"

if git show-ref --verify --quiet "refs/heads/${LOCAL_BRANCH}"; then
  git checkout "$LOCAL_BRANCH"
else
  git checkout -B "$LOCAL_BRANCH" FETCH_HEAD
fi

if [[ "$current_sha" == "$target_sha" ]]; then
  log "Already deployed at ${target_sha}"
  if stack_running; then
    log "Runtime is already healthy enough to reuse containers"
  else
    log "Starting missing containers"
    "${COMPOSE_CMD[@]}" up -d --remove-orphans
  fi
  run_preflight
  assert_code "/" "200"
  assert_code "/health/" "200"
  assert_code "/ready/" "200"
  assert_code "/staff/login/" "200"
  assert_code "/backoffice/" "302"
  assert_code "/this-route-does-not-exist" "404"
  log "Runtime check completed"
  exit 0
fi

log "Deploying ${target_sha}"
git reset --hard "$target_sha"
git clean -fdx -e .env -e media/

"${COMPOSE_CMD[@]}" up -d --build --remove-orphans
run_preflight
maybe_seed_demo_data

assert_code "/" "200"
assert_code "/health/" "200"
assert_code "/ready/" "200"
assert_code "/staff/login/" "200"
assert_code "/backoffice/" "302"
assert_code "/this-route-does-not-exist" "404"

log "Deploy completed"

