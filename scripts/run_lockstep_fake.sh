#!/usr/bin/env bash
# Phase 2.2b verification: sync_broker + ns-3 halow_lockstep_bridge + fake Cooja (bridge/fake_client.py).
# No real time / network namespace / tap required; all time is virtual.
#   scripts/run_lockstep_fake.sh [sim_s=10] [run_dir=logs/lockstep-fake-<ts>]
# Env: DELTA_US (1000) LINK_US (1000) PERIOD_US (100000) START_US (1000000) JITTER_US (0) SEED (1)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SIM_S="${1:-10}"
RUN_DIR="${2:-$ROOT/logs/lockstep-fake-$(date +%Y%m%d-%H%M%S)}"
DELTA_US="${DELTA_US:-1000}"; LINK_US="${LINK_US:-1000}"
PERIOD_US="${PERIOD_US:-100000}"; START_US="${START_US:-1000000}"; JITTER_US="${JITTER_US:-0}"; SEED="${SEED:-1}"
NS3="$ROOT/third_party/ns-3-802.11ah"
NS3_BIN="$NS3/build/scratch/halow_lockstep_bridge"
PY="$ROOT/.venv/bin/python"
[ -x "$NS3_BIN" ] || { echo "ns-3 binary missing: scripts/waf.sh build" >&2; exit 1; }
mkdir -p "$RUN_DIR"; RUN_DIR="$(cd "$RUN_DIR" && pwd)"
EP="ipc://$RUN_DIR/broker.sock"
END_US=$((SIM_S * 1000000))

cd "$ROOT"
"$PY" -m bridge.sync_broker --bind "$EP" --clients cooja ns3 --window-us "$DELTA_US" --link-delay-us "$LINK_US" \
  --end-us "$END_US" --trace "$RUN_DIR/lockstep_trace.jsonl" --csv "$RUN_DIR/lockstep.csv" \
  > "$RUN_DIR/broker.log" 2>&1 &
BROKER=$!
( cd "$NS3" && LD_LIBRARY_PATH="$NS3/build" "$NS3_BIN" --broker="$EP" --name=ns3 --prefix=fd01::/64 \
    --tracePrefix="$RUN_DIR/ns3" ) > "$RUN_DIR/ns3.log" 2>&1 &
NS3P=$!
"$PY" -m bridge.fake_client --name cooja --role source --prefix fd00::/64 --addr fd00::202:2:2:2 --peer fd01::1 \
  --period-us "$PERIOD_US" --start-us "$START_US" --jitter-us "$JITTER_US" --seed "$SEED" \
  --connect "$EP" --log "$RUN_DIR/cooja_fake.jsonl" > "$RUN_DIR/cooja_fake.log" 2>&1 &
COOJA=$!

T0=$(date +%s.%N)
rc=0
wait "$BROKER" || rc=$?; B_RC=$rc; rc=0
wait "$NS3P" || rc=$?; N_RC=$rc; rc=0
wait "$COOJA" || rc=$?; C_RC=$rc
WALL=$(echo "$(date +%s.%N) - $T0" | bc)
echo "RUN_DIR=$RUN_DIR broker_rc=$B_RC ns3_rc=$N_RC cooja_rc=$C_RC wall_s=$WALL sim_s=$SIM_S" | tee "$RUN_DIR/exit.txt"
[ "$B_RC" = 0 ] && [ "$N_RC" = 0 ] && [ "$C_RC" = 0 ]
