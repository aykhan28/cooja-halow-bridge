#!/usr/bin/env bash
# Son çalıştırmanın loglarını tek arşive toplar ve satır sayılarını raporlar (içerik basmaz).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="${1:-$(ls -1d "$ROOT"/logs/run-* 2>/dev/null | tail -1)}"
[ -n "$RUN" ] && [ -d "$RUN" ] || { echo "run dizini yok"; exit 1; }
wc -l "$RUN"/* 2>/dev/null || true
tar czf "$RUN.tar.gz" -C "$(dirname "$RUN")" "$(basename "$RUN")"
echo "arşiv: $RUN.tar.gz"
