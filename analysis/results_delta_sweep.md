# Delta sweep (60 s virtual, L = Delta, seeds 1, 2, 3)

| Delta = L (ms) | Runs OK | Windows | Speed-up total (x) | Speed-up loop (x) | Uplink PDR | Echo PDR | RTT median (ms) | RTT p95 (ms) | Clock drift (ms) | Late deliveries |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.5 | 3/3 | 120000 | 1.69 | 2.13 | 57/57 (100.0%) | 53/57 (93.0%) | 114.4 | 239.4 | 0.0 | 0 |
| 1 | 3/3 | 60000 | 2.61 | 3.80 | 57/57 (100.0%) | 53/57 (93.0%) | 114.4 | 246.7 | 0.0 | 0 |
| 2 | 3/3 | 30000 | 3.75 | 6.73 | 57/57 (100.0%) | 54/57 (94.7%) | 121.4 | 346.7 | 0.0 | 0 |
| 5 | 3/3 | 12000 | 4.97 | 12.68 | 57/57 (100.0%) | 55/57 (96.5%) | 130.4 | 266.7 | 0.0 | 0 |

PDR and RTT are pooled over seeds; speed-ups are seed means. Per-run values: `analysis/results_delta_sweep.csv`.
