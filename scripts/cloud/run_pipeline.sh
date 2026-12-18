#!/usr/bin/env bash
# Runs on the persistent InstaBox cloud machine, dispatched by GitHub Actions.
# Syncs the repo, runs the Shorts pipeline, pushes state + dashboard to GitHub.
#
# Installed at /data/shorts/run_pipeline.sh (see README section 4.7).
#
# Modes:
#   run_pipeline.sh --start [args...]   start a detached run, return immediately
#   run_pipeline.sh --status            print STATE=... on stderr and the run log on stdout
#   run_pipeline.sh --worker [args...]  internal: do one run synchronously
#   run_pipeline.sh [args...]           run synchronously in the foreground
set -uo pipefail

REPO=/data/shorts/repo
VENV=/data/shorts/venv
SECRETS=/data/shorts/secrets.env
STATE=/data/shorts/run_state
LOCK=/data/shorts/run.lock
BRANCH=main
DENO_BIN=/data/home/.deno/bin

mkdir -p "$STATE" 2>/dev/null || true

case "${1:-}" in
  --start)
    shift
    if [ -f "$STATE/exit" ]; then
      rm -f "$STATE/exit"
    fi
    if ! flock -n "$LOCK" true 2>/dev/null; then
      echo "BUSY: pipeline already running"
      exit 9
    fi
    rm -f "$STATE/pid"
    : > "$STATE/run.log"
    nohup setsid bash "$0" --worker "$@" >> "$STATE/run.log" 2>&1 < /dev/null &
    newpid=$!
    echo "$newpid" > "$STATE/pid"
    echo "STARTED pid=$newpid"
    exit 0
    ;;
  --status)
    if [ -f "$STATE/exit" ]; then
      code=$(cat "$STATE/exit" 2>/dev/null || echo 1)
      echo "STATE=DONE EXIT=$code" >&2
    elif [ -f "$STATE/pid" ] && kill -0 "$(cat "$STATE/pid" 2>/dev/null)" 2>/dev/null; then
      echo "STATE=RUNNING" >&2
    else
      echo "STATE=UNKNOWN" >&2
    fi
    cat "$STATE/run.log" 2>/dev/null || true
    exit 0
    ;;
  --worker)
    shift
    ;;
esac

# ---------------- worker (synchronous) ----------------
DRY_RUN=0
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
  esac
  ARGS+=("$arg")
done

final_exit() {
  local code=$?
  mkdir -p "$STATE" 2>/dev/null || true
  echo "$code" > "$STATE/exit" 2>/dev/null || true
  exit "$code"
}
trap final_exit EXIT

if [ -r "$SECRETS" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$SECRETS"
  set +a
fi
export PATH="$DENO_BIN:$VENV/bin:$PATH"
export YT_COOKIES_FROM_BROWSER="${YT_COOKIES_FROM_BROWSER:-chromium}"
export PYTHONIOENCODING=utf-8
export GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -i /data/home/.ssh/shorts_deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new}"

cd "$REPO" || { echo "repo dir missing"; exit 1; }

exec 9>"$LOCK"
if ! flock -w 900 9; then
  echo "another pipeline run still holds the lock; giving up"
  exit 1
fi

# Instagram cross-posts briefly publish port 8791 with instabox-port; a worker
# killed mid-upload can leave the publication behind. We hold the run lock, so
# clearing it here is safe and keeps the port closed while idle.
if command -v instabox-port >/dev/null 2>&1; then
  instabox-port unpublish 8791 >/dev/null 2>&1 || true
fi

echo "== cloud run $(date -u +%Y-%m-%dT%H:%M:%SZ) =="
echo "== args: ${ARGS[*]:-} =="
# Keep the 20 GiB disk tidy: old cached media and rendered outputs.
find "$REPO/cache/clips" -type f -mtime +10 -delete 2>/dev/null || true
find "$REPO/output" -type f -mtime +45 -delete 2>/dev/null || true
find "$REPO/output" -type d -empty -delete 2>/dev/null || true

if ! git fetch origin "$BRANCH" --quiet; then
  echo "!! git fetch from origin failed" >&2
  exit 1
fi
git reset --hard "origin/$BRANCH" --quiet
echo "== repo at $(git rev-parse --short HEAD) (sync ok) =="

echo "== python -m shorts_auto run ${ARGS[*]:-} =="
"$VENV/bin/python" -m shorts_auto run "${ARGS[@]}"
rc=$?

if [ "$DRY_RUN" = "0" ]; then
  git add -A state docs
  if git diff --cached --quiet; then
    echo "== no state changes to commit =="
  else
    git commit -q -m "chore(state): update state and dashboard [skip ci]"
    pushed=0
    for attempt in 1 2 3; do
      if ! git fetch origin "$BRANCH" --quiet; then
        echo "push attempt $attempt: fetch failed"
      elif git rebase "origin/$BRANCH" --quiet; then
        if git push origin "HEAD:$BRANCH" --quiet; then
          pushed=1
          break
        fi
        echo "push attempt $attempt: push failed"
      else
        echo "push attempt $attempt: rebase failed"
        git rebase --abort 2>/dev/null || true
      fi
      sleep 5
    done
    if [ "$pushed" = "0" ]; then
      echo "!! state commit could not be pushed; left on the machine" >&2
      [ "$rc" = "0" ] && rc=1
      exit "$rc"
    fi
    echo "== pushed state + dashboard $(git rev-parse --short HEAD) =="
  fi
fi
exit "$rc"
