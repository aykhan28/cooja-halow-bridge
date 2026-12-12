# cooja-halow-bridge

**Deterministic co-simulation of Contiki-NG/Cooja (IEEE 802.15.4 TSCH + RPL) and ns-3 IEEE 802.11ah (Wi-Fi HaLow).**

A TSCH/RPL low-power mesh simulated in Cooja is connected through its border router to an 802.11ah station simulated in
ns-3. Packets cross the two simulators as real IPv6 datagrams, and both simulators advance in lockstep through a small
ZeroMQ broker, so a run is independent of host load, needs no root privileges, and is reproducible byte for byte for a
given seed.

> Status: research prototype. v0.1.0: one border router, three TSCH nodes, one 802.11ah AP and one STA.
> Phase 3A: scenarios from YAML, 1–8 border routers with separate IPv6 prefixes, 1–63 ghost STAs in RAW groups,
> and per-node Energest / per-STA MAC telemetry.
> Phase 3B: a deterministic cross-layer control channel (`CTRL`), an optional Sub-1 GHz HaLow/TSCH
> coexistence model driven by ns-3's real HaLow TX timeline, and an experiment-matrix and plotting pipeline.
> Phase 3C: the control loop is closed inside Cooja — the border router applies interference-aware channel
> blacklists to the live TSCH hopping sequence and TSCH senders align their uplink to the HaLow RAW phase — and every
> run builds its firmware in a private directory.
> v0.2.0 (Phase 4A): combined closed-loop ablation (blacklisting + RAW phase alignment), ready-to-run example scenarios
> ([`configs/README.md`](configs/README.md)) and upstream contribution packages for the ns-3 802.11ah fork
> ([`docs/upstream_contributions/`](docs/upstream_contributions/)).
> Phase 4B: publication-grade benchmark — 10-seed ablation, node scalability up to 50 TSCH nodes, traffic-load sweep
> and Energest radio duty cycle with 95 % confidence intervals ([`docs/benchmark_results.md`](docs/benchmark_results.md)).

## Features

| Area | What you get |
|---|---|
| Lockstep co-simulation | Cooja and ns-3 advance in virtual-time windows `[T, T+Δ)` through a ZeroMQ broker; zero clock drift and byte-identical reruns for a seed |
| Multi-gateway networks (3A) | 1–8 border routers, each an RPL root with its own IPv6 prefix, served by 1–63 802.11ah ghost STAs in RAW groups |
| YAML scenario generator (3A) | one file → Cooja `.csc`, ns-3 and broker arguments, Contiki compile-time header; star, grid, random-disk or manual topologies |
| Telemetry (3A) | per-node Energest radio duty cycle and energy, TSCH/RPL state, per-STA HaLow MAC/PHY statistics |
| Cross-layer control API (3B) | `CTRL` records between simulators and broker (HaLow TX timeline, beacon/RAW configuration, traffic periods, channel blacklists), routed deterministically at window boundaries; legacy clients unaffected |
| Sub-1 GHz coexistence (3B) | HaLow vs. 802.15.4g TSCH spectral/temporal overlap on the border router's hop, seeded PER, optional channel-blacklist feedback |
| Closed loop in Cooja (3C) | Cooja plugin with `caps:["ctrl"]`: channel blacklists become a cluster-wide, ASN-synchronized TSCH hopping-sequence switch; border-router telemetry (`tsch_hopping`, `br_status`) feeds the coexistence model; optional HaLow beacon/RAW phase alignment of TSCH uplink (`cross_layer_sync`) |
| Per-run build isolation (3C) | `<run_dir>/firmware/`: private copy of the Contiki apps and its `scenario-conf.h`; runs with different compile-time values never overwrite each other |
| Benchmarks and figures (3B) | `run_matrix.py` (scenarios × seeds → CSV) and `plot_results.py` (segment latency, RTT CDF, per-node duty cycle and PDR as PDF/PNG) |
| CI | GitHub Actions: pyflakes, pytest (broker, protocol, CTRL, coexistence, closed loop, generator, analysis), generator and shell checks |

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

4. Optionally (Phase 3B), clients announce `caps: ["ctrl"]` and exchange `CTRL` records (e.g. ns-3's HaLow PHY TX
   timeline). The broker routes them at the window boundary in `(t_us, sender, index)` order and delivers them in the
   next `ADVANCE`; records addressed to `broker` drive the coexistence model ([`docs/cross_layer.md`](docs/cross_layer.md)).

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

### Multi-gateway scenario (Phase 3A)

Both scenarios are generated from YAML (`configs/`), seed 1, Δ = L = 1 ms, 60 s virtual time. The baseline is the
v0.1.0 network; the multi-gateway scenario has two TSCH clusters (5 nodes each on a 30 m grid, slotframe length 7),
each with its own border router and IPv6 prefix, served by its own ghost STA in its own RAW group.

| | `default.yaml` (1 BR, 3 nodes, 1 STA) | `multi_gw_10n.yaml` (2 BR, 10 nodes, 2 STA) |
|---|---|---|
| Uplink PDR | 17/17 | 80/80 |
| End-to-end echo PDR | 14/17 | 78/80 (cluster 1: 42/42, cluster 2: 36/38) |
| RTT median / p95 | 105.9 / 211.7 ms | 401.4 / 1461.9 ms |
| Clock drift, late deliveries | 0.0 ms, 0 | 0.0 ms, 0 |
| Reproducibility | identical to the v0.1.0 run (trace, ns-3 events, virtual CSV) | two runs byte-identical |
| TSCH radio duty cycle per node | 10.1–53.2 % (median 15.9 %) | 4.5–11.5 % (median 5.7 %) |
| HaLow STA: downlink retries / final failures | 26 / 3 | STA 1: 0 / 0, STA 2: 25 / 2 |
| HaLow STA sleep ratio | 92.6 % | 85.1 %, 89.2 % |
| Wall time | 28 s (includes the firmware rebuild for the new header) | 23–24 s |

Every echo loss is a HaLow downlink final failure, and the STA counters match the end-to-end losses exactly.
The longer slotframe (7 instead of 3) shares one minimal-schedule cell among more nodes, so the radio duty cycle
drops while the TSCH segments dominate the RTT (uplink median 66 ms, p95 1.36 s). The 53 % duty cycle in the baseline
is node 4, the two-hop node: it is associated to TSCH but has not joined RPL at 50 s and sends its first
packet at 56 s (one of the 17). Cooja native motes model radio states but not MCU low-power modes, so energy is reported for the radio
(CC2420-class currents from the scenario's `energy_model`).

### Cross-layer control and Sub-1 GHz coexistence (Phase 3B)

Experiment matrix: four scenarios × seeds 1–3, 120 s virtual time each, Δ = L = 1 ms
(`analysis/run_matrix.py`, summary in [`analysis/results_matrix.csv`](analysis/results_matrix.csv)). The coexistence
scenarios are the baseline network with the coexistence model on: 16 TSCH channels (915 MHz band, 200 kHz), two of which
(20, 24) overlap the 1 MHz HaLow channel, HaLow activity taken from ns-3's real AP/STA PHY TX timeline over `CTRL`, 30 %
background HaLow load, PER 0.9 on overlap.

| Totals over 3 seeds | Baseline | Coexistence, PER | Coexistence, blacklist | Multi-gateway |
|---|---|---|---|---|
| Uplink at the AP / echo received | 165/165, 150/165 | 157/165, 147/165 | 158/165, 148/165 | 596/596, 586/596 |
| Losses on the BR's TSCH hop (coexistence, uplink + downlink) | – | 8 + 2 | 7 + 2 | – |
| Other losses (HaLow downlink final failures) | 15 | 8 | 8 | 10 |
| TSCH hops checked / overlapping (time and frequency) | – | 314 / 10 | 315 / 9 | – |
| Channels blacklisted | – | – | channel 20 at 110.3 s (seed 3) | – |
| `CTRL` records from ns-3 (`halow_config` + `halow_tx`) | – | 4242 | 4246 | – |
| RTT median / p95 (pooled) | 133.7 / 396.7 ms | 134.4 / 456.7 ms | 133.7 / 456.7 ms | 480.9 / 1743.9 ms |
| Clock drift | 0.0 ms | 0.0 ms | 0.0 ms | 0.0 ms |

* With both Phase 3B features off, a 60 s seed 1 baseline run is byte-identical to the Phase 3A run (delivery trace,
  Cooja events, ns-3 events, virtual CSV). With them on, a rerun is byte-identical including `ctrl_trace.jsonl`.
* Every coexistence loss is attributed by the analysis to the border router's TSCH hop
  (`coexistence_tsch_uplink/downlink`); dropping packets also changes later HaLow contention, which is why the HaLow
  downlink failures differ from the baseline.
* With three nodes sending every 5 s, the blacklist threshold (3 overlaps) is reached late or not at all in 120 s,
  so blacklisting changes little here; the feedback loop is exercised directly by `tests/test_interference.py`.

Figures (PDF and 300 dpi PNG in [`docs/figures/`](docs/figures/), regenerated with `analysis/plot_results.py`):

| Segment latency decomposition | RTT CDF |
|---|---|
| ![Mean latency per segment](docs/figures/fig_segment_latency.png) | ![RTT CDF](docs/figures/fig_rtt_cdf.png) |

![Per-node radio duty cycle and echo PDR](docs/figures/fig_node_energy_pdr.png)

In the multi-gateway network the TSCH segments dominate (uplink 370 ms, downlink 220 ms mean of 674 ms) because ten
nodes share the minimal-schedule cell of a 7-slot slotframe. The HaLow uplink takes 4 ms in the baseline and 16 ms
with two STAs sharing the beacon interval as RAW slots; the HaLow downlink takes 61–69 ms in every scenario, since
the AP buffers each echo for the dozing STA until it wakes up again. Node 4 of the baseline (two hops) has the highest duty
cycle because it keeps listening until it joins RPL.

### Closed loop in Cooja (Phase 3C) and combined ablation (Phase 4A)

Matrix: four scenarios × seeds 1–3, 120 s virtual time each, Δ = L = 1 ms (`configs/closed_loop_*.yaml`, summary in
[`analysis/results_closed_loop.csv`](analysis/results_closed_loop.csv)): six TSCH nodes sending every 2 s over eight
radio channels, two of which overlap the HaLow channel, 50 % background HaLow load, two STAs in RAW slots.

| Mean over 3 seeds | Baseline | (a) Blacklisting | (b) RAW phase align | (c) Combined |
|---|---|---|---|---|
| Echo PDR | 71.8 % | 95.1 % | 68.5 % | **95.7 %** |
| Coexistence drops per run | 77.3 | **6.0** | 86.3 | 6.7 |
| HaLow latency (uplink + downlink), mean | 113.6 ms | 112.6 ms | **104.0 ms** | 107.0 ms |
| HaLow uplink / downlink, median | 8.8 / 104.6 ms | 6.6 / 98.8 ms | **4.2 / 90.6 ms** | **4.2** / 92.0 ms |
| TSCH uplink, median | **47.9 ms** | 66.2 ms | 59.3 ms | 88.3 ms |
| RTT mean (pooled p95) | 412 ms (1249) | 613 ms (2758) | **397 ms (1050)** | 475 ms (1349) |
| Clock drift | 0.0 ms | 0.0 ms | 0.0 ms | 0.0 ms |

![Closed-loop ablation: baseline, blacklisting, RAW phase alignment and both combined](docs/figures/closed_loop_fig_closed_loop.png)

* Blacklisting removes both overlapping channels in every seed (two cluster-wide switches, each applied by all motes
  at the same ASN) and cuts coexistence losses by 92 %. More delivered packets also means more queued ones: seed 2,
  whose network forms late, has a mean RTT of 1082 ms against 334/424 ms for the other seeds.
* RAW phase alignment makes TSCH uplink reach the bridge late inside its STA's RAW slot: the HaLow uplink median
  halves and the echo leaves the AP earlier, at the price of a hold on the TSCH side (mean 44 ms; TSCH uplink median +11 ms).
  Because it also aligns the border router's hop with HaLow airtime, it raises coexistence losses when overlapping
  channels are still in use.
* Combined, the two protections compose: blacklisting keeps coexistence losses at 6.7 per run, so the aligned hop no
  longer collides with HaLow, and echo PDR is the highest and most stable of the four conditions (95.4–96.2 %), with
  the HaLow uplink median of phase alignment. The TSCH costs add up, however (TSCH uplink median 88 ms), so the
  combination suits delivery-critical traffic; recovering TSCH latency needs more than the single shared cell of the
  minimal schedule.
* Reruns are byte-identical (including `ctrl_trace.jsonl`); with Phase 3C features off a run is byte-identical to
  Phase 3B. Details, the control-frame format and the timing design are in
  [`docs/cross_layer.md`](docs/cross_layer.md#5-phase-3c-closed-loop-inside-cooja).

### Publication benchmark (Phase 4B)

100 runs of 120 s, four at a time (`analysis/run_publication_matrix.py --workers 4`, 52 min). Full report, tables,
significance tests and limitations: [`docs/benchmark_results.md`](docs/benchmark_results.md).

| Mean ± 95 % CI | Baseline | (a) Blacklisting | (b) RAW phase align | (c) Combined |
|---|---|---|---|---|
| Echo PDR, 6 nodes, 10 seeds | 71.6 ± 3.1 % | **95.5 ± 0.8 %** | 66.9 ± 1.9 % | 94.5 ± 0.9 % |
| RTT median | **253 ± 34 ms** | 293 ± 38 ms | 305 ± 40 ms | 347 ± 64 ms |
| Radio duty cycle, steady state | 10.08 ± 0.02 % | 10.14 ± 0.05 % | 10.06 ± 0.02 % | 10.15 ± 0.04 % |

* **Scalability (N = 10, 25, 50, 5 seeds).** Combined keeps echo PDR at 86–91 % against 68–74 % for Baseline. A
  single minimal-schedule TSCH cell collapses beyond about 12 one-hop senders, so the dense configurations
  (`configs/scale_*.yaml`) use one border router and HaLow STA, each with its own RAW group, per cluster of up to
  13 nodes.
* **Traffic load (2–20 s interval).** The closed-loop gain falls from +25 PDR points at 2 s to +3 at 20 s:
  blacklisting has a fixed learning cost of about 6 interference drops per run.
* **Energest.** The radio duty cycle is dominated by idle listening in the shared cell (about 10 % in steady state
  for every condition). Transmit time is 0.1–0.5 %.

![Publication benchmark: 10-seed ablation](docs/figures/pub_fig1_ablation.png)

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
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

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
.venv/bin/python -m pytest -q tests                                  # broker, protocol and generator tests
scripts/run_lockstep.sh "" logs/run-a                                # configs/default.yaml: broker + Cooja + ns-3
scripts/run_lockstep.sh "" logs/run-b
.venv/bin/python analysis/analyze_lockstep.py logs/run-a --compare logs/run-b --pretty
CONFIG=configs/multi_gw_10n.yaml scripts/run_lockstep.sh "" logs/run-multi
CONFIG=configs/coexistence.yaml scripts/run_lockstep.sh "" logs/run-coex        # Phase 3B coexistence model
CONFIG=configs/closed_loop_blacklist.yaml scripts/run_lockstep.sh "" logs/run-bl  # Phase 3C closed loop
CONFIG=configs/example_industrial_closed_loop.yaml scripts/run_lockstep.sh "" logs/run-industrial  # examples

# 5. Experiment matrix and figures (Phase 3B)
.venv/bin/python analysis/run_matrix.py configs/default.yaml configs/coexistence.yaml \
    configs/coexistence_blacklist.yaml configs/multi_gw_10n.yaml --seeds 1 2 3 --duration-s 120 \
    --out logs/matrix-3b --csv analysis/results_matrix.csv
.venv/bin/python analysis/plot_results.py analysis/results_matrix.csv --out docs/figures

# 6. Phase 3C/4A closed-loop ablation (baseline, blacklisting, RAW phase alignment, both combined)
.venv/bin/python analysis/run_matrix.py configs/closed_loop_baseline.yaml configs/closed_loop_blacklist.yaml \
    configs/closed_loop_sync.yaml configs/closed_loop_combined.yaml --seeds 1 2 3 --duration-s 120 \
    --out logs/matrix-3c --csv analysis/results_closed_loop.csv --port 5620
.venv/bin/python analysis/plot_results.py analysis/results_closed_loop.csv --out docs/figures --prefix closed_loop_ \
    --labels closed_loop_baseline=Baseline closed_loop_blacklist=Blacklisting "closed_loop_sync=RAW Phase Align" \
    closed_loop_combined=Combined --ablation closed_loop_baseline closed_loop_blacklist closed_loop_sync \
    closed_loop_combined

# 7. Phase 4B publication matrix (10-seed ablation, N = 10/25/50, traffic sweep; ~52 min with 4 workers)
.venv/bin/python analysis/run_publication_matrix.py --workers 4 --out logs/pub
cp logs/pub/runs.csv analysis/pub_runs.csv
.venv/bin/python analysis/pub_stats.py analysis/pub_runs.csv && .venv/bin/python analysis/plot_publication.py analysis/pub_runs.csv
```

`scripts/run_lockstep.sh [sim_s] [run_dir]` options (environment): `CONFIG` (YAML scenario, default
`configs/default.yaml`), `NS3=real|fake` (fake = Python echo client instead of ns-3), `SEED`, `DELTA_US`, `LINK_US`
(override the YAML values), `SET` (space-separated `section.key=value` generator overrides), `PORT`, `TIMEOUT_S`. The Δ sweep is `analysis/sweep_delta.py --deltas 0.5 1 2 5 --seeds 1 2 3`.
The Phase 1B real-time pipeline is still available as `scripts/run_all.sh` (requires tshark and unprivileged user namespaces).

## Scenario configuration

One YAML file describes a run; `scripts/generate_scenario.py` renders it into the Cooja `.csc`, the ns-3 and broker
arguments, a resolved `scenario.json`, and a run-private firmware directory `<run_dir>/firmware/` (a copy of
`contiki-side/apps` with the Contiki compile-time header `scenario-conf.h`).
`scripts/run_lockstep.sh` calls it for every run, so no `.csc` or C++ constant is edited by hand.

| Section | Keys |
|---|---|
| `simulation` | `duration_s`, `delta_ms`, `link_delay_ms` (Δ ≤ L enforced), `seed` (Cooja), `ns3_rng_run` |
| `tsch_network` | `num_nodes`, `num_border_routers`, `topology` (`star`, `grid`, `random_disk`, `manual` + `positions`), `tx_range_m`, `interference_range_m`, `star_radius_m`, `grid_spacing_m`, `disk_radius_m`, `topology_seed`, `slotframe_length`, `traffic_interval_s`, `payload_bytes`, `telemetry_interval_s`, `hopping_sequence` (3C: IEEE 802.15.4 channels, null = channel 20), `eb_period_s` (3C) |
| `halow_network` | `num_stas`, `channel_mhz` (1, 2), `beacon_interval_ms`, `dtim_period`, `raw_groups`, `raw_slot_duration_ms` (`auto` or ms), `distance_m` |
| `energy_model` | `voltage_v`, `current_ma` (`tx`, `listen`, `cpu`, `lpm`, `deep_lpm`) for the analysis |
| `cross_layer` (3B/3C) | `enabled`: ns-3 HaLow TX telemetry over `CTRL` and the broker's `ctrl_trace.jsonl`; 3C: `cooja_ctrl`, `tsch_blacklist`, `cross_layer_sync`, `hop_switch_lead_ms`, `sync_guard_us`, `sync_window_us`, `sync_max_wait_ms` ([details](docs/cross_layer.md#5-phase-3c-closed-loop-inside-cooja)) |
| `coexistence` (3B) | `enabled`, `mode` (`per`, `blacklist`), `seed`, `halow_activity` (`ns3`, `model`), `halow_center_mhz`, `tsch_ch0_mhz`, `tsch_channel_spacing_mhz`, `tsch_channel_bw_mhz`, `tsch_hopping_sequence`, `tsch_timeslot_us`, `tsch_tx_offset_us`, `tsch_frame_us`, `beacon_airtime_us`, `beacon_phase_us`, `background_load`, `data_rate_kbps`, `preamble_us`, `per_overlap`, `per_base`, `blacklist_threshold` ([details](docs/cross_layer.md)) |

Border routers are motes 1..B and senders B+1..B+N. Senders are split into B contiguous clusters, each laid out
around its border router, and clusters are placed further apart than the interference range, so each cluster is an
independent TSCH network and RPL DODAG with its own prefix (`fd00::/64`, `fd00:0:0:1::/64`, ...). BR i is served by
ghost STA ((i − 1) mod `num_stas`) + 1, whose MAC `02:00:00:00:HH:LL` gives it AID i. Topologies are checked for
connectivity within `tx_range_m`; `random_disk` placements are deterministic for a given seed. Generate a scenario
without running it:

```bash
.venv/bin/python scripts/generate_scenario.py configs/multi_gw_10n.yaml --out logs/gen-test \
    --set tsch_network.topology=random_disk --set tsch_network.num_nodes=25
```

Each run compiles its firmware from `<run_dir>/firmware/`, so scenarios with different compile-time values can run
back to back or in parallel (with different `PORT`s) without touching each other or the shared source tree; the
header is rewritten only when a value changes, so regenerating into the same run directory does not force a rebuild.

## Repository layout

| Path | Contents |
|---|---|
| `configs/` | YAML scenarios: `default.yaml` (v0.1.0 baseline), `multi_gw_10n.yaml` (2 BR, 10 nodes, 2 STA), `coexistence.yaml` / `coexistence_blacklist.yaml` (Phase 3B), `closed_loop_{baseline,blacklist,sync,combined}.yaml` (Phase 3C/4A), `scale_{10,25,50}_{baseline,combined}.yaml` (Phase 4B scalability), `example_*.yaml` (ready-to-run examples, [README](configs/README.md)) |
| `bridge/` | `sync_broker.py` (lockstep broker, protocol v2 + `CTRL`), `protocol.py`, `interference.py` (Sub-1 GHz coexistence model, closed-loop mode), `closed_loop.py` (HaLow beacon/RAW phase aligner), `fake_client.py` (discrete-event fake simulator), `tap_router.py` (Phase 1B host routing) |
| `contiki-side/` | Contiki-NG applications, Cooja scenarios and the Java lockstep plugin ([README](contiki-side/README.md)) |
| `ns3-side/` | ns-3 scenarios (`halow_lockstep_bridge.cc`, `halow_tap_bridge.cc`), fork patch and build shims ([README](ns3-side/README.md)) |
| `scripts/` | scenario generator (`generate_scenario.py`), build, dependency and run orchestration scripts |
| `analysis/` | run analyzers, Δ sweep, experiment matrix, Phase 4B publication matrix and statistics, figure generators and committed results ([README](analysis/README.md)) |
| `tests/` | pytest suite for the broker, protocol, control channel, coexistence model, closed loop, scenario generator and analysis pipeline |
| `docs/` | architecture, lockstep design, cross-layer/coexistence design ([`cross_layer.md`](docs/cross_layer.md)), benchmark report ([`benchmark_results.md`](docs/benchmark_results.md)), measurement findings, `figures/` and `upstream_contributions/` (issue/PR texts and patches for the ns-3 fork, Contiki-NG notes) |
| `.github/workflows/` | CI (`ci.yml`) |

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

The patch is also available split into two upstream-ready packages (run-time fixes; Python 3/GCC 13 build), each
with issue/pull-request text, in [`docs/upstream_contributions/`](docs/upstream_contributions/); both have been
submitted upstream (see [Upstream contributions](#upstream-contributions)).

Known limitation: the fork serializes some S1G beacon fields uninitialized, so pcaps differ between identical runs in
those bytes only; determinism is therefore judged on the event and delivery traces.

## Upstream contributions

The fixes this project needed in the imec ns-3 802.11ah fork have been submitted to
[imec-idlab/IEEE-802.11ah-ns-3](https://github.com/imec-idlab/IEEE-802.11ah-ns-3) as two independent pull requests,
each based on the pinned commit `771764a23`:

| Pull request | Branch | Scope | Package |
|---|---|---|---|
| [#29: wifi: fix AP downlink hang on group/unknown addresses and memory errors](https://github.com/imec-idlab/IEEE-802.11ah-ns-3/pull/29) | `fix/ipv6-multicast-and-memory-safety` | `ApWifiMac::ForwardDown` hang on IPv6 multicast, `end()` dereferences in `EdcaTxopN` and `S1gRawCtr`, `new[]`/`delete` mismatches | [text](docs/upstream_contributions/ns3_80211ah_critical_bugfixes.md), [patch](docs/upstream_contributions/ns3_80211ah_critical_bugfixes.patch) |
| [#30: build: support Python 3 and GCC 13 toolchains](https://github.com/imec-idlab/IEEE-802.11ah-ns-3/pull/30) | `fix/python3-gcc13-build` | Python 3 port of the waf scripts, GCC 13 C++ build errors | [text](docs/upstream_contributions/ns3_80211ah_py3_gcc13.md), [patch](docs/upstream_contributions/ns3_80211ah_py3_gcc13.patch) |

Until they are merged, this repository keeps applying the combined patch
`ns3-side/patches/0001-py3-gcc13-build-fixes.patch` to the pinned commit. Notes on the Contiki-NG side, where no
upstream change was required, are in
[`docs/upstream_contributions/contiki_ng_notes.md`](docs/upstream_contributions/contiki_ng_notes.md).

## Citing

If you use this software in academic work, please cite it as:

```bibtex
@software{cooja_halow_bridge_2026,
  author  = {aykhan28},
  title   = {cooja-halow-bridge: Deterministic Lockstep Co-Simulation of Contiki-NG/Cooja TSCH and ns-3 IEEE 802.11ah},
  year    = {2026},
  version = {0.2.0},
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
