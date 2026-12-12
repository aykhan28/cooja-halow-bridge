#!/usr/bin/env bash
# cooja-halow-bridge Phase 1B — RealTime + TapBridge MVP run (single command).
#
#   scripts/run_all.sh [DURATION_S=60]
#
# Everything runs inside an isolated user+network+PID namespace created with `unshare`:
#   - no sudo required (CAP_NET_ADMIN is available inside the namespace), host networking is untouched,
#   - when the script exits, all processes in the namespace and tun0/tap-ns3 are cleaned up by the kernel.
#
# Order: 1) tap-ns3 (+forwarding)  2) Cooja headless  3) tunslip6 -> tun0 + routes
#        4) ns-3 802.11ah TapBridge  5) tshark (tun0 + tap-ns3)  6) clean shutdown after DURATION
#
# Outputs: logs/run-<ts>/ and copies of the latest run: logs/cooja.log, logs/ns3.log,
#          logs/mvp.pcap (pcapng format, two interfaces), logs/mvp.pcap.txt (tshark text dump)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DURATION="${1:-${DURATION:-60}}"
CONTIKI="$ROOT/third_party/contiki-ng"
NS3="$ROOT/third_party/ns-3-802.11ah"
COOJA="$CONTIKI/tools/cooja"
TUNSLIP6="$CONTIKI/tools/serial-io/tunslip6"
NS3_BIN="$NS3/build/scratch/halow_tap_bridge"
CSC="$ROOT/contiki-side/scenarios/mvp_1br_3tsch.csc"
PY="$ROOT/.venv/bin/python"
STA_MAC="02:00:00:00:00:01"
SERIAL_PORT=60001

# ------------------------------------------------------------------ outer layer
if [ "${HALOW_INNER:-0}" != "1" ]; then
  for f in "$TUNSLIP6" "$NS3_BIN" "$CSC" "$PY"; do
    [ -e "$f" ] || { echo "missing: $f (see build steps in README / ns3-side/README.md)"; exit 1; }
  done
  command -v tshark >/dev/null || { echo "missing: tshark"; exit 1; }
  TS=$(date +%Y%m%d-%H%M%S)
  export RUN_DIR="$ROOT/logs/run-$TS" HALOW_INNER=1 DURATION
  # uid appears as 0 inside the namespace; prevent Java/Gradle from assuming user.home=/root
  export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$HOME/.gradle}" JAVA_TOOL_OPTIONS="-Duser.home=$HOME ${JAVA_TOOL_OPTIONS:-}"
  mkdir -p "$RUN_DIR"
  echo "run dir: $RUN_DIR (duration ${DURATION}s; outputs are written to files)"
  set +e
  unshare -r -n -p -f -m --mount-proc --kill-child bash "$0" "$DURATION" > "$RUN_DIR/orchestrator.log" 2>&1
  RC=$?
  set -e
  # copies of the latest run (expected fixed paths)
  cp -f "$RUN_DIR/cooja/COOJA.testlog" "$ROOT/logs/cooja.log" 2>/dev/null || true
  cp -f "$RUN_DIR/ns3.log" "$ROOT/logs/ns3.log" 2>/dev/null || true
  cp -f "$RUN_DIR/mvp.pcap" "$ROOT/logs/mvp.pcap" 2>/dev/null || true
  cp -f "$RUN_DIR"/ns3.tr "$ROOT/logs/ns3.tr" 2>/dev/null || true
  if [ -s "$ROOT/logs/mvp.pcap" ]; then
    tshark -r "$ROOT/logs/mvp.pcap" -T fields -E separator=, -E header=y \
      -e frame.number -e frame.time_epoch -e frame.interface_name -e ipv6.src -e ipv6.dst \
      -e ipv6.nxt -e udp.srcport -e udp.dstport -e udp.length -e icmpv6.type -e data.data \
      > "$ROOT/logs/mvp.pcap.txt" 2>"$RUN_DIR/tshark-dump.err" || true
  fi
  echo "orchestrator exit=$RC  lines: $(wc -l < "$RUN_DIR/orchestrator.log")"
  grep -E '^\[(OK|FAIL|STEP)\]' "$RUN_DIR/orchestrator.log" || true
  exit $RC
fi

# ------------------------------------------------------------------ inner layer (namespace, PID 1)
step() { echo "[STEP] $(date +%T) $*"; }
ok()   { echo "[OK]   $(date +%T) $*"; }
fail() { echo "[FAIL] $(date +%T) $*"; }
PIDS=()
cleanup() {
  step "shutdown: stopping processes"
  for ((i=${#PIDS[@]}-1; i>=0; i--)); do kill -TERM -- "-${PIDS[i]}" 2>/dev/null || kill -TERM "${PIDS[i]}" 2>/dev/null || true; done
  sleep 3
  for p in "${PIDS[@]}"; do kill -KILL -- "-$p" 2>/dev/null || true; done
  "$PY" -m bridge.tap_router teardown --apply >/dev/null 2>&1 || true
  ok "shutdown complete"
}
trap cleanup EXIT
cd "$ROOT"
ip link set lo up

step "1) network interfaces: tap-ns3 (MAC=$STA_MAC, fd01::2/64), IPv6 forwarding"
"$PY" -m bridge.tap_router setup-tap --apply --sta-mac "$STA_MAC" && ok "tap-ns3 ready" || { fail "tap-ns3"; exit 1; }

step "2) Cooja headless: $CSC"
mkdir -p "$RUN_DIR/cooja"
setsid "$COOJA/gradlew" --offline --no-daemon --quiet -p "$COOJA" run \
  --args="--no-gui --contiki=$CONTIKI --logdir=$RUN_DIR/cooja $CSC" > "$RUN_DIR/cooja-stdout.log" 2>&1 &
PIDS+=($!)
for i in $(seq 1 240); do
  ss -ltn | grep -q ":$SERIAL_PORT " && break
  kill -0 "${PIDS[0]}" 2>/dev/null || { fail "Cooja exited early"; exit 1; }
  sleep 1
done
ss -ltn | grep -q ":$SERIAL_PORT " && ok "Cooja serial socket listening on :$SERIAL_PORT (${i}s)" || { fail "serial socket did not open"; exit 1; }

step "3) tunslip6 -> tun0 (fd00::1/64)"
setsid "$TUNSLIP6" -a 127.0.0.1 -p "$SERIAL_PORT" -t tun0 -L fd00::1/64 > "$RUN_DIR/tunslip6.log" 2>&1 &
PIDS+=($!)
"$PY" -m bridge.tap_router routes --apply --wait-tun 30 && ok "tun0 + routes ready" || { fail "tun0/routes"; exit 1; }
ip -6 route > "$RUN_DIR/routes.txt"; ip -br addr > "$RUN_DIR/addrs.txt"

step "5) tshark: tun0 + tap-ns3 -> mvp.pcap"
setsid tshark -q -i tun0 -i tap-ns3 -w "$RUN_DIR/mvp.pcap" > "$RUN_DIR/tshark.log" 2>&1 &
PIDS+=($!)
sleep 2

NS3_SIMTIME=$((DURATION + 5))
step "4) ns-3 802.11ah TapBridge (RealtimeSimulatorImpl), simTime=${NS3_SIMTIME}s"
( cd "$NS3" && PATH="$NS3/build/src/tap-bridge:$PATH" LD_LIBRARY_PATH="$NS3/build" setsid "$NS3_BIN" --tapName=tap-ns3 --staMac="$STA_MAC" \
    --apAddr=fd01::1 --channelWidth=1 --simTime=$NS3_SIMTIME \
    --tracePrefix="$RUN_DIR/ns3" > "$RUN_DIR/ns3.log" 2>&1; echo "NS3_EXIT=$?" >> "$RUN_DIR/ns3.log" ) &
PIDS+=($!); NS3_PID=$!
for i in $(seq 1 30); do grep -q STA_ASSOC "$RUN_DIR/ns3.log" 2>/dev/null && break; sleep 1; done
grep -q STA_ASSOC "$RUN_DIR/ns3.log" && ok "ns-3 STA associated with AP (${i}s)" || fail "STA association not observed"

step "6) measurement window ${DURATION}s"
sleep "$DURATION"
# let ns-3 exit once its own simTime elapses (required for pcap/.tr buffers to flush to disk)
for i in $(seq 1 40); do kill -0 "$NS3_PID" 2>/dev/null || break; sleep 1; done
if kill -0 "$NS3_PID" 2>/dev/null; then fail "ns-3 did not finish in time"
elif grep -q '^NS3_EXIT=0$' "$RUN_DIR/ns3.log" && grep -q ' STOP' "$RUN_DIR/ns3.log"; then ok "ns-3 exited cleanly at end of simTime"
else fail "ns-3 exited with error: $(grep -m1 -E 'assert|msg=|NS3_EXIT' "$RUN_DIR/ns3.log" | cut -c1-160)"; fi
ip -6 neigh > "$RUN_DIR/neigh.txt" 2>&1 || true
ok "duration elapsed"
