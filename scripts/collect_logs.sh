#!/usr/bin/env bash
# Archives logs from the latest run into a single tarball and reports line counts (without printing contents).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="${1:-$(ls -1d "$ROOT"/logs/run-* 2>/dev/null | tail -1)}"
[ -n "$RUN" ] && [ -d "$RUN" ] || { echo "run directory not found"; exit 1; }
wc -l "$RUN"/* 2>/dev/null || true
tar czf "$RUN.tar.gz" -C "$(dirname "$RUN")" "$(basename "$RUN")"
echo "archive: $RUN.tar.gz"
