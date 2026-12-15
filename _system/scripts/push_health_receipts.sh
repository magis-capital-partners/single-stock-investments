#!/usr/bin/env bash
# Build an isolated index from current main. Never stage the hydrated dashboard.
set -euo pipefail
paths=(_system/data/lane_receipts _system/data/repository_health_supervisor.json)
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
export GIT_INDEX_FILE="$RUNNER_TEMP/health-index"
prior=$(cat "$RUNNER_TEMP/health-parent" 2>/dev/null || git rev-parse HEAD)
for attempt in 1 2 3; do
  git fetch --no-tags --depth=1 --filter=blob:none origin main
  parent=$(git rev-parse FETCH_HEAD)
  if ! git diff --quiet "$prior" "$parent" -- "${paths[@]}"; then
    echo "::error::Supervisor receipts changed concurrently. Refusing an older checkpoint."
    exit 1
  fi
  git read-tree "$parent"
  git add --sparse -- "${paths[@]}"
  git diff --cached --quiet "$parent" && exit 0
  if git diff --cached --name-only "$parent" | grep -Ev '^_system/data/(lane_receipts/[a-z0-9_-]+|repository_health_supervisor)\.json$'; then
    echo "::error::Unexpected health receipt path."
    exit 1
  fi
  commit=$(git commit-tree "$(git write-tree)" -p "$parent" -m "chore(health): refresh workflow receipts and healer state")
  if git push origin "$commit:refs/heads/main"; then
    echo "$commit" > "$RUNNER_TEMP/health-parent"
    exit 0
  fi
  sleep $((attempt * 5))
done
exit 1
