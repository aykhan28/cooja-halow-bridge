#!/usr/bin/env bash
# Phase 0 environment check. Output: logs/phase0-envcheck.log; only missing items are printed to stdout.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; LOG="$ROOT/logs/phase0-envcheck.log"; mkdir -p "$ROOT/logs"
chk(){ n="$1"; shift; out=$("$@" 2>&1); rc=$?; first=$(echo "$out" | head -1)
  if [ $rc -eq 0 ]; then echo "OK   | $n | $first"; else echo "MISS | $n | $(echo "$out" | tail -1)"; fi; }
{
chk docker        docker --version
chk docker-daemon docker info --format '{{.ServerVersion}}'
chk dev-net-tun   test -c /dev/net/tun
chk iproute2      ip -V
chk tshark        tshark --version
chk java          java -version
chk javac         javac -version
chk gradle        gradle --version
chk gcc           gcc --version
chk g++           g++ --version
chk cmake         cmake --version
chk python3       python3 --version
chk pyzmq         python3 -c 'import zmq; print(zmq.__version__)'
} > "$LOG" 2>&1
grep '^MISS' "$LOG" | cut -d'|' -f2 | tr -d ' ' || true
echo "log: $LOG"
