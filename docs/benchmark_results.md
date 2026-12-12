# Benchmark results (Phase 4B publication matrix)

This report covers 100 lockstep co-simulation runs. Each run is 120 s of virtual time and drives Cooja (Contiki-NG
TSCH/RPL), the sync broker and the ns-3 802.11ah (Wi-Fi HaLow) model in lockstep, with the Sub-1 GHz coexistence
model on. The runs form three experiments:

| Experiment | Question | Conditions | Seeds | Runs |
|---|---|---|---|---|
| **A** ablation | What does each closed-loop mechanism contribute? | Baseline, (a) interference-aware channel blacklisting, (b) HaLow RAW phase alignment, (c) both combined; 6 TSCH senders, one border router, 2 s traffic interval | 1–10 | 40 |
| **B** node scalability | How do PDR, RTT and radio duty cycle change with network size? | Baseline vs. Combined, N = 10, 25, 50 TSCH senders (`configs/scale_*.yaml`) | 1–5 | 30 |
| **C** traffic load | How does the offered load affect queueing, HaLow latency and the duty cycle? | Baseline vs. Combined, traffic interval 2, 5, 10, 20 s, 6 senders | 1–5 | 40 (10 shared with A) |

All 100 runs completed successfully. Every reported value is the **mean over seeds ± the half-width of the 95 %
Student t confidence interval**; per-run values are in [`analysis/pub_runs.csv`](../analysis/pub_runs.csv), the
aggregates in [`analysis/pub_ablation.csv`](../analysis/pub_ablation.csv),
[`analysis/pub_scalability.csv`](../analysis/pub_scalability.csv), [`analysis/pub_traffic.csv`](../analysis/pub_traffic.csv)
and Welch's t-tests against Baseline in [`analysis/pub_tests.csv`](../analysis/pub_tests.csv).

## Setup

* **Stack.** Cooja native motes running Contiki-NG TSCH (6TiSCH minimal schedule, slotframe 3, 8-channel hopping
  sequence of which channels 14 and 15 overlap the 1 MHz HaLow channel at 906.5 MHz), RPL-lite, UDP echo to the
  HaLow AP. ns-3 802.11ah: 1 MHz channel, 102.4 ms beacon interval, DTIM 1, a RAW layout in which every bridge STA
  owns its own slot, and 50 % background load from neighbouring BSSs. Coexistence: PER 0.9 for TSCH frames that
  overlap HaLow airtime on an overlapping channel; blacklisting threshold 3 drops per channel.
* **Metrics.** *Uplink PDR*: share of the counted application packets that reached the HaLow AP. *Echo PDR*: share
  whose echo reply reached the sender (the full round trip). *RTT* and the four *segment latencies*
  (TSCH uplink → bridge/HaLow uplink → HaLow downlink + bridge → TSCH downlink) are measured in the simulators'
  virtual time over the packets that were delivered. *Interference drops*: TSCH frames the coexistence model
  dropped in the broker. *Radio duty cycle*: Contiki-NG Energest `(TX + listen) / total` of the TSCH senders, both
  over the whole run and over its last 60 s (steady state, after association).
* **Execution.** `analysis/run_publication_matrix.py --workers 4`: four runs at a time, each with its own broker
  port and its own firmware build directory (`<run_dir>/firmware`, Phase 3C), so concurrent runs share no build
  state. The matrix took 52 min of wall-clock time on an Intel Core i7-1165G7 (4 cores / 8 threads, 7.6 GiB RAM,
  WSL2). After every successful run only the compact artefacts were kept (`analysis.json`, `samples.json`,
  `energest.log`, scenario files): 11 MiB for all 100 runs instead of about 1.1 GiB.

## Tuning the dense topologies (experiment B)

Single-seed pilot runs (Combined, traffic interval 10 s, before the matrix) showed that **one minimal-schedule
TSCH cluster does not scale beyond roughly a dozen one-hop senders.** All motes share one cell per slotframe for
enhanced beacons, RPL control traffic and data. CSMA collisions in that cell keep nodes from staying
RPL-reachable:

| Pilot topology | RPL-reachable at the end | Uplink PDR | Echo PDR |
|---|---|---|---|
| N = 50, 1 cluster, EB period 1 s | 2 / 50 | 13.5 % | 6.7 % |
| N = 50, 1 cluster, EB period 4 s | 12 / 50 | 12.4 % | 6.2 % |
| N = 50, 1 cluster, EB period 4 s, slotframe 2 | 1 / 50 | 9.1 % | 5.9 % |
| N = 25, 1 cluster, EB period 4 s | 1 / 25 | 10.0 % | 5.4 % |
| **N = 50, 4 clusters (4 border routers, 5 HaLow STAs, one RAW group per STA), EB period 4 s** | **50 / 50** | **96.5 %** | **91.9 %** |

The scalability configurations therefore scale out the gateways rather than the TSCH cell. N = 10, 25 and 50
senders are split into 1, 2 and 4 clusters of at most 13 nodes, and each cluster has its own border router
(RPL root, own /64 prefix) and its own HaLow bridge STA. Further settings:

* `slotframe_length` stays 3. A shorter slotframe adds shared-cell capacity but also idle listening, and it did
  not prevent the collapse.
* `eb_period_s` is 4, so enhanced beacons do not crowd out data in the shared cell.
* `traffic_interval_s` is 10, so the offered load per cluster stays in the same range for every N.
* `raw_groups = num_stas`, so every bridge STA owns its own RAW slot in each beacon interval. The AP buffers
  a downlink frame for a dozing STA for at most one beacon interval (102.4 ms). That is far below the 500 ms
  `ns3::WifiMacQueue::MaxDelay`, so no echo reply ages out of the AP queue. The measured HaLow downlink median
  stays at 71–85 ms for every N.

## Results

### Experiment A: 10-seed closed-loop ablation

![Figure 1](figures/pub_fig1_ablation.png)

*Figure 1* ([PDF](figures/pub_fig1_ablation.pdf)). Uplink and echo PDR (bars: mean, whiskers: 95 % CI, dots:
seeds), mean per-segment latency decomposition and end-to-end RTT (median and p95).

* **Blacklisting is the mechanism that recovers reliability.** Echo PDR rises from 71.6 ± 3.1 % to
  95.5 ± 0.8 % (Welch p = 7e-9), and the drops caused by HaLow interference fall from 78.7 to 7.4 per run. The
  remaining ~7 drops are the learning cost: a channel is blacklisted only after 3 observed drops.
* **RAW phase alignment alone lowers the HaLow latency but costs reliability.** The HaLow uplink median falls
  from 8.4 to 4.2 ms and the HaLow downlink median from 104 to 90 ms. However, alignment concentrates the border
  router's TSCH hop in HaLow's own airtime. On non-blacklisted channels this raises interference drops (79 → 91)
  and lowers echo PDR to 66.9 ± 1.9 % (p = 0.01). The senders hold each packet for 44 ms on average before
  handing it to TSCH, which moves latency into the TSCH uplink segment.
* **Combined** keeps the reliability of blacklisting (echo PDR 94.5 ± 0.9 %, p = 9e-9 against Baseline) and the
  lower HaLow uplink latency of alignment (4.2 ms). It has the highest median RTT (347 vs. 253 ms, p = 0.01),
  because of the alignment hold and longer TSCH queues. RTT is measured only over delivered packets, so Baseline's
  RTT is also flattered by the 28 % of round trips it loses.

### Experiment B: node scalability

![Figure 2](figures/pub_fig2_scalability.png)

*Figure 2* ([PDF](figures/pub_fig2_scalability.pdf)). PDR, p95 RTT and TSCH uplink median for N = 10, 25 and 50.

* **The Combined loop keeps its reliability gain at every size.** Echo PDR is 86.1 vs. 74.2 % at N = 10,
  90.9 vs. 70.6 % at N = 25 and 87.0 vs. 68.0 % at N = 50 (p ≤ 0.011 each). Baseline interference drops grow
  linearly with the load (20 → 52 → 123 per run), while Combined holds them at about 8.
* **RTT grows with N** for both conditions (Baseline p95 1.57 → 2.32 s, Combined 1.97 → 2.55 s), and the TSCH
  uplink median under Combined grows from 230 to 458 ms. Phase alignment funnels the uplink packets of a cluster
  of 12–13 nodes into the few shared cells that hit the bridge STA's RAW slot.
* **Combined is bimodal at N = 50.** In seeds 2 and 5, one of the four clusters lost most of its uplink inside
  TSCH (24 % and 34 % of that cluster's packets reached the AP; 63 and 62 `tsch_uplink_or_br` losses per run).
  The other three clusters reached 93–99 %. This is why the confidence interval at N = 50 is wide
  (91.1 ± 10.0 % uplink PDR). Baseline did not show this failure mode. A load-aware alignment window (more
  eligible cells per beacon interval as the cluster grows) is the obvious next step.

### Experiment C: traffic-load sweep

![Figure 3](figures/pub_fig3_traffic.png)

*Figure 3* ([PDF](figures/pub_fig3_traffic.pdf)). Echo PDR, median RTT, mean TSCH uplink (queueing) and mean HaLow
downlink latency over the traffic interval.

* **The benefit of the closed loop shrinks as the load falls.** The echo-PDR gain of Combined is +25.3 points
  at 2 s (p = 5e-5), +23.4 at 5 s (p = 3e-4), +8.0 at 10 s (p = 0.10) and +2.9 at 20 s (p = 0.54). Baseline
  interference drops scale with the number of packets (81 → 32 → 12 → 7). Combined pays a roughly constant
  learning cost of 6–7 drops per run before both overlapping channels are blacklisted, and at 20 s that cost
  is as large as the whole Baseline loss.
* **The HaLow downlink is load-independent.** It stays at 92–99 ms for every interval, about one beacon
  interval: the reply waits in the AP for the STA's next RAW slot. TSCH uplink queueing does not grow with the
  load in this 6-node network. Under Combined it is 85–100 ms higher, which is the alignment hold plus the denser aligned cells.

### Energest radio duty cycle

![Figure 4](figures/pub_fig4_energest.png)

*Figure 4* ([PDF](figures/pub_fig4_energest.pdf)). Top: radio-on time of the TSCH senders over the whole run, split
into listen and transmit (label: total, whisker: 95 % CI), with the steady-state duty cycle of the last 60 s as a
marker. Bottom: transmit time alone.

* **The duty cycle is dominated by idle listening in the shared cell.** In steady state every configuration
  sits at 9.8–10.6 %. The closed loop changes it by less than 0.3 percentage points. Some of those
  differences are statistically significant (p < 0.05) but practically negligible. Transmit time is
  0.13–0.49 % of the time. It tracks the offered load (0.41 % at a 2 s interval, 0.22 % at 20 s) and is
  slightly higher under Combined, which is consistent with more retransmissions in the denser aligned cells.
* **The whole-run duty cycle includes association.** Before a node joins, its radio stays on while it scans for
  enhanced beacons (50 % of the first 10 s with a 1 s EB period, 79 % with 4 s). This raises the 120 s mean to
  14.5–15.6 % for the 6-node configurations and to 18.7–22.3 % for the scalability configurations, which use the
  longer EB period. For lifetime estimates, use the steady-state values.

## Tables

Mean ± 95 % CI half-width over seeds (n = runs per row). Generated by
`analysis/pub_stats.py analysis/pub_runs.csv --md`.

### Experiment A — ablation (6 senders, 2 s interval)

| condition | n | uplink_pdr_pct | echo_pdr_pct | rtt_median_ms | rtt_p95_ms | tsch_uplink_mean_ms | halow_uplink_mean_ms | halow_downlink_mean_ms | tsch_downlink_mean_ms | interference_drops | radio_duty_cycle_pct | radio_duty_cycle_steady_pct | radio_tx_steady_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | 10 | 86.8 ± 2.4 | 71.6 ± 3.1 | 253 ± 34 | 990 ± 217 | 139 ± 34 | 17.9 ± 0.5 | 96.5 ± 1.6 | 113 ± 26 | 78.7 ± 9.1 | 14.7 ± 1.8 | 10.1 ± 0.0 | 0.47 ± 0.04 |
| Blacklisting | 10 | 98.6 ± 0.5 | 95.5 ± 0.8 | 293 ± 38 | 1418 ± 636 | 189 ± 66 | 17.3 ± 0.5 | 96.4 ± 1.1 | 165 ± 95 | 7.40 ± 1.52 | 14.8 ± 1.9 | 10.1 ± 0.0 | 0.53 ± 0.07 |
| PhaseAlign | 10 | 84.0 ± 1.4 | 66.9 ± 1.9 | 305 ± 40 | 1212 ± 184 | 195 ± 38 | 13.2 ± 1.2 | 90.9 ± 2.1 | 132 ± 19 | 91.0 ± 6.6 | 14.5 ± 1.4 | 10.1 ± 0.0 | 0.50 ± 0.03 |
| Combined | 10 | 98.1 ± 0.4 | 94.5 ± 0.9 | 347 ± 64 | 1517 ± 254 | 250 ± 60 | 13.7 ± 1.4 | 93.1 ± 1.6 | 159 ± 25 | 8.00 ± 0.83 | 14.6 ± 1.4 | 10.1 ± 0.0 | 0.57 ± 0.06 |

### Experiment B — node scalability

| condition | n_nodes | n | packets_sent | uplink_pdr_pct | echo_pdr_pct | rtt_median_ms | rtt_p95_ms | tsch_uplink_median_ms | halow_downlink_median_ms | interference_drops | radio_duty_cycle_pct | radio_duty_cycle_steady_pct | radio_tx_steady_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | 10 | 5 | 88.2 ± 3.8 | 85.3 ± 6.0 | 74.2 ± 7.5 | 491 ± 287 | 1569 ± 692 | 115 ± 64 | 70.9 ± 9.3 | 20.4 ± 7.1 | 19.5 ± 3.0 | 10.1 ± 0.0 | 0.14 ± 0.02 |
| Combined | 10 | 5 | 89.2 ± 4.8 | 93.5 ± 2.4 | 86.1 ± 1.7 | 570 ± 257 | 1968 ± 391 | 230 ± 117 | 71.4 ± 9.9 | 7.80 ± 1.62 | 18.7 ± 2.4 | 10.1 ± 0.0 | 0.15 ± 0.01 |
| Baseline | 25 | 5 | 215 ± 11 | 83.8 ± 3.5 | 70.6 ± 4.0 | 693 ± 341 | 2083 ± 449 | 242 ± 214 | 78.8 ± 4.6 | 51.8 ± 13.2 | 21.6 ± 2.8 | 10.2 ± 0.0 | 0.17 ± 0.03 |
| Combined | 25 | 5 | 215 ± 9 | 95.6 ± 3.6 | 90.9 ± 4.4 | 935 ± 245 | 2489 ± 372 | 416 ± 239 | 78.7 ± 1.8 | 7.60 ± 1.42 | 21.3 ± 2.2 | 10.2 ± 0.1 | 0.20 ± 0.04 |
| Baseline | 50 | 5 | 431 ± 5 | 82.8 ± 2.0 | 68.0 ± 2.6 | 723 ± 229 | 2322 ± 462 | 226 ± 112 | 79.2 ± 5.2 | 123 ± 10 | 21.5 ± 0.5 | 10.3 ± 0.1 | 0.18 ± 0.03 |
| Combined | 50 | 5 | 410 ± 28 | 91.1 ± 10.0 | 87.0 ± 10.3 | 972 ± 62 | 2550 ± 202 | 458 ± 119 | 84.5 ± 2.7 | 8.60 ± 3.68 | 22.3 ± 1.1 | 10.6 ± 0.3 | 0.32 ± 0.20 |

### Experiment C — traffic interval (6 senders)

| condition | traffic_interval_s | n | packets_sent | uplink_pdr_pct | echo_pdr_pct | rtt_median_ms | rtt_p95_ms | tsch_uplink_mean_ms | halow_downlink_mean_ms | interference_drops | radio_duty_cycle_pct | radio_duty_cycle_steady_pct | radio_tx_steady_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | 2 | 5 | 278 ± 19 | 86.2 ± 4.6 | 70.1 ± 4.3 | 263 ± 77 | 1021 ± 527 | 141 ± 65 | 95.6 ± 3.3 | 80.8 ± 13.1 | 15.6 ± 3.7 | 10.1 ± 0.1 | 0.48 ± 0.08 |
| Combined | 2 | 5 | 284 ± 14 | 98.3 ± 0.6 | 95.4 ± 0.8 | 317 ± 41 | 1403 ± 331 | 227 ± 62 | 93.1 ± 2.8 | 7.20 ± 1.36 | 15.4 ± 2.7 | 10.1 ± 0.1 | 0.56 ± 0.07 |
| Baseline | 5 | 5 | 112 ± 6 | 84.8 ± 6.6 | 69.8 ± 6.7 | 280 ± 60 | 1067 ± 351 | 172 ± 52 | 97.1 ± 2.2 | 32.2 ± 6.7 | 15.3 ± 3.3 | 9.91 ± 0.04 | 0.34 ± 0.04 |
| Combined | 5 | 5 | 113 ± 7 | 96.6 ± 1.6 | 93.2 ± 2.1 | 363 ± 77 | 1380 ± 161 | 272 ± 44 | 93.3 ± 3.8 | 6.20 ± 1.04 | 15.5 ± 3.3 | 9.88 ± 0.03 | 0.37 ± 0.03 |
| Baseline | 10 | 5 | 54.8 ± 2.8 | 88.4 ± 3.8 | 76.4 ± 10.5 | 329 ± 172 | 876 ± 271 | 142 ± 57 | 99.2 ± 8.3 | 12.4 ± 6.2 | 15.3 ± 3.4 | 9.84 ± 0.03 | 0.28 ± 0.03 |
| Combined | 10 | 5 | 54.8 ± 3.0 | 91.6 ± 4.6 | 84.4 ± 3.9 | 353 ± 77 | 1559 ± 587 | 232 ± 54 | 97.0 ± 10.5 | 6.40 ± 1.11 | 15.3 ± 2.7 | 9.78 ± 0.02 | 0.28 ± 0.01 |
| Baseline | 20 | 5 | 26.2 ± 1.6 | 86.2 ± 7.4 | 71.5 ± 7.6 | 281 ± 125 | 685 ± 403 | 152 ± 62 | 97.7 ± 9.9 | 7.20 ± 1.62 | 15.3 ± 3.4 | 9.80 ± 0.02 | 0.24 ± 0.02 |
| Combined | 20 | 5 | 26.4 ± 1.1 | 87.2 ± 4.0 | 74.4 ± 9.7 | 392 ± 199 | 1044 ± 527 | 237 ± 91 | 91.9 ± 7.7 | 6.40 ± 2.42 | 15.3 ± 2.7 | 9.76 ± 0.02 | 0.25 ± 0.01 |

### Welch's t-test against Baseline

| experiment | condition | context | metric | baseline mean | condition mean | t | df | p |
|---|---|---|---|---|---|---|---|---|
| A | Blacklisting | - | uplink_pdr_pct | 86.772 | 98.602 | 10.942 | 9.8 | 8.5e-07 |
| A | Blacklisting | - | echo_pdr_pct | 71.64 | 95.497 | 16.976 | 10.3 | 6.86e-09 |
| A | Blacklisting | - | rtt_median_ms | 253.412 | 292.6272 | 1.742 | 17.7 | 0.0989 |
| A | Blacklisting | - | rtt_p95_ms | 989.5744 | 1417.964 | 1.442 | 11.1 | 0.177 |
| A | Blacklisting | - | radio_duty_cycle_pct | 14.6947 | 14.7601 | 0.058 | 18.0 | 0.955 |
| A | Blacklisting | - | radio_duty_cycle_steady_pct | 10.0795 | 10.1407 | 2.572 | 13.0 | 0.0232 |
| A | PhaseAlign | - | uplink_pdr_pct | 86.772 | 84.024 | -2.245 | 14.4 | 0.0409 |
| A | PhaseAlign | - | echo_pdr_pct | 71.64 | 66.906 | -2.959 | 15.1 | 0.00967 |
| A | PhaseAlign | - | rtt_median_ms | 253.412 | 305.266 | 2.237 | 17.4 | 0.0386 |
| A | PhaseAlign | - | rtt_p95_ms | 989.5744 | 1211.5 | 1.766 | 17.5 | 0.0948 |
| A | PhaseAlign | - | radio_duty_cycle_pct | 14.6947 | 14.5419 | -0.153 | 17.2 | 0.88 |
| A | PhaseAlign | - | radio_duty_cycle_steady_pct | 10.0795 | 10.0637 | -1.168 | 17.5 | 0.258 |
| A | Combined | - | uplink_pdr_pct | 86.772 | 98.141 | 10.582 | 9.5 | 1.4e-06 |
| A | Combined | - | echo_pdr_pct | 71.64 | 94.458 | 16.136 | 10.6 | 8.6e-09 |
| A | Combined | - | rtt_median_ms | 253.412 | 346.9356 | 2.944 | 13.7 | 0.0109 |
| A | Combined | - | rtt_p95_ms | 989.5744 | 1516.8416 | 3.571 | 17.6 | 0.00225 |
| A | Combined | - | radio_duty_cycle_pct | 14.6947 | 14.5842 | -0.111 | 17.1 | 0.913 |
| A | Combined | - | radio_duty_cycle_steady_pct | 10.0795 | 10.1458 | 3.201 | 14.4 | 0.00624 |
| B | Combined | n_nodes=10 | uplink_pdr_pct | 85.294 | 93.49 | 3.504 | 5.3 | 0.0159 |
| B | Combined | n_nodes=10 | echo_pdr_pct | 74.18 | 86.114 | 4.307 | 4.4 | 0.0102 |
| B | Combined | n_nodes=10 | rtt_median_ms | 491.4804 | 569.6168 | 0.564 | 7.9 | 0.589 |
| B | Combined | n_nodes=10 | rtt_p95_ms | 1568.5696 | 1967.7264 | 1.394 | 6.3 | 0.211 |
| B | Combined | n_nodes=10 | radio_duty_cycle_pct | 19.4706 | 18.706 | -0.556 | 7.7 | 0.594 |
| B | Combined | n_nodes=10 | radio_duty_cycle_steady_pct | 10.1109 | 10.0649 | -3.012 | 8.0 | 0.0168 |
| B | Combined | n_nodes=25 | uplink_pdr_pct | 83.822 | 95.616 | 6.558 | 8.0 | 0.000178 |
| B | Combined | n_nodes=25 | echo_pdr_pct | 70.648 | 90.894 | 9.48 | 7.9 | 1.34e-05 |
| B | Combined | n_nodes=25 | rtt_median_ms | 693.008 | 935.204 | 1.601 | 7.3 | 0.152 |
| B | Combined | n_nodes=25 | rtt_p95_ms | 2083.216 | 2489.1104 | 1.932 | 7.7 | 0.0907 |
| B | Combined | n_nodes=25 | radio_duty_cycle_pct | 21.5585 | 21.2894 | -0.208 | 7.6 | 0.841 |
| B | Combined | n_nodes=25 | radio_duty_cycle_steady_pct | 10.2167 | 10.2182 | 0.057 | 7.4 | 0.956 |
| B | Combined | n_nodes=50 | uplink_pdr_pct | 82.76 | 91.126 | 2.277 | 4.3 | 0.0801 |
| B | Combined | n_nodes=50 | echo_pdr_pct | 67.966 | 86.976 | 4.962 | 4.5 | 0.00555 |
| B | Combined | n_nodes=50 | rtt_median_ms | 723.4296 | 971.7248 | 2.91 | 4.6 | 0.037 |
| B | Combined | n_nodes=50 | rtt_p95_ms | 2321.5936 | 2549.8464 | 1.257 | 5.5 | 0.26 |
| B | Combined | n_nodes=50 | radio_duty_cycle_pct | 21.5428 | 22.2821 | 1.665 | 5.2 | 0.154 |
| B | Combined | n_nodes=50 | radio_duty_cycle_steady_pct | 10.2868 | 10.5645 | 2.191 | 4.5 | 0.086 |
| C | Combined | traffic_interval_s=2 | uplink_pdr_pct | 86.238 | 98.308 | 7.285 | 4.2 | 0.00161 |
| C | Combined | traffic_interval_s=2 | echo_pdr_pct | 70.082 | 95.4 | 16.194 | 4.3 | 5.08e-05 |
| C | Combined | traffic_interval_s=2 | rtt_median_ms | 263.012 | 316.8744 | 1.712 | 6.1 | 0.137 |
| C | Combined | traffic_interval_s=2 | rtt_p95_ms | 1021.1328 | 1402.816 | 1.703 | 6.7 | 0.134 |
| C | Combined | traffic_interval_s=2 | radio_duty_cycle_pct | 15.6143 | 15.3871 | -0.138 | 7.3 | 0.894 |
| C | Combined | traffic_interval_s=2 | radio_duty_cycle_steady_pct | 10.0857 | 10.1412 | 2.059 | 8.0 | 0.0734 |
| C | Combined | traffic_interval_s=5 | uplink_pdr_pct | 84.816 | 96.626 | 4.815 | 4.5 | 0.00645 |
| C | Combined | traffic_interval_s=5 | echo_pdr_pct | 69.78 | 93.208 | 9.3 | 4.8 | 0.000308 |
| C | Combined | traffic_interval_s=5 | rtt_median_ms | 279.9672 | 362.5256 | 2.344 | 7.5 | 0.049 |
| C | Combined | traffic_interval_s=5 | rtt_p95_ms | 1066.7184 | 1379.5328 | 2.251 | 5.6 | 0.0685 |
| C | Combined | traffic_interval_s=5 | radio_duty_cycle_pct | 15.3228 | 15.5486 | 0.134 | 8.0 | 0.897 |
| C | Combined | traffic_interval_s=5 | radio_duty_cycle_steady_pct | 9.9102 | 9.8849 | -1.533 | 7.2 | 0.168 |
| C | Combined | traffic_interval_s=10 | uplink_pdr_pct | 88.384 | 91.616 | 1.517 | 7.7 | 0.169 |
| C | Combined | traffic_interval_s=10 | echo_pdr_pct | 76.354 | 84.368 | 1.991 | 5.1 | 0.102 |
| C | Combined | traffic_interval_s=10 | rtt_median_ms | 329.3352 | 353.1416 | 0.352 | 5.5 | 0.738 |
| C | Combined | traffic_interval_s=10 | rtt_p95_ms | 876.1184 | 1559.416 | 2.933 | 5.6 | 0.0282 |
| C | Combined | traffic_interval_s=10 | radio_duty_cycle_pct | 15.292 | 15.2737 | -0.012 | 7.6 | 0.991 |
| C | Combined | traffic_interval_s=10 | radio_duty_cycle_steady_pct | 9.8403 | 9.781 | -5.308 | 6.5 | 0.00143 |
| C | Combined | traffic_interval_s=20 | uplink_pdr_pct | 86.214 | 87.178 | 0.318 | 6.1 | 0.761 |
| C | Combined | traffic_interval_s=20 | echo_pdr_pct | 71.546 | 74.408 | 0.643 | 7.6 | 0.539 |
| C | Combined | traffic_interval_s=20 | rtt_median_ms | 281.414 | 392.2384 | 1.312 | 6.7 | 0.233 |
| C | Combined | traffic_interval_s=20 | rtt_p95_ms | 684.7144 | 1043.712 | 1.503 | 7.5 | 0.174 |
| C | Combined | traffic_interval_s=20 | radio_duty_cycle_pct | 15.2642 | 15.2603 | -0.002 | 7.6 | 0.998 |
| C | Combined | traffic_interval_s=20 | radio_duty_cycle_steady_pct | 9.804 | 9.7639 | -4.302 | 7.4 | 0.00309 |

## Limitations

* **Short runs.** The runs are 120 s long, and traffic starts at 10 s. Per-run means include the network
  formation phase, which is why the steady-state duty cycle is reported separately. Seeds vary the Cooja and
  ns-3 random streams and the coexistence model; the topology is fixed per configuration.
* **Modelled interference.** HaLow/TSCH interference uses the broker's coexistence model, driven by ns-3's actual
  PHY timeline: frame-level PER on overlapping channels plus a background-load process. The radio medium is not
  simulated jointly.
* **Energest scope.** Cooja native motes model the radio states (TX/listen) but not MCU low-power modes. Border
  routers print no Energest lines, so the duty cycle covers the TSCH senders only.
* **Survivorship bias.** RTT and segment latencies are computed over delivered packets. A condition that loses
  more round trips can show a lower RTT.

## Reproduction

```bash
.venv/bin/python analysis/run_publication_matrix.py --workers 4 --out logs/pub   # ~52 min on 4 cores; resumable
cp logs/pub/runs.csv analysis/pub_runs.csv
.venv/bin/python analysis/pub_stats.py analysis/pub_runs.csv --md logs/pub/tables.md   # analysis/pub_*.csv
.venv/bin/python analysis/plot_publication.py analysis/pub_runs.csv                    # docs/figures/pub_*.{pdf,png}
```

`--experiments A B C`, `--seeds-a` and `--seeds-bc` select a subset; `--keep-raw` keeps the full logs, traces and
pcaps of every run.
