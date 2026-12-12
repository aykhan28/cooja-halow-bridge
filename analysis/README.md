# analysis

| Script | Purpose |
|---|---|
| `analyze_mvp.py` | Phase 1B (real time): PDR, RTT, segment delays, loss classification and Cooja/ns-3 wall-clock drift from `logs/run-*/` (Cooja testlog, ns-3 log, tshark pcaps). |
| `analyze_lockstep.py` | Lockstep runs (`--samples FILE` writes per-packet RTT and segment latencies): PDR (total, per node, per cluster), RTT, per-segment latency, loss classification, measured clock offset (scheduled `t_rx` vs. actual injection time, window and end-time equality across broker/Cooja/ns-3), determinism digests; `--compare <run_dir>` checks two runs byte for byte. Phase 3A adds per-node Energest energy and radio duty cycle (energy model from the scenario), the last TSCH/RPL state per node and the ghost-STA MAC/PHY statistics (`ns3_stats.json`). Phase 3B adds the coexistence summary, CTRL record counts and the `coexistence_tsch_uplink/downlink` loss classes (in Phase 3C including the closed-loop `applied` hopping sequences). |
| `sweep_delta.py` | Phase 2.5: runs `scripts/run_lockstep.sh` over Delta = L and seeds, writes `results_delta_sweep.csv` and `results_delta_sweep.md`. |
| `results_delta_sweep.{csv,md}` | Committed results of the Delta sweep. |
| `run_matrix.py` | Phase 3B: runs every YAML scenario × seed through `scripts/run_lockstep.sh`, analyzes each run (`analysis.json`, per-packet `samples.json`) and writes one summary CSV row per run. Phase 3C adds the closed-loop switches, mean segment latencies, coexistence overlap counts, reported hopping-sequence switches and phase-alignment hold times. |
| `plot_results.py` | Phase 3B: publication figures (PDF + 300 dpi PNG, plus the plotted numbers as CSV) from a `run_matrix.py` CSV: per-segment latency decomposition, RTT CDF, per-node radio duty cycle and echo PDR. Phase 3C: `--compare BASE:VARIANT[=TITLE]` adds `fig_closed_loop` (feature off vs. on, per seed and mean), `--prefix` keeps several matrices in one figure directory. Phase 4A: `--ablation CONFIG ...` draws `fig_closed_loop` with one bar per scenario instead (baseline, each feature alone, combined). |
| `results_matrix.csv` | Committed Phase 3B matrix (4 scenarios × 3 seeds, 120 s); figures in [`docs/figures/`](../docs/figures/). |
| `run_publication_matrix.py` | Phase 4B publication matrix: 10-seed closed-loop ablation (A), node scalability N = 10/25/50 (B) and traffic-interval sweep 2–20 s (C), 100 runs of 120 s on a pool of `--workers` parallel runs (one broker port each, run-private firmware). Keeps only the compact artefacts of successful runs (`analysis.json`, `samples.json`, `energest.log`, ...) and writes `logs/pub/runs.csv`. |
| `pub_stats.py` | Phase 4B: mean, SD and 95 % Student t confidence interval per condition (`pub_ablation.csv`, `pub_scalability.csv`, `pub_traffic.csv`) and Welch's t-test against Baseline (`pub_tests.csv`); `--md` writes the Markdown tables of `docs/benchmark_results.md`. |
| `plot_publication.py` | Phase 4B: `docs/figures/pub_fig{1..4}_*.{pdf,png}` (ablation, scalability, traffic sweep, Energest radio duty cycle). |
| `pub_runs.csv`, `pub_*.csv` | Committed Phase 4B per-run table and aggregates; report in [`docs/benchmark_results.md`](../docs/benchmark_results.md). |
| `results_closed_loop.csv` | Committed Phase 3C/4A matrix (closed-loop baseline, blacklisting, RAW phase alignment, combined × 3 seeds, 120 s); figures `docs/figures/closed_loop_*`. |

Raw run outputs stay under `logs/` (not committed). The analysis scripts read them directly and print short JSON,
so long logs never need to be inspected by hand.
