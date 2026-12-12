#!/usr/bin/env bash
# Single-command lockstep co-simulation — sync_broker + Cooja (LockstepBridgePlugin) + ns-3.
# Real time, tun/tap, network namespace, or sudo are NOT required: both simulators advance in virtual time via broker windows.
# The scenario comes from a YAML file rendered by scripts/generate_scenario.py (Phase 3A).
#
#   scripts/run_lockstep.sh [sim_s] [run_dir=logs/lockstep-<ts>]
#
# Env: CONFIG=configs/default.yaml  NS3=real|fake (real: halow_lockstep_bridge, fake: bridge/fake_client.py echo)
#      SEED, DELTA_US, LINK_US (override the YAML values when set)  PORT=5590 TIMEOUT_S=1800
#      SET="section.key=value ..." (extra generate_scenario.py --set overrides, space separated)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG="${CONFIG:-$ROOT/configs/default.yaml}"
SIM_S_ARG="${1:-}"
RUN_DIR="${2:-$ROOT/logs/lockstep-$(date +%Y%m%d-%H%M%S)}"
NS3_MODE="${NS3:-real}"; PORT="${PORT:-5590}"; TIMEOUT_S="${TIMEOUT_S:-1800}"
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

# Run-specific scenario: sim.csc, ns3.args, broker.args, scenario.env/json and firmware/ (run-private copy of
# contiki-side/apps with its own scenario-conf.h; Cooja builds the motes there, so concurrent or consecutive runs
# with different compile-time values never overwrite each other's header, objects or firmware images)
GEN=(--out "$RUN_DIR" --broker "$EP" --recv-timeout-ms 600000)
[ -z "$SIM_S_ARG" ] || GEN+=(--duration-s "$SIM_S_ARG")
[ -z "${SEED:-}" ] || GEN+=(--seed "$SEED")
[ -z "${DELTA_US:-}" ] || GEN+=(--delta-us "$DELTA_US")
[ -z "${LINK_US:-}" ] || GEN+=(--link-us "$LINK_US")
for kv in ${SET:-}; do GEN+=(--set "$kv"); done
"$PY" "$ROOT/scripts/generate_scenario.py" "$CONFIG" "${GEN[@]}" > "$RUN_DIR/generate.json"
# shellcheck disable=SC1091
. "$RUN_DIR/scenario.env"
printf 'DEFAULT_PROJECTDIRS=%s\n' "$PLUGIN" > "$RUN_DIR/cooja.user.properties"
cat > "$RUN_DIR/params.txt" <<EOF
sim_s=$SIM_S ns3=$NS3_MODE seed=$SEED delta_us=$DELTA_US link_us=$LINK_US endpoint=$EP config=$(basename "$CONFIG") stas=$NUM_STAS brs=$NUM_BRS nodes=$NUM_NODES ctrl=${CTRL_ENABLED:-0} coexistence=${COEXISTENCE_ENABLED:-0} cooja_ctrl=${COOJA_CTRL:-0} tsch_blacklist=${TSCH_BLACKLIST:-0} cross_layer_sync=${CROSS_LAYER_SYNC:-0}
EOF
mapfile -t BROKER_ARGS < "$RUN_DIR/broker.args"
mapfile -t NS3_ARGS < "$RUN_DIR/ns3.args"

PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

cd "$ROOT"
"$PY" -m bridge.sync_broker "${BROKER_ARGS[@]}" > "$RUN_DIR/broker.log" 2>&1 &
BROKER=$!; PIDS+=("$BROKER")

if [ "$NS3_MODE" = fake ]; then
  FAKE_CTRL=(); [ "${CTRL_ENABLED:-0}" = 1 ] && FAKE_CTRL=(--halow-telemetry)
  "$PY" -m bridge.fake_client --name ns3 --role echo --prefix fd01::/64 --addr fd01::1 --proc-us 100 "${FAKE_CTRL[@]}" \
    --connect "$EP" --recv-timeout-ms 600000 --log "$RUN_DIR/ns3_fake.jsonl" > "$RUN_DIR/ns3.log" 2>&1 &
else
  ( cd "$NS3DIR" && LD_LIBRARY_PATH="$NS3DIR/build" exec "$NS3_BIN" "${NS3_ARGS[@]}" ) > "$RUN_DIR/ns3.log" 2>&1 &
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
