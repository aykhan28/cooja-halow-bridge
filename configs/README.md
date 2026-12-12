# Scenario configurations

Every file in this directory is a complete scenario: `scripts/generate_scenario.py` renders it into the Cooja `.csc`,
the ns-3 and broker arguments and a run-private Contiki firmware directory, and `scripts/run_lockstep.sh` runs it
end to end (broker + Cooja + ns-3 in lockstep). Keys that a file does not set take the defaults listed in the
[main README](../README.md#scenario-configuration); `docs/cross_layer.md` documents the cross-layer and coexistence
keys.

```bash
CONFIG=configs/example_multi_gateway.yaml scripts/run_lockstep.sh "" logs/run-multi-gateway   # "" = duration from YAML
.venv/bin/python analysis/analyze_lockstep.py logs/run-multi-gateway --pretty                    # PDR, latency, energy
```

Override single keys without editing a file: `SET="tsch_network.num_nodes=20 simulation.seed=2"`; run several
scenarios side by side with different `PORT`s (each run builds its own firmware).

## Examples for new users

Results of seed 1 with the files as committed (Ubuntu 24.04, one host; wall time with three runs in parallel).

| File | Scenario | Network | Seed-1 result |
|---|---|---|---|
| [`example_smart_agriculture.yaml`](example_smart_agriculture.yaml) | Wide-area sensing with long HaLow sleep | 12 sensors on a 120 m disk (multi-hop, up to 3 hops), one gateway, report every 60 s; HaLow STA 400 m from the AP, 204.8 ms beacons, DTIM 2; 300 s | uplink PDR 97.9 %, echo PDR 87.2 %, RTT median 1.33 s; the STA sleeps 48 % of the time; 144 s wall |
| [`example_industrial_closed_loop.yaml`](example_industrial_closed_loop.yaml) | Factory monitoring under HaLow interference, closed-loop protection on | 10 machines on a grid, one gateway, report every 5 s on 8 TSCH channels (2 overlap HaLow), 30 % HaLow background load; channel blacklisting + RAW phase alignment; 120 s | both overlapping channels blacklisted (2 cluster-wide switches), 7 coexistence drops, uplink PDR 94.9 %, echo PDR 89.8 %; 103 s wall |
| [`example_multi_gateway.yaml`](example_multi_gateway.yaml) | Load sharing over two gateways | 12 nodes in two clusters, 2 border routers (own IPv6 prefixes), 2 HaLow STAs in separate RAW groups; report every 5 s; 120 s | uplink PDR 100 %, echo PDR 97.9 %, RTT median 243 ms; STA 1 / STA 2 carry 123 / 119 uplink packets; 82 s wall |

Notes from tuning these examples:

* **HaLow sleep vs. MAC queue lifetime.** The AP drops a frame that waits longer than
  `ns3::WifiMacQueue::MaxDelay` (500 ms) for a dozing station. Keep beacon interval × DTIM period below that: with a
  512 ms beacon interval the agriculture scenario lost 36–60 % of its echoes in the AP.
* **Synchronized reporting.** All sensors boot within the first second and report with the same period, so every
  report round reaches the single shared TSCH cell of the minimal schedule as a burst. TSCH queueing and backoff then
  dominate the RTT of the agriculture and industrial examples (mean TSCH uplink + downlink 1.27 s and 1.37 s of
  1.46 s and 1.51 s; HaLow 0.16 s and 0.11 s). In the agriculture example a slotframe of 3 instead of 7 timeslots
  cut the TSCH uplink median from 3.1 s to 0.53 s (512 ms beacons, DTIM 1).
* **HaLow range.** With the 1 MHz MCS used here (300 kbit/s) no packet crossed the HaLow uplink at 600 m; 200 m
  and 400 m gave identical results.

## Research scenarios

| File | Used for |
|---|---|
| `default.yaml` | v0.1.0 / Phase 2 baseline: 1 border router, 3 TSCH nodes, 1 HaLow STA |
| `multi_gw_10n.yaml` | Phase 3A multi-gateway benchmark: 2 border routers, 10 nodes, 2 STAs |
| `coexistence.yaml`, `coexistence_blacklist.yaml` | Phase 3B Sub-1 GHz coexistence model (PER only / with blacklist feedback) |
| `closed_loop_baseline.yaml`, `closed_loop_blacklist.yaml`, `closed_loop_sync.yaml`, `closed_loop_combined.yaml` | Phase 3C/4A closed-loop ablation: baseline, channel blacklisting, RAW phase alignment and both combined ([results](../docs/cross_layer.md#results)) |
| `scale_{10,25,50}_{baseline,combined}.yaml` | Phase 4B node scalability (N = 10, 25, 50 TSCH senders in 1, 2 and 4 clusters of at most 13 nodes, one border router and HaLow STA per cluster, one RAW group per STA), closed-loop baseline vs. combined ([results](../docs/benchmark_results.md#experiment-b-node-scalability)) |
