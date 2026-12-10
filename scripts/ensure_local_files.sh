#!/usr/bin/env bash
# ensure_local_files.sh — create the local, git-ignored agent files from templates
# when they are missing, so a fresh checkout works. Never overwrites existing files.
# Usage: ensure_local_files.sh [workspace_dir]
set -euo pipefail

WORKSPACE="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

create_if_missing() {
    local name="$1"
    local content="$2"
    local path="$WORKSPACE/$name"
    if [[ ! -f "$path" ]]; then
        printf '%s\n' "$content" > "$path"
        echo "Created $name from template"
    fi
}

create_if_missing "PROGRESS.md" "# Build Session Progress

## Status
- **RUN_COUNT:** 0
- **CURRENT_PHASE:** 0 — fresh checkout
- **NEXT_TASK:** Read CLAUDE.md, pick something to build.

## Session Log

| Run | What Was Built |
|-----|----------------|"

create_if_missing "JOURNAL.md" "# Journal
"

create_if_missing "INBOX.md" "# Inbox (questions for Kevin)
"

create_if_missing "SUGGESTIONS.md" "# Suggestions (from Kevin)
"
