# analysis

| Script | Purpose |
|---|---|
| `analyze_mvp.py` | Phase 1B (real time): PDR, RTT, segment delays, loss classification and Cooja/ns-3 wall-clock drift from `logs/run-*/` (Cooja testlog, ns-3 log, tshark pcaps). |
| `analyze_lockstep.py` | Lockstep runs: PDR (total, per node, per cluster), RTT, per-segment latency, loss classification, measured clock offset (scheduled `t_rx` vs. actual injection time, window and end-time equality across broker/Cooja/ns-3), determinism digests; `--compare <run_dir>` checks two runs byte for byte. Phase 3A adds per-node Energest energy and radio duty cycle (energy model from the scenario), the last TSCH/RPL state per node and the ghost-STA MAC/PHY statistics (`ns3_stats.json`). |
| `sweep_delta.py` | Phase 2.5: runs `scripts/run_lockstep.sh` over Delta = L and seeds, writes `results_delta_sweep.csv` and `results_delta_sweep.md`. |
| `results_delta_sweep.{csv,md}` | Committed results of the Delta sweep. |

Raw run outputs stay under `logs/` (not committed). The analysis scripts read them directly and print short JSON,
so long logs never need to be inspected by hand.
