#!/usr/bin/env bash
# Publish a validated snapshot to the data branch without force-pushing.
set -euo pipefail

DB_PATH="${1:?usage: publish_snapshot.sh <db> <snapshot> <worktree> <commit-message>}"
SNAPSHOT_PATH="${2:?}"
WORKTREE_PATH="${3:?}"
COMMIT_MESSAGE="${4:?}"
OUTPUT_FILE="${GITHUB_OUTPUT:-/dev/null}"

mkdir -p "$(dirname "$SNAPSHOT_PATH")"

python - "$DB_PATH" "$SNAPSHOT_PATH" <<'PY'
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, ".github/scripts")
from validate_db import validate  # noqa: E402
from api_sentinel.db import create_consistent_snapshot  # noqa: E402

source = Path(sys.argv[1])
snapshot = Path(sys.argv[2])
create_consistent_snapshot(source, snapshot)
validate(snapshot)
PY

git worktree remove --force "$WORKTREE_PATH" >/dev/null 2>&1 || true
rm -rf "$WORKTREE_PATH"

set +e
REMOTE_REFS="$(git ls-remote --heads origin data)"
LS_RC=$?
set -e
if [ "$LS_RC" -ne 0 ]; then
  echo "::error::Unable to query the remote data branch; refusing to publish."
  exit 1
fi

BRANCH_EXISTS=0
BASE_SHA=""
if [ -n "$REMOTE_REFS" ]; then
  BRANCH_EXISTS=1
  git fetch --depth=1 origin data
  git worktree add --detach "$WORKTREE_PATH" origin/data
  BASE_SHA="$(git -C "$WORKTREE_PATH" rev-parse HEAD)"
else
  git worktree add --detach "$WORKTREE_PATH"
  git -C "$WORKTREE_PATH" checkout --orphan data
  git -C "$WORKTREE_PATH" rm -rf . >/dev/null 2>&1 || true
fi

cp "$SNAPSHOT_PATH" "$WORKTREE_PATH/sentinel.db"

git -C "$WORKTREE_PATH" config user.name "github-actions[bot]"
git -C "$WORKTREE_PATH" config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git -C "$WORKTREE_PATH" add sentinel.db

if git -C "$WORKTREE_PATH" diff --cached --quiet; then
  echo "No snapshot changes to publish."
  echo "published=false" >> "$OUTPUT_FILE"
  exit 0
fi

git -C "$WORKTREE_PATH" commit -m "$COMMIT_MESSAGE"

if [ "$BRANCH_EXISTS" -eq 1 ]; then
  git fetch --depth=1 origin data
  REMOTE_SHA="$(git rev-parse origin/data)"
  if [ "$REMOTE_SHA" != "$BASE_SHA" ]; then
    echo "::error::The data branch advanced during this run; refusing to overwrite new history."
    exit 1
  fi
fi

git -C "$WORKTREE_PATH" push origin HEAD:data
echo "published=true" >> "$OUTPUT_FILE"
