#!/usr/bin/env bash
# Sync static resources under data/ to the server.
#
# Why not sync data/ wholesale: it also holds runtime data (workspaces/,
# published/, ppt-output/ ...) owned by the server. Overwriting those from
# local would destroy user artifacts.
#
# Background (2026-12-08): the server was missing design-themes /
# design-systems / icons, so PPT SVGs referencing fill='var(--bg)' resolved to
# black and every slide rendered as an empty black box. These are BUILD-TIME
# resources, not user data, and must ship with the code.
#
# Usage:
#   bash deploy/sync-data-resources.sh            # sync everything
#   bash deploy/sync-data-resources.sh icons      # sync selected entries
set -euo pipefail

HOST="${DEPLOY_HOST:-root@8.140.238.226}"
REMOTE_DIR="${DEPLOY_DIR:-/opt/agenticos}"

# Static resources read by the app at runtime (never mutated by it).
RESOURCES=(
  design-themes
  design-systems
  icons
  skills
  layouts
  website-templates
  charts
)

if [ "$#" -gt 0 ]; then
  RESOURCES=("$@")
fi

echo "target: $HOST:$REMOTE_DIR/data/"
for name in "${RESOURCES[@]}"; do
  src="data/$name"
  if [ ! -d "$src" ]; then
    echo "  skip $name (not found locally)"
    continue
  fi
  size=$(du -sh "$src" | cut -f1)
  count=$(find "$src" -type f | wc -l | tr -d ' ')
  echo "  sync $name ($size / $count files) ..."
  # macOS BSD tar creates ._* AppleDouble files unless COPYFILE_DISABLE is set;
  # those once broke alembic with "null bytes" and doubled remote file counts.
  COPYFILE_DISABLE=1 tar -czf - --no-xattrs --exclude='._*' --exclude='.DS_Store' "$src" 2>/dev/null \
    | ssh -o BatchMode=yes "$HOST" "tar -xzf - -C $REMOTE_DIR"
done

echo "done. remote file counts:"
for name in "${RESOURCES[@]}"; do
  n=$(ssh -o BatchMode=yes "$HOST" "find '$REMOTE_DIR/data/$name' -type f 2>/dev/null | wc -l" | tr -d ' ')
  echo "  $name: $n files"
done
