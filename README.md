# cooja-halow-bridge

**Deterministic co-simulation of Contiki-NG/Cooja (IEEE 802.15.4 TSCH + RPL) and ns-3 IEEE 802.11ah (Wi-Fi HaLow).**

A TSCH/RPL low-power mesh simulated in Cooja is connected through its border router to an 802.11ah station simulated in
ns-3. Packets cross the two simulators as real IPv6 datagrams, and both simulators advance in lockstep through a small
ZeroMQ broker, so a run is independent of host load, needs no root privileges, and is reproducible byte for byte for a
given seed.

> Status: v0.1.0, research prototype. One border router, three TSCH nodes, one 802.11ah AP and one STA.

## Architecture

```
 Cooja (Contiki-NG, virtual time)                 sync_broker.py                ns-3-802.11ah (virtual time)
 ┌───────────────────────────────┐          ┌──────────────────────┐        ┌──────────────────────────────────┐
 │ TSCH nodes ── RPL ── BR mote  │  serial  │ ZeroMQ ROUTER        │ ZeroMQ │ ghost STA ── RAW/TIM ── AP        │
 │  (UDP telemetry)   (SLIP, ?P) │◄────────►│ windows [T, T+Δ)     │◄──────►│ WifiNetDevice::Send  │ IPv6 UDP │
 │ LockstepBridgePlugin (JeroMQ) │  DEALER  │ IPv6 prefix routing  │ DEALER │ promisc capture      │ echo     │
 │  barrier at every T+Δ         │          │ t_rx = t_tx + L      │        │ Stop/Run to T+Δ                  │
 └───────────────────────────────┘          └──────────────────────┘        └──────────────────────────────────┘
        fd00::/64                                                                      fd01::/64
```

1. Each client says `HELLO {name, proto: 2, prefixes}`.
2. The broker sends `ADVANCE {until_us = T+Δ, pkts}` to every client. Each simulator runs its own events in the
   half-open window `[T, T+Δ)` and returns `READY {t_us = T+Δ, pkts}` with the IPv6 packets it emitted.
3. The broker routes every packet by longest-prefix match on the IPv6 destination, delays it by the link delay `L`
   (`t_rx = t_tx + L`) and delivers it in the `ADVANCE` of the window that contains `t_rx`, in a deterministic order.
   With `Δ ≤ L` a packet can never arrive in the past (conservative synchronization: zero causality errors).

The Cooja side replaces `tunslip6`: the plugin answers the border router's `?P` prefix request, deframes SLIP and
injects deliveries back as SLIP. The ns-3 side replaces `TapBridge`: a ghost STA without an IP stack injects packets
into the 802.11ah RAW link and captures the AP's unicast replies. Design details: [`docs/lockstep_design.md`](docs/lockstep_design.md),
architecture and measurements: [`docs/architecture.md`](docs/architecture.md).

## Results

### Real time (Phase 1B) vs. lockstep (Phase 2)

60 s scenario, 3 TSCH nodes, 1 MHz S1G channel, single RAW group. Phase 1B coupled both simulators to the wall clock
(`RealtimeSimulatorImpl` + `TapBridge`, Cooja speed limit 1.0, tunslip6) inside an unprivileged network namespace.

| | Real time (Phase 1B, 2 runs) | Lockstep (Phase 2, Δ = L = 1 ms, seeds 1–3) |
|---|---|---|
| Clock drift | −1987 ms over 62.6 s (two host stalls of 460 ms and 1836 ms); ns-3 fell behind by 342 ms at the same moment | **0.0 ms** in every run (measured: every injection at exactly its scheduled `t_rx`, identical window count and end time on all three processes) |
| Reproducibility | none | **byte-identical** delivery trace, Cooja events, ns-3 events and virtual CSV for the same seed |
| Privileges | `unshare` user/net namespace, tun/tap | none (local TCP only) |
| Wall time for 60 s | ≥ 60 s (bound to real time) | 22.6–23.4 s |
| Uplink PDR | 25/25, 25/25 | 57/57 |
| End-to-end echo PDR | 21/25, 19/25 | 53/57 |
| RTT | avg 274 / 172 ms, p95 722 / 263 ms | median 114.4 ms, p95 246.7 ms |

The two columns are not a like-for-like comparison of the network: the real-time RTTs include host scheduling
artifacts (which is the motivation for lockstep), and the TSCH join time, hence the number of packets per run,
differs between the setups. In both, the losses are dominated by the 802.11ah downlink (plus a few TSCH downlink
losses in real time): a reply that misses the sleeping STA's TIM/RAW opportunity is retried and dropped.

### Δ sweep (Phase 2.5)

`L = Δ`, seeds 1, 2, 3, 60 s virtual each (`analysis/sweep_delta.py`, per-run data in
[`analysis/results_delta_sweep.csv`](analysis/results_delta_sweep.csv)). "Loop" speed-up excludes the 6.7–8.3 s
start-up (Gradle/JVM, firmware check, ns-3 set-up).

| Δ = L (ms) | Windows | Speed-up total (×) | Speed-up loop (×) | Uplink PDR | Echo PDR | RTT median (ms) | RTT p95 (ms) | Clock drift (ms) | Late deliveries |
|---|---|---|---|---|---|---|---|---|---|
| 0.5 | 120000 | 1.69 | 2.13 | 57/57 (100.0%) | 53/57 (93.0%) | 114.4 | 239.4 | 0.0 | 0 |
| 1 | 60000 | 2.61 | 3.80 | 57/57 (100.0%) | 53/57 (93.0%) | 114.4 | 246.7 | 0.0 | 0 |
| 2 | 30000 | 3.75 | 6.73 | 57/57 (100.0%) | 54/57 (94.7%) | 121.4 | 346.7 | 0.0 | 0 |
| 5 | 12000 | 4.97 | 12.68 | 57/57 (100.0%) | 55/57 (96.5%) | 130.4 | 266.7 | 0.0 | 0 |

The window size trades speed for model fidelity: `L` is part of the modelled path, so larger values shift packets
across TSCH slot and 802.11ah beacon boundaries and raise the RTT, while `L ≤ 1 ms` is mostly absorbed by those
boundaries (51 of 53 RTT samples are identical between L = 0.5 ms and L = 1 ms). With 17–22 packets per run, the PDR
differences between Δ values are within seed-to-seed variation.

## Quick start

Tested on Ubuntu 24.04 (WSL2) with GCC 13, Python 3.12, OpenJDK 21 and the JDK 25 toolchain that Cooja's Gradle build
provisions.

```bash
# 0. System packages
sudo apt-get install build-essential python3-venv libzmq3-dev openjdk-21-jdk git

# 1. This repository and its Python environment
git clone https://github.com/aykhan28/cooja-halow-bridge.git && cd cooja-halow-bridge
python3 -m venv .venv && .venv/bin/pip install pyzmq scapy pytest

# 2. Pinned third-party sources (cloned into third_party/, never committed)
git clone https://github.com/contiki-ng/contiki-ng.git third_party/contiki-ng
git -C third_party/contiki-ng checkout "$(cat contiki-side/BASE_COMMIT)"
git -C third_party/contiki-ng submodule update --init --recursive
git clone https://github.com/imec-idlab/IEEE-802.11ah-ns-3.git third_party/ns-3-802.11ah
git -C third_party/ns-3-802.11ah checkout "$(cat ns3-side/patches/BASE_COMMIT)"
git -C third_party/ns-3-802.11ah apply "$PWD/ns3-side/patches/0001-py3-gcc13-build-fixes.patch"

# 3. Build
(cd third_party/contiki-ng/tools/cooja && ./gradlew jar)            # Cooja
scripts/waf.sh configure --enable-examples --enable-tests            # ns-3 (Python 3 / GCC 13 shims, libzmq link flags)
scripts/waf.sh build > logs/build-ns3.log 2>&1
scripts/fetch_deps.sh                                                # JeroMQ 0.6.0 + jnacl 1.0.0 (SHA-1 verified)
scripts/build_cooja_lockstep.sh                                      # Cooja plugin + self-test

# 4. Test and run
.venv/bin/python -m pytest -q tests                                  # broker / protocol tests
scripts/run_lockstep.sh 60 logs/run-a                                # broker + Cooja + ns-3, 60 s virtual
SEED=1 scripts/run_lockstep.sh 60 logs/run-b
.venv/bin/python analysis/analyze_lockstep.py logs/run-a --compare logs/run-b --pretty
```

`scripts/run_lockstep.sh` options (environment): `NS3=real|fake` (fake = Python echo client instead of ns-3),
`SEED`, `DELTA_US`, `LINK_US`, `PORT`, `TIMEOUT_S`. The Δ sweep is `analysis/sweep_delta.py --deltas 0.5 1 2 5 --seeds 1 2 3`.
The Phase 1B real-time pipeline is still available as `scripts/run_all.sh` (requires tshark and unprivileged user namespaces).

## Repository layout

| Path | Contents |
|---|---|
| `bridge/` | `sync_broker.py` (lockstep broker, protocol v2), `protocol.py`, `fake_client.py` (discrete-event fake simulator), `tap_router.py` (Phase 1B host routing) |
| `contiki-side/` | Contiki-NG applications, Cooja scenarios and the Java lockstep plugin ([README](contiki-side/README.md)) |
| `ns3-side/` | ns-3 scenarios (`halow_lockstep_bridge.cc`, `halow_tap_bridge.cc`), fork patch and build shims ([README](ns3-side/README.md)) |
| `scripts/` | build, dependency and run orchestration scripts |
| `analysis/` | run analyzers, Δ sweep and committed results ([README](analysis/README.md)) |
| `tests/` | pytest suite for the broker and protocol |
| `docs/` | architecture, lockstep design and measurement findings |

## Fixes to the ns-3-802.11ah fork

The imec fork predates Python 3 and GCC 13 and had not been used with IPv6 traffic through an AP. Everything needed is
in one patch against the pinned commit, `ns3-side/patches/0001-py3-gcc13-build-fixes.patch`, plus scenario-level
workarounds:

| Problem | Effect | Fix |
|---|---|---|
| `ApWifiMac::ForwardDown` searched the AID table for IPv6 multicast (`33:33:..`) destinations without a bound | ns-3 hung at t = 0 on the first ND packet | treat group addresses as group (`IsGroup()`), bounds-checked AID lookup (patch) |
| `EdcaTxopN` dereferenced `m_sleepList.find()` at `end()` | undefined behavior for group / unknown destinations | guard the lookup (patch) |
| The AP derives the AID from the lower 13 bits of the STA MAC | a STA whose AID is outside the RAW group never transmits | STA MAC `02:00:00:00:00:01` → AID 1, matching RAW group [1..1] |
| `Ipv6Interface` does not add the link-local address for `Mac48Address` devices | ND fails and an assertion aborts on the first link-local NA | the scenario adds the AP link-local address explicitly |
| A TIM-sleeping STA misses the AP's multicast Neighbor Solicitations | echo replies stall in ND | AP default route via the STA link-local with a PERMANENT ND entry (mandatory in lockstep, where the ghost STA has no IP stack) |
| Python 2 build system, GCC 13 errors | waf and several modules do not build | Python 3 port of 5 build scripts, `imp`/`'rU'` shims, PEP 479 fix in waflib, C++ fixes (`delete[]`, missing returns, ...) |

Known limitation: the fork serializes some S1G beacon fields uninitialized, so pcaps differ between identical runs in
those bytes only; determinism is therefore judged on the event and delivery traces.

## Citing

If you use this software in academic work, please cite it as:

```bibtex
@software{cooja_halow_bridge_2026,
  author  = {aykhan28},
  title   = {cooja-halow-bridge: Deterministic Lockstep Co-Simulation of Contiki-NG/Cooja TSCH and ns-3 IEEE 802.11ah},
  year    = {2026},
  version = {0.1.0},
  url     = {https://github.com/aykhan28/cooja-halow-bridge},
  license = {MIT}
}
```

This project builds on [Contiki-NG](https://github.com/contiki-ng/contiki-ng) and the imec
[IEEE 802.11ah ns-3 module](https://github.com/imec-idlab/IEEE-802.11ah-ns-3); please also cite those projects as
requested by their authors.

## License

MIT, see [`LICENSE`](LICENSE). Third-party sources under `third_party/` keep their own licenses and are not part of
this repository.
