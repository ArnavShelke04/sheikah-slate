#!/usr/bin/env bash
# Fail if a PR modifies, deletes or renames an existing test or fixture.
set -euo pipefail
BASE="${1:-origin/main}"
bad=$(git diff --name-status --diff-filter=MDR "$BASE"...HEAD -- tests data/fixtures \
  | grep -v -E '^M[[:space:]]+tests/superseded\.txt$' || true)
removed=$(git diff "$BASE"...HEAD -- tests/superseded.txt | grep -E '^-[^-]' || true)
if [ -n "$bad" ] || [ -n "$removed" ]; then
  echo "Frozen test files changed:"
  echo "$bad"
  echo "$removed"
  exit 1
fi
