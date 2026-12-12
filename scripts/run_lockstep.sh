#!/usr/bin/env bash
# Phase 2.3/2.4: single-command lockstep co-simulation — sync_broker + Cooja (LockstepBridgePlugin) + ns-3.
# Real time, tun/tap, network namespace, or sudo are NOT required: both simulators advance in virtual time via broker windows.
#
#   scripts/run_lockstep.sh [sim_s=60] [run_dir=logs/lockstep-<ts>]
#
# Env: NS3=real|fake (real: halow_lockstep_bridge, fake: bridge/fake_client.py echo)  SEED=1
#      DELTA_US=1000 LINK_US=1000 PORT=5590 TIMEOUT_S=1800
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SIM_S="${1:-60}"
RUN_DIR="${2:-$ROOT/logs/lockstep-$(date +%Y%m%d-%H%M%S)}"
NS3_MODE="${NS3:-real}"; SEED="${SEED:-1}"
DELTA_US="${DELTA_US:-1000}"; LINK_US="${LINK_US:-1000}"; PORT="${PORT:-5590}"; TIMEOUT_S="${TIMEOUT_S:-1800}"
CONTIKI="$ROOT/third_party/contiki-ng"
COOJA="$CONTIKI/tools/cooja"
NS3DIR="$ROOT/third_party/ns-3-802.11ah"
NS3_BIN="$NS3DIR/build/scratch/halow_lockstep_bridge"
PLUGIN="$ROOT/contiki-side/cooja-lockstep"
PY="$ROOT/.venv/bin/python"
EP="tcp://127.0.0.1:$PORT"   # JeroMQ's ipc:// transport is incompatible with libzmq → tcp

[ -f "$PLUGIN/lib/lockstep.jar" ] || "$ROOT/scripts/build_cooja_lockstep.sh"
[ "$NS3_MODE" = fake ] || [ -x "$NS3_BIN" ] || { echo "ns-3 binary missing: scripts/waf.sh build" >&2; exit 1; }
if ss -ltn "sport = :$PORT" 2>/dev/null | grep -q LISTEN; then echo "port $PORT already in use" >&2; exit 1; fi
mkdir -p "$RUN_DIR"; RUN_DIR="$(cd "$RUN_DIR" && pwd)"

# Run-specific .csc: template + absolute resource paths
sed -e "s|@BROKER@|$EP|" -e "s|@EVENTS_LOG@|$RUN_DIR/cooja_events.log|" -e "s|@RECV_TIMEOUT_MS@|600000|" \
    -e "s|\[CONFIG_DIR\]|$ROOT/contiki-side/scenarios|g" \
    "$ROOT/contiki-side/scenarios/mvp_lockstep.csc" > "$RUN_DIR/sim.csc"
printf 'DEFAULT_PROJECTDIRS=%s\n' "$PLUGIN" > "$RUN_DIR/cooja.user.properties"
cat > "$RUN_DIR/params.txt" <<EOF
sim_s=$SIM_S ns3=$NS3_MODE seed=$SEED delta_us=$DELTA_US link_us=$LINK_US endpoint=$EP
EOF

PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

cd "$ROOT"
"$PY" -m bridge.sync_broker --bind "$EP" --clients cooja ns3 --window-us "$DELTA_US" --link-delay-us "$LINK_US" \
  --end-us $((SIM_S * 1000000)) --trace "$RUN_DIR/lockstep_trace.jsonl" --csv "$RUN_DIR/lockstep.csv" \
  --hello-timeout-ms 600000 --recv-timeout-ms 120000 > "$RUN_DIR/broker.log" 2>&1 &
BROKER=$!; PIDS+=("$BROKER")

if [ "$NS3_MODE" = fake ]; then
  "$PY" -m bridge.fake_client --name ns3 --role echo --prefix fd01::/64 --addr fd01::1 --proc-us 100 \
    --connect "$EP" --recv-timeout-ms 600000 --log "$RUN_DIR/ns3_fake.jsonl" > "$RUN_DIR/ns3.log" 2>&1 &
else
  ( cd "$NS3DIR" && LD_LIBRARY_PATH="$NS3DIR/build" exec "$NS3_BIN" --broker="$EP" --name=ns3 --prefix=fd01::/64 \
      --recvTimeoutMs=600000 --tracePrefix="$RUN_DIR/ns3" ) > "$RUN_DIR/ns3.log" 2>&1 &
fi
NS3P=$!; PIDS+=("$NS3P")

# Cooja headless; seed from command line (same seed → identical Cooja execution)
setsid "$COOJA/gradlew" --offline --no-daemon --quiet -p "$COOJA" run \
  --args="--no-gui --contiki=$CONTIKI --logdir=$RUN_DIR/cooja --config=$RUN_DIR/cooja.user.properties --random-seed=$SEED $RUN_DIR/sim.csc" \
  > "$RUN_DIR/cooja-stdout.log" 2>&1 &
COOJAP=$!; PIDS+=("$COOJAP")

T0=$(date +%s)
# broker finishes → clients receive BYE; watchdog for overall timeout
( sleep "$TIMEOUT_S"; echo "OVERALL TIMEOUT ${TIMEOUT_S}s" >> "$RUN_DIR/broker.log"
  kill "$BROKER" "$NS3P" 2>/dev/null; kill -- -"$COOJAP" 2>/dev/null ) &
WATCH=$!
B_RC=0; wait "$BROKER" || B_RC=$?
N_RC=0; wait "$NS3P" || N_RC=$?
C_RC=0; wait "$COOJAP" || C_RC=$?
kill "$WATCH" 2>/dev/null || true
WALL=$(( $(date +%s) - T0 ))
echo "RUN_DIR=$RUN_DIR broker_rc=$B_RC ns3_rc=$N_RC cooja_rc=$C_RC wall_s=$WALL sim_s=$SIM_S ns3=$NS3_MODE seed=$SEED" \
  | tee "$RUN_DIR/exit.txt"
[ "$B_RC" = 0 ] && [ "$N_RC" = 0 ] && [ "$C_RC" = 0 ]
