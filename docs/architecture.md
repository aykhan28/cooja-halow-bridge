# Architecture: Cooja (TSCH+RPL) ↔ ns-3 (802.11ah) Co-Simulation Bridge

## 1. Goal

Connect an IEEE 802.15.4e TSCH + RPL network of Contiki-NG nodes (in Cooja) and an IEEE 802.11ah (Wi-Fi HaLow) network (in ns-3-802.11ah) over a single end-to-end IPv6 path, and measure **packet loss, latency, and clock drift between the two simulators** along that path.

```
 Cooja (Contiki-NG)                       Linux host (WSL2)                        ns-3-802.11ah
┌─────────────────────┐   serial socket  ┌───────────────────────┐  TAP (L2)   ┌─────────────────────────┐
│ TSCH/RPL nodes      │ ───────────────▶ │ tunslip6 → tun0       │             │ TapBridge ⇄ ghost node  │
│ rpl-border-router ──┼─ SLIP (TCP:60001)│  ip route / fwd       │ ◀─────────▶ │ S1G AP ⇄ STAs           │
└─────────────────────┘                  │ bridge/ (ZMQ sync,    │   tap-ns3   │ RAW / TWT configuration │
        ▲                                │  tap_router)          │             └─────────────────────────┘
        │ ZMQ (lockstep, Phase 2)        └───────────────────────┘                        ▲
        └─────────────────────────────── sync_broker ─────────────────────────────────────┘
```

## 2. MVP: RealTime + TapBridge (Phase 1)

Minimal-code initial version; both simulators are locked to **wall-clock time**.

| Component | Choice | Notes |
|---|---|---|
| Cooja speed | 100% simulation speed (real-time) | `Simulation → speed limit 100%` or configured in `.csc` |
| Cooja ↔ host | `rpl-border-router` + Serial Socket (Server) + `tunslip6` | `tun0` on host, prefix e.g. `fd00::/64` |
| ns-3 scheduler | `RealtimeSimulatorImpl` (`SimulatorImplementationType=ns3::RealtimeSimulatorImpl`, with `HardLimit`) | `ChecksumEnabled=true` required |
| ns-3 ↔ host | `TapBridge` **UseLocal** (STA `SupportsSendFrom()=false`) | host `tap-ns3` MAC = STA MAC `02:00:00:00:00:01` (AID=1), `fd01::2/64` |
| Routing | IPv6 forwarding + static routes inside namespace (`fd00::/64`→`tun0`, `fd01::/64`→`tap-ns3`); NDP proxy optional (`--ndp-proxy`), unnecessary in routed design | `bridge/tap_router.py` |
| Isolation | `unshare -r -n -p -f -m --mount-proc --kill-child` (user+net+PID namespace) | no sudo required; host network untouched; all processes/interfaces cleaned up by kernel on exit |
| 802.11ah | S1G AP + STAs, RAW groups, TWT (if supported) | scenario + config under `ns3-side/` |

**Limitations:** In real-time mode, either simulator can fall behind depending on computational load (many nodes in Cooja, many STAs in ns-3). In that case, measured latency includes host artifacts rather than pure simulation behavior. Therefore, in the MVP:
- ns-3 `HardLimit` overruns and Cooja slowdowns are logged,
- `analysis/` scripts measure the offset between Cooja virtual time, ns-3 sim time, and the host monotonic clock (clock drift).

## 3. ZeroMQ Lockstep Synchronization (Phase 2)

To eliminate the real-time dependency, both simulators advance **step by step in virtual time**.

### Protocol (bridge/protocol.py)
- Transport: ZeroMQ `ROUTER` (broker, `bridge/sync_broker.py`) ↔ `DEALER` (one client in each simulator).
- Messages in JSON: `HELLO{name}`, `READY{name, t_us}`, `ADVANCE{until_us}`, `PKT{src, dst, t_us, len, id}`, `BYE`.
- Time unit: microseconds (Cooja `sim.getSimulationTime()` µs; ns-3 `Simulator::Now().GetMicroSeconds()`).

### Algorithm (fixed window, conservative)
1. The broker waits for `HELLO` from both clients.
2. `ADVANCE{until = T + Δ}` is broadcast with window `Δ` (default 1 ms; must be smaller than the 10 ms TSCH slot length and compatible with 802.11ah RAW slot resolution).
3. Each simulator processes events up to `until`, pauses, and sends `READY{t_us = until}`.
4. Once both `READY` messages arrive, `T ← T + Δ` and execution returns to step 2.
5. Packets crossing the boundary within a window are injected on the remote side at the start of the next window → **added latency ≤ Δ** (lookahead error); this bound is reported in the analysis.

### Integration points
- **Cooja:** A ScriptRunner script or a small Java plugin for Contiki-NG Cooja; pauses the simulation at the end of each window and sends `READY` to the broker.
- **ns-3:** A recurring event every `Δ` under `DefaultSimulatorImpl` that blocks until a ZMQ `ADVANCE` arrives. Because TapBridge requires real-time mode, in Phase 2 packets are carried via ZMQ `PKT` messages and `FdNetDevice`/custom `NetDevice` instead of TAP.

## 4. Measurement and Verification

| Metric | Source | Script |
|---|---|---|
| PDR, loss | Cooja log (TX/RX seq), ns-3 trace, tshark | `analysis/` |
| End-to-end latency | Packet id matching, timestamps on both sides | `analysis/` |
| Clock drift | Cooja virtual clock vs ns-3 sim clock vs host monotonic clock | `analysis/` |

Long logs are summarized by the scripts in `analysis/`, which print short JSON reports.

## 5. Risks

- `ns-3-802.11ah` is based on an older ns-3 version (waf, legacy C++); build patches may be needed for GCC 13.
- `/dev/net/tun` is available on WSL2, but TapBridge `tap-creator` requires root/capabilities.
- High node counts distort measurements in real-time mode → Phase 2 lockstep.

## 6. Phases

- **Phase 0:** Environment check, directory skeleton, this document.
- **Phase 1A:** `third_party/` cloning + Python 3.12/GCC 13 build patches. ✅
- **Phase 1B:** RealTime + TapBridge MVP, TSCH UDP → 802.11ah RAW → AP echo end-to-end. ✅ (see §7)
- **Phase 2:** ZeroMQ lockstep, Cooja and ns-3 clients (design: [lockstep_design.md](lockstep_design.md)).
- **Phase 3:** RAW/TWT parameter sweep, analysis, and reporting. Phase 3A (done): YAML scenario generator,
  multiple border routers and ghost STAs, RAW/DTIM parameters, Energest and per-STA MAC/PHY telemetry
  (findings in `docs/lockstep_design.md`, "Phase 3A findings").

## 7. Phase 1B: Implementation and Measurement Findings

### 7.1 Run architecture (`scripts/run_all.sh [duration]`)

```
unshare (user+net+pid ns, uid 0 ↦ user)
 ├─ tap_router setup-tap   tap-ns3 (MAC=STA MAC, fd01::2/64), forwarding=1
 ├─ Cooja --no-gui         mvp_1br_3tsch.csc; ScriptRunner: sim.setSpeedLimit(1.0), wall_ms on every line
 │    └─ SerialSocketServer :60001 (BR, mote 1)
 ├─ tunslip6 -a 127.0.0.1 -p 60001 -t tun0 fd00::1/64  → tap_router routes
 ├─ tshark -i tun0 -i tap-ns3 → mvp.pcap (pcapng)
 └─ halow_tap_bridge (RealtimeSimulatorImpl, TapBridge UseLocal, simTime=duration+5 → natural exit, pcap flush)
```
Outputs in `logs/run-<ts>/`; analysis: `analysis/analyze_mvp.py [--run-dir ...]`.

### 7.2 End-to-end results (60 s, 3 TSCH nodes, 5 s period, 1 MHz S1G, single RAW group 96.4 ms)

| Metric | run-165142 | run-171919 |
|---|---|---|
| Uplink PDR (TSCH → 802.11ah → AP `ECHO_RX`) | **25/25 (1.00)** | 25/25 (1.00) |
| End-to-end echo PDR | **21/25 (0.84)** | 19/25 (0.76) |
| RTT (node clock) avg / p95 / max | 274 / 722 / 943 ms | 172 / 263 / 350 ms |
| 802.11ah segment (tap-ns3 request → reply) avg / max | **63 / 109 ms** | 66 / 115 ms |
| Host routing tun0 → tap-ns3 avg | 1.4 ms (first packet ND: 35 ms) | — |
| Loss location | 2× 802.11ah downlink, 2× TSCH downlink | 5× 802.11ah downlink, 1× TSCH downlink |

Weak link is **802.11ah downlink**: when an AP reply misses the STA's TIM/RAW wake window, it is dropped after 7 MAC retries (~half of the replies in the AP pcap are retries).

### 7.3 Clock drift

- The **Cooja `−56 ms/s`** figure in the initial report was a pcap-based proxy measurement (Cooja TX sim time vs `tun0` arrival time; includes TSCH latency) and had been interpreted as a linear slope.
- Direct measurement (`wall_ms` added to ScriptRunner lines, run-171919): total **−1987 ms** over 62.6 s; of this, **2296 ms came from two stalls** (t≈30.6 s: 460 ms, t≈32.6 s: 1836 ms). Excluding stalls, the steady slope is **+4.9 ms/s** (the speed limiter tries to catch up after falling behind). Thus, the drift is not continuous, but **stepwise**.
- ns-3 `RealtimeSimulatorImpl` (BestEffort): ≤1.9 ms in run-165142; in run-171919 it fell behind by **342 ms at the exact same time** as the Cooja stall → host-level (WSL/JVM) stalls affect both simulators together.
- Conclusion: latency measured under real-time coupling can contain host artifacts rather than simulation behavior → justification for **Phase 2 lockstep**.

### 7.4 Blockers discovered and resolved in the ns-3-802.11ah fork

| Issue | Solution |
|---|---|
| `ApWifiMac::ForwardDown`: unbounded AID lookup for IPv6 multicast → infinite loop at t=0 | source patch: `IsGroup()` + bounds check |
| `EdcaTxopN`: `m_sleepList.find()->second` dereferencing end() (UB) | source patch |
| AID = lower 13 bits of STA MAC; AID outside RAW group → STA never transmits | `staMac=…:01` (AID 1) |
| Link-local address not added to interface list on Mac48 interface → ND fails + assert | scenario manually adds link-local |
| TIM-sleeping STA misses AP multicast NS → echo stalls in ND | AP default route = host link-local + PERMANENT ND entry |
| TapBridge `tap-creator` searched via `execlp` in PATH | `run_all.sh` adds `build/src/tap-bridge` to PATH |

## 8. Phase 2: Lockstep Co-Simulation Findings

Details: `docs/lockstep_design.md` (§8 table and findings sections).

| | Phase 1B (RealTime + TapBridge) | Phase 2 (ZeroMQ lockstep) |
|---|---|---|
| Time | two independent real-time clocks | broker windows Δ = L = 1 ms, virtual |
| Clock drift | −1987 ms / 62.6 s (2.3 s stall) | **0.0 ms** (by construction; measured) |
| Reproducibility | none | same seed → byte-for-byte identical traces |
| Privileges | `unshare` + tun/tap | none (local TCP only) |
| 60 s run duration | ≥ 60 s (wall-clock bound) | ≈ 22 s (measured) |
| Uplink / echo (60 s) | 25/25, 19–21/25 | 17/17, 14/17 (seed=1) |

Execution: `scripts/build_cooja_lockstep.sh` (once), `scripts/waf.sh build`, then
`scripts/run_lockstep.sh 60` and `analysis/analyze_lockstep.py <run_dir> --compare <run_dir2>`.
