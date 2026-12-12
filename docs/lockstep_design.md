# Phase 2 Design: ZeroMQ Lockstep Virtual Clock Synchronization

Status: **design** (on top of Phase 1B). Critical claims were independently verified in source (§9).

## 1. Why

In Phase 1B real-time coupling (see `architecture.md` §7.3), Cooja fell behind by **−2.0 s** over 62 s (two stalls,
2.3 s total) and at the same time ns-3 `RealtimeSimulatorImpl` lagged by **342 ms**. Measured end-to-end latency
can therefore contain host artifacts. Under lockstep, both simulators advance **strictly in virtual time**; wall-clock time,
CPU load, and WSL/JVM stalls do not affect results, and runs become reproducible (deterministic).

## 2. Architecture

```
              ┌──────────────────────── bridge/sync_broker.py (ZMQ ROUTER, tcp://127.0.0.1:5555) ──────────────────────┐
              │  T ← 0; loop: ADVANCE{until=T+Δ, pkts=[queued from previous window, by dst]} → both clients            │
              │               READY{t_us=until, pkts=[emitted in this window]} ← both clients;  T ← until              │
              └───────────────▲──────────────────────────────────────────────────────────────▲─────────────────────────┘
                  ZMQ DEALER  │ (JeroMQ, pure Java)                              ZMQ DEALER  │ (libzmq / cppzmq)
┌─────────────────────────────┴───────────────────┐               ┌──────────────────────────┴───────────────────────────────┐
│ Cooja (--no-gui, speedlimit=null)               │               │ ns-3 halow_lockstep (DefaultSimulatorImpl)               │
│  LockstepPlugin (SIM_CONTROL_PLUGIN)            │               │  main(): while: recv ADVANCE → inject pkts →             │
│   · BarrierEvent(until) blocks sim thread       │               │          Simulator::Stop(until−Now) ; Simulator::Run()   │
│   · BR serial output → SLIP deframe → PKT (IPv6)│               │          → READY{t, pkts}                                │
│   · PKT → SLIP encode → BR ContikiRS232.writeByte│              │  Ghost STA: WifiNetDevice::Send(ipv6, apMac, 0x86DD)     │
│   · "?P" → "!P"+fd00::/64 (tunslip6's job)      │               │             promisc rx (dst=STA MAC|group) → PKT         │
│  TSCH+RPL BR + 3 tsch-udp-sender                │               │  AP: IPv6 echo (same as Phase 1B)                        │
└─────────────────────────────────────────────────┘               └──────────────────────────────────────────────────────────┘
```

Phase 1B's **tunslip6, tun0, tap-ns3, TapBridge, and kernel routing are removed**; IPv6 packets are transported
as `PKT` through the broker. Because the host IP stack is no longer in the path, ND/NDP proxy and a network namespace
are unnecessary (`run_all.sh --lockstep` can still run under `unshare`, but CAP_NET_ADMIN is not needed).

## 3. Time Semantics

- Unit: **µs**, common origin: t=0 of both simulations (Cooja `getSimulationTime()`, ns-3 `Now().GetMicroSeconds()`).
- Window: **half-open [T, T+Δ)**. Rationale: on both sides, the barrier/Stop event is scheduled at `until` *in advance*;
  since Cooja `EventQueue` (time, insertion order) and ns-3 `Scheduler` (ts, uid) are FIFO at identical timestamps, events
  scheduled later at `until` during the window execute in the next window. Same rule on both sides → consistent.
- **Link delay L (lookahead):** The "wire" between the Cooja BR serial line ↔ ns-3 STA is modeled with a fixed delay
  L (default **L = 1 ms**, `--link-delay-us`). Each packet carries its transmit timestamp `t_tx`; the receiver
  schedules it at `t_rx = t_tx + L`.
- **Exactness condition: Δ ≤ L.** t_tx ∈ [T, T+Δ) ⇒ t_rx = t_tx + L ≥ T + Δ, so when the packet reaches the receiver
  (start of the next window), its delivery time has not yet passed → zero causality error (conservative PDES).
  If Δ > L is chosen, `t_rx < T+Δ` can occur; in that case, the receiver schedules at `max(t_rx, T+Δ)` and the broker
  records a `late_us` statistic (error ≤ Δ − L).
- Default **Δ = L = 1000 µs** → 60 000 rounds for 60 s. **Measurement (Phase 2.1, `logs/broker-bench.log`):** broker + two
  Python fake clients *in the same process* (3 GIL-sharing threads, ipc) → **243 µs/round, 60 s virtual = 14.6 s wall**;
  this is an upper bound (real clients are separate processes: Java/C++). Results are independent of wall-clock time; only
  run duration is affected. If needed, Δ=L can be increased or event-driven skipping (§7) can be used.

## 4. Protocol v2 (`bridge/protocol.py` extension)

Single-frame UTF-8 JSON (for debuggability); packet bytes in `hex`. (If performance is needed, v3: ZMQ multipart, raw bytes.)

| Message | Direction | Payload |
|---|---|---|
| `HELLO` | client→broker | `{name, proto:2, prefixes:["fd00::/64"]}` — IPv6 prefixes owned by the client |
| `ADVANCE` | broker→client | `{until_us, pkts:[{t_tx_us, t_rx_us, src, dst, data_hex}]}` — packets destined for this client |
| `READY` | client→broker | `{name, t_us, pkts:[{t_tx_us, data_hex}], next_event_us?}` |
| `BYE` | bidirectional | `{reason}` |

Rules:
1. The broker routes packets by the prefix of the **IPv6 destination address** (`prefixes` from HELLO, longest-prefix match for nested prefixes; identical prefix on two clients → error); it parses the IPv6 header
   itself (for src/dst logging). Unmatched destination → `drop_noroute` counter.
2. Packets are delivered only at window boundaries, in the `ADVANCE` of the window containing `t_rx` (immediate `PKT` forwarding removed; if L > Δ, the packet waits in the broker) →
   deterministic delivery order: (t_rx_us, sender name, per-sender sequence).
3. `READY.t_us ≠ until_us` → protocol error, run halts (no silent drift).
4. For each window, the broker writes `T, wall_ns, n_pkts_c2n, n_pkts_n2c, late_us` to `logs/run-*/lockstep.csv`
   (virtual/wall ratio and bottleneck analysis).

Backward compatibility: the existing `tests/test_sync_broker.py` tests v1 behavior; in v2, the immediate `PKT` forwarding test
is replaced by a "batched delivery inside ADVANCE" test.

Phase 3B extends protocol v2 compatibly (still `proto: 2`): an optional `caps: ["ctrl"]` in `HELLO`, a `CTRL`
client→broker message sent before `READY`, and an optional `ctrl` list in `ADVANCE` for ctrl-capable clients only.
Control records are routed at window boundaries in `(t_us, sender, index)` order and delivered one window later.
See [`cross_layer.md`](cross_layer.md).

## 5. Cooja Client: `contiki-side/cooja-lockstep/` (Java plugin)

**Choice:** A **compiled Java plugin** instead of ScriptRunner JS (testable, independent of the JS engine/parse conversions and
the default 20 min TIMEOUT). Since headless mode requires at least one `SIM_CONTROL_PLUGIN`, the plugin uses this type.

- `LockstepPlugin implements Plugin` — `@PluginType(SIM_CONTROL_PLUGIN)`, constructor `(Simulation, Cooja)`; settings
  in `.csc` `<plugin_config>`: `broker`, `br_mote_id`, `prefix`, `link_delay_us`.
- **Startup:** inside `startPlugin()`, `sim.invokeSimulationThread(() -> sim.scheduleEvent(barrier, 0))`;
  send ZMQ `HELLO`, wait for the first `ADVANCE`. `--no-gui` invokes `setSpeedLimit(null)`; that is already what lockstep wants
  (the `sim.setSpeedLimit(1.0)` line from Phase 1B will **not** be in the lockstep `.csc`).
- **BarrierEvent extends TimeEvent** — `execute(t)` (sim thread):
  1. send `READY{t_us=t}` with outgoing packets accumulated in this window;
  2. **block**: wait for `ADVANCE` (`recv` timeout 30 s → error/`stopSimulation`);
  3. for each incoming packet, schedule an `InjectEvent` at `t_rx` (always ≥ t when Δ ≤ L);
  4. `sim.scheduleEvent(this, until)`; on `BYE`, call `sim.stopSimulation()` (QUIT in headless = clean exit).
  Blocking the sim thread is safe: Cooja uses a single sim thread, and `delayEvent` and `LogScriptEngine.stepScript`
  use the same mechanism (`Simulation.java:150-183`, `LogScriptEngine.java:135-154`).
  **Caution:** while blocked, the `invokeSimulationThread` queue is not drained → all injections happen inside the barrier/InjectEvent.
- **BR → broker:** `getSerialDataTriggers().addTrigger(...)` on `ContikiRS232` (`mote.getInterfaces().getLog()` → `SerialPort`)
  is invoked on every byte on the sim thread. SLIP deframe (END=0xC0,
  ESC=0xDB, ESC_END=0xDC, ESC_ESC=0xDD). Frame classification (same as tunslip6):
  - first byte `0x6_` → IPv6 → `pending.add({t_tx_us: now, data})`;
  - `?P` → prefix request: immediately write back `!P` + 8-byte prefix (`fd00::`) SLIP-encoded (tunslip6's job;
    `tunslip6.c:239-262`, `slip-bridge.c:74-87`). **Without this reply, the BR does not start TSCH.**
  - otherwise → BR log text → to the Cooja log.
- **broker → BR:** `InjectEvent.execute`: SLIP encode + `serialPort.writeByte(b)` loop.
  `writeString` is **not used** (UTF-8 conversion corrupts bytes 0x80+); `ContikiRS232` silently drops buffers above 16 KiB
  (not an issue for MTU 1280).
- **Build:** `javac` against `cooja.jar` + JeroMQ (`org.zeromq:jeromq`, pure Java, no JNI). JARs reside
  under `contiki-side/cooja-lockstep/build/`; loaded into Cooja via `--config=<user.properties>` with
  `DEFAULT_PROJECTDIRS` / `cooja.config` (`PLUGINS=+…LockstepPlugin`, `JARFILES=+ lockstep.jar jeromq.jar`)
  (a `.csc` `<project>` tag alone does not load plugins). Dependency fetching is performed once **outside** the network
  namespace (`scripts/fetch_deps.sh`); runs are offline. Gradle uses a Java 25 toolchain and
  `-Werror` → the plugin is a separate small Gradle/`javac` project, leaving the Cooja build untouched.

## 6. ns-3 Client: `ns3-side/scratch/halow_lockstep_bridge.cc`

**Choice:** `DefaultSimulatorImpl` + a **Stop/Run loop** in `main()` (no core modifications, single thread,
I/O outside event callbacks):

```
HELLO; loop { ADVANCE ← recv;  for p in pkts: Simulator::Schedule(t_rx − Now, InjectUplink, p);
              Simulator::Stop(MicroSeconds(until) − Now()); Simulator::Run();   // Now() == until
              READY{t_us=Now, pkts=drain(outbox)} }  BYE → Simulator::Destroy
```
- `Run()` is re-entrant on every round (`m_stop` is reset, `default-simulator-impl.cc:198`); because the Stop event keeps
  the queue non-empty, `Now()` advances to `until` even in empty windows. A separate `shutdown` flag handles permanent exit.
- Alternatives (evaluated): (a) single `Run()` + blocking recv inside a `BarrierEvent` callback — equivalent
  but does I/O inside an event; (b) custom `LockstepSimulatorImpl` in scratch (18 pure virtual methods, ~300 lines of boilerplate)
  — only if `PeekNext()` is needed for event-driven skipping (§7); (c) `RealtimeSimulatorImpl` + custom
  Synchronizer — requires a core patch, **rejected**.
- **Packet transport (TapBridge removed):**
  - *Uplink (Cooja→AP):* `WifiNetDevice::Send(pkt, apMac, 0x86DD)` on the ghost STA (`wifi-net-device.cc:276`);
    `Send` is used because STA has `SupportsSendFrom()=false`. STA MAC = `02:00:00:00:00:01` (AID=1, RAW group) is kept as-is.
  - *Downlink (AP→Cooja):* STA `SetPromiscReceiveCallback` (`wifi-net-device.cc:386`); frames with `packetType`
    `PACKET_HOST` or group (ND multicast) and `protocol == 0x86DD` → `outbox.push({Now, bytes})`.
  - AP side is identical to Phase 1B: manual link-local, default route = link-local derived from STA MAC, PERMANENT ND entry.
    In Phase 1B, the host kernel (tap) answered the AP's ND queries; under lockstep there is no IP stack behind the ghost STA
    → the PERMANENT entry for the AP's next-hop is now **mandatory**. In the reverse direction, the ghost STA sends IPv6
    packets arriving from Cooja directly to `apMac` without performing ND. The AP's multicast ND is not forwarded to the broker by the ghost (filtered).
- **ZMQ linkage:** ~~system lacks `libzmq3-dev`~~ → installed in Phase 2.0 (4.3.5, `zmq.h` + `zmq.hpp`); option 2 applies. Historical options:
  1. **Recommended:** build libzmq from source under `third_party/libzmq` with CMake (no sudo), cppzmq single header;
     `scripts/waf.sh` `CXXFLAGS_EXTRA += -I…/include`, `LINKFLAGS_EXTRA += -L…/lib -lzmq -Wl,-rpath,…`.
     (Since `wscript:721-743` does not read scratch sub-`wscript`s, linking is done via `*_EXTRA`.)
  2. If the user runs `sudo apt install libzmq3-dev`, use the system library directly.
  3. Fallback: plain TCP + line-JSON on the ns-3 side instead of ZMQ; a small TCP↔ZMQ adapter on the broker. (Only if 1 and 2 fail.)

## 7. Performance: Event-Driven Skipping (Phase 2.3, optional)

`READY.next_event_us` = timestamp of the next event in the client's queue (ns-3: custom `LockstepSimulatorImpl`
`PeekNext()`; Cooja: `EventQueue` has no peek → small patch `peekNextTime()` or skip). The broker can compute
`until = min(next_c, next_n, T+Δmax)` and enlarge Δ when no packets are in flight. **However**, due to 10 ms TSCH slots and
continuous timers on Cooja motes, the gain is limited; measure with fixed Δ first, then decide.

## 8. Implementation Plan (milestones)

| # | Work | Deliverable / acceptance criterion |
|---|---|---|
| 2.0 ✅ | Dependencies: system `libzmq3-dev` 4.3.5 (+`zmq.hpp`); `waf.sh` `LINKFLAGS_EXTRA=-Wl,--no-as-needed -lzmq` (bare `-lzmq` gets dropped by `--as-needed`); `scratch/zmq_smoke.cc` ✓. `scripts/fetch_deps.sh`: JeroMQ 0.6.0 + jnacl 1.0.0 (SHA-1 verified) → `third_party/jeromq/`; `JeromqSmoke.java` DEALER ↔ pyzmq ROUTER ✓ | building libzmq from source became unnecessary |
| 2.1 ✅ | `bridge/protocol.py` v2 + `sync_broker.py` (socketless `LockstepCore` + ZMQ `run()`; batched delivery, longest-prefix routing, delivery in the window containing t_rx, `late_us`, `--trace` JSONL / `--csv`) | `tests/test_sync_broker.py` 12 tests ✓ (bidirectional echo RTT = 2L+proc exact; same seed → trace byte-for-byte identical) |
| 2.2a ✅ | `bridge/fake_client.py` (discrete-event fake simulator: source / echo) | used in 2.1 tests |
| 2.2b ✅ | ns-3 `halow_lockstep_bridge.cc` (DefaultSimulatorImpl + Stop/Run, ZMQ C API DEALER, embedded mini JSON; ghost STA `Send` + promisc `RegisterProtocolHandler`) + `scripts/run_lockstep_fake.sh` | 10 s virtual / ~2.9 s wall: 10 000 windows, `now_mismatch=0`, `late=0`; uplink 84/84 (6 packets before assoc @1.509 s `MacTxDrop`), echo 67/84 (downlink loss rate matches Phase 1B, ~80%), RTT med 62 / p95 114 ms. Two runs: delivery trace, client log, ns-3 event log byte-for-byte identical |
| 2.3 ✅ (2.2c in design) | Cooja `halowbridge.LockstepBridgePlugin` (`contiki-side/cooja-lockstep/`, JeroMQ, `scripts/build_cooja_lockstep.sh`) + `contiki-side/scenarios/mvp_lockstep.csc` | `?P/!P` handshake without tunslip6 ✓; 60 s with fake ns-3 echo: 17/17 SLIP→broker, 17/17 echo injected, `late=0`, Cooja injection skew 0 µs |
| 2.4a ✅ | `scripts/run_lockstep.sh [sim_s] [run_dir]` (`NS3=real|fake`, `SEED`, `DELTA_US`, `LINK_US`) + `analysis/analyze_lockstep.py [--compare]` | 60 s virtual ≈ 22–23 s wall (≈2.7× faster than real time), no network namespace/sudo needed |
| 2.4b ✅ | Acceptance (seed=1 ×2, seed=2) | uplink PDR 17/17, echo 14/17 (losses on halow_downlink), RTT med 106 / p95 212 ms; **clock drift 0.0 ms** (scheduled t_rx − actual = 0 µs across 31 injections, 60 000 windows on all 3 sides, end 60 000 000 µs); **two seed=1 runs: delivery trace, Cooja events, ns-3 events, virtual csv byte-for-byte identical**; seed=2 differs on all four |
| 2.5 ✅ | Δ sweep Δ = L ∈ {0.5, 1, 2, 5} ms × seeds {1, 2, 3}, 60 s virtual (`analysis/sweep_delta.py`) | 12/12 runs OK, clock drift 0.0 ms and 0 late deliveries in every run; loop speed-up 2.1× / 3.8× / 6.7× / 12.7× real time; results in `analysis/results_delta_sweep.{csv,md}` |
| 2.6 | pcap beacon serialization patch, larger topologies, event-driven skip-ahead (§7) | open |
| 3A ✅ | YAML scenario generator (`configs/`, `scripts/generate_scenario.py`), multi-BR Cooja plugin, 1..63 ghost STAs with RAW groups / DTIM / slot duration, Energest + TSCH telemetry, per-STA MAC/PHY JSON | baseline identical to v0.1.0; 2 BR + 10 nodes + 2 STA: uplink 80/80, echo 78/80, drift 0.0 ms, two runs byte-identical |

## 9. Verified Source Locations and Risks

Verified (targeted reads): SLIP prefix handshake `tunslip6.c:239-262` (`?P` → `!P` + 8 bytes) and
`slip-bridge.c:74-87` (`!P` → `set_prefix_64`). Source scan findings:
Cooja main loop `Simulation.java:200-281`, no `EventQueue` peek; ns-3 `DefaultSimulatorImpl::Run` re-entrancy.

| Risk | Mitigation |
|---|---|
| Cooja shutdown hook does not wake recv during a blocked barrier | recv timeout + closing the socket in `closePlugin()` |
| Log text and SLIP frames arrive interleaved on the BR serial line | same classification as tunslip6; unit test (recorded byte stream) |
| Creating ns-3 `Ptr<Packet>` from another thread is unsafe | all I/O and injection on the main thread (guaranteed by the Stop/Run loop) |
| Ghost STA cannot respond to ND | PERMANENT ND entry on AP (from Phase 1B), fixed apMac toward Cooja |
| 60 000 rounds/60 s ZMQ overhead | measure first; increase Δ (together with L) or apply §7 skipping if needed |
| Cooja Java 25 toolchain / `-Werror` | plugin compiled separately, Cooja build untouched |
| Building libzmq without sudo | `third_party/libzmq` with CMake; otherwise TCP+JSON fallback (§6) |

### Phase 2.2b findings

- **Checksum:** scenario uses `ChecksumEnabled=true`; since UDP checksum is mandatory in IPv6, the fake client now generates
  valid checksums (cross-checked with scapy). Real Cooja packets already carry valid checksums.
- **Pre-association traffic:** `StaWifiMac::Enqueue` drops packets via `NotifyTxDrop` when not yet associated
  (`sta_tx_drop` counter). In real Cooja, RPL/TSCH convergence time (> 1.5 s) naturally masks this.
- **Half-open window:** a packet captured at exact `until` (same-timestamp event scheduled before the Stop event)
  is sent in the next READY with `t_tx=until`; the broker's `t_tx ∈ [T, until)` rule is preserved.
- **pcap determinism:** event/delivery traces are byte-for-byte identical, but in pcap only a few bytes of **S1G beacon** frames
  (frame control `0x1c`) vary from run to run (pointer-like values) → uninitialized field in the fork's beacon
  serialization. IPv6 data frames and timestamps are identical. Behavior is unaffected;
  the Phase 2.4 determinism check uses event/delivery traces instead of pcap (or a beacon patch as separate work).

### Phase 2.3–2.4 findings

- **Plugin loading:** Cooja `--config=<run>/cooja.user.properties` (`DEFAULT_PROJECTDIRS=contiki-side/cooja-lockstep`)
  → project `cooja.config` (`PLUGINS`, `JARFILES` = `lib/lockstep.jar` + JeroMQ + jnacl). Because `cooja.jar` targets Java 25 (class 69),
  the plugin is compiled with the JDK 25 that Gradle downloaded for Cooja; the Cooja build is untouched.
- **Transport:** because JeroMQ `ipc://` does not interoperate with libzmq, real runs use `tcp://127.0.0.1:<PORT>`.
- **Serial writes:** `ContikiRS232.writeArray` schedules bytes at the same virtual timestamp via `invokeSimulationThread`; since the command queue
  is drained before every event in the main loop, injection is deterministic and does not conflict with barrier blocking.
- **Network join:** TSCH/RPL join takes ~20 s (applications make their first transmission at ~20.6 s); an isolated 10 s test
  only verifies handshake/window mechanics, while packet flow is observed in a 60 s run.
- **Segments (seed=1):** TSCH uplink med 22 ms; bridge+HaLow uplink fixed 4.24 ms (L=1 ms + intra-RAW-slot
  transmission on an idle channel); HaLow downlink+bridge 10–110 ms (AP buffers for the sleeping STA until the next beacon/TIM);
  TSCH downlink med 28 ms. Downlink loss exhibits the same character as Phase 1B (fork RAW/TIM behavior).

### Phase 2.5 findings (Δ sweep)

| Δ = L (ms) | Windows | Speed-up total / loop (×) | Uplink PDR | Echo PDR | RTT median / p95 (ms) | Drift (ms) |
|---|---|---|---|---|---|---|
| 0.5 | 120000 | 1.69 / 2.13 | 57/57 | 53/57 | 114.4 / 239.4 | 0.0 |
| 1 | 60000 | 2.61 / 3.80 | 57/57 | 53/57 | 114.4 / 246.7 | 0.0 |
| 2 | 30000 | 3.75 / 6.73 | 57/57 | 54/57 | 121.4 / 346.7 | 0.0 |
| 5 | 12000 | 4.97 / 12.68 | 57/57 | 55/57 | 130.4 / 266.7 | 0.0 |

- **Cost:** wall time of the lockstep loop is dominated by the per-window round trip: 0.23 ms per window at Δ = 0.5 ms,
  0.26 ms at 1 ms, 0.30 ms at 2 ms and 0.39–0.40 ms at 5 ms (more simulated work per window). The fixed start-up cost
  (Gradle/JVM, firmware check, ns-3 set-up) is 6.7–8.3 s per run and dominates the total speed-up at large Δ.
- **Exactness:** with Δ = L there are never late deliveries, and every injection happens at exactly its scheduled `t_rx`
  for all Δ; the clock drift is 0.0 ms in all 12 runs.
- **Model sensitivity:** L = 0.5 ms and L = 1 ms produce different traces, yet 51 of the 53 RTT samples are identical
  (the other two, one in seed 1 and one in seed 2, are exactly 30 ms longer at L = 1 ms). Tracing one packet shows why
  most are unchanged: the 0.5 ms earlier uplink arrival is absorbed by the AP waiting for the sleeping STA's next
  beacon/TIM, and the remaining 0.5 ms by the TSCH slot grid, so the echo reaches the node at the same virtual instant;
  occasionally the shift crosses such a boundary and the packet waits for the next opportunity.
  From L = 2 ms the extra delay starts to cross slot/beacon boundaries and the RTT median rises (121 → 130 ms at 5 ms).
  The echo PDR differences between Δ values come from the same downlink timing effect (1–4 HaLow downlink losses per
  57 packets) and are within seed-to-seed variation at this sample size.
- **Reproducibility check:** the Δ = 1 ms, seed = 1 run of the sweep (after the English translation of all sources) is
  byte-identical in trace, Cooja events, ns-3 events and virtual CSV to the Phase 2.4 acceptance run, so the
  translation changed no behavior.

### Phase 3A findings (scenario engine, multi-STA, telemetry)

- **Generator equivalence:** `configs/default.yaml` renders the same Cooja network as the Phase 2 template (mote ids,
  positions, radio medium, plugin configuration), and ns-3 receives the Phase 2 defaults. The seed = 1 run is
  byte-identical to the v0.1.0 run in the delivery trace, the ns-3 events and the virtual CSV; the Cooja event log
  differs only by the new `APP ENERGEST` / `APP TSCH` lines. The telemetry does not perturb the simulation. A 10 s
  fake-Cooja run against the multi-STA ns-3 binary is byte-identical to the Phase 2.2 run.
- **Multiple border routers:** one Cooja client announces all BR prefixes in `HELLO`; the broker needs no change
  (longest-prefix routing already supported several prefixes per client). The plugin answers each BR's `?P` with its
  own prefix and injects deliveries by destination prefix.
- **Multiple ghost STAs:** packets from the broker are sent by the STA that serves their source subnet. The first
  attempt routed further subnets with network routes via the STA link-local address; the AP then answered from
  `fe80::` (in this ns-3 version, non-default routes select the source address from the gateway), BR 2 received the
  echoes but RPL did not forward them (echo 0/38 in cluster 2). Using an on-link global next hop (EUI-64 of the STA in
  the AP prefix, PERMANENT ND entry) fixed it.
- **Multi-gateway result (seed 1, 60 s):** uplink 80/80, echo 78/80; both losses are HaLow downlink final failures of
  STA 2 (25 retries, 2 final failures), matching the per-STA counters. RTT median 401 ms / p95 1.46 s, dominated by
  TSCH (uplink median 66 ms, p95 1.36 s; downlink median 70 ms, p95 0.81 s) with slotframe length 7 and five nodes per
  shared cell; HaLow uplink median 4.9 ms, p95 50 ms (each STA owns half of the beacon interval as RAW slot).
- **Energy:** Cooja native motes account radio TRANSMIT/LISTEN in Energest, but not MCU low-power modes (CPU equals the
  total time, LPM stays 0); the analysis therefore reports radio duty cycle and radio energy and flags the MCU part.
  Radio duty cycle per node: baseline 10.1–53.2 %, multi-gateway 4.5–11.5 %. The 53.2 % node is node 4 (two hops),
  associated to TSCH but not yet joined to RPL at 50 s; its first packet leaves at 56 s, so it contributes one of the
  17 baseline packets.
- **Parameter check:** a 3-STA, 2 MHz, DTIM 3, two-RAW-group, 20.42 ms slot, 64-byte payload, slotframe 17 scenario
  ran with all values applied (650 kbit/s MCS, RAW layout `1-2x2;3-3x1`, 112-byte IPv6 packets, drift 0.0 ms). The
  STA without a border router only associates and sleeps.
