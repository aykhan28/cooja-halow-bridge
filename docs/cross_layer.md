# Phase 3B: Cross-Layer Control Channel and Sub-1 GHz Coexistence Model

Phase 3B adds three things to the lockstep bridge without changing its time semantics:

1. a **cross-layer control channel** (`CTRL`) that lets the simulators and the broker exchange MAC/PHY state
   (HaLow TX timeline, beacon phase, traffic periods, channel blacklists) inside the same deterministic windows as data;
2. an optional **Sub-1 GHz coexistence model** (`bridge/interference.py`) that drops packets on the border router's
   TSCH hop when that hop collides in time and frequency with HaLow transmissions, and can feed a channel blacklist
   back to the TSCH side;
3. a **benchmark pipeline**: `analysis/run_matrix.py` (scenario × seed matrix → summary CSV) and
   `analysis/plot_results.py` (three publication figures, PDF + PNG).

Both features are off by default. With them off, every message, trace and log of a run is byte-identical to Phase 3A.

## 1. Control channel

### Messages

| Message | Direction | Body |
|---|---|---|
| `HELLO` | client → broker | `{name, proto: 2, prefixes, caps?: ["ctrl"]}` |
| `CTRL` | client → broker | `{name, t_us, dst, kind, data}`; zero or more per window, sent before `READY` |
| `ADVANCE` | broker → client | `{until_us, pkts, ctrl?: [CtrlRecord, ...]}` |

`CtrlRecord = {t_us, src_client, dst, kind, data}`.

* `t_us` is the producer's virtual time and must lie in the producer's current window `[T, T+Δ)`.
* `dst` is a client name, `"*"` (every other ctrl-capable client) or `"broker"` (consumed by the broker).
  `broker` and `*` are reserved client names.
* `kind` matches `[a-z][a-z0-9_]{0,31}`. `data` is a JSON object whose leaves are integers, strings, booleans or
  null, nested at most 4 levels and with at most 4096 entries. Floats are rejected because the C++ (ns-3) and Java
  (Cooja) JSON parsers handle integers only.

### Timing and determinism

CTRL records are buffered while the broker waits for the window's `READY` messages. At the window boundary the broker

1. sorts the records by `(t_us, sender, per-sender index)` and routes them: records for `broker` go to the
   coexistence model, others are queued for their recipients;
2. checks the window's packets, so that the model already knows the HaLow activity reported for the same window;
3. delivers queued records in the **next** `ADVANCE` (one-window control latency, the control-plane equivalent of
   `Δ ≤ L`).

The order depends only on virtual time and client names, never on ZeroMQ arrival order. Only clients that announced
`caps: ["ctrl"]` receive a `ctrl` key; records for clients without the capability are counted in `ctrl_drop_nocap`.
This keeps Phase 2/3A clients working: the Java plugin and the ns-3 client ignore unknown keys but abort on unknown
message types, and they never receive a `CTRL` message, only `ADVANCE`.

### Producers and consumers

| Kind | Producer → consumer | Data |
|---|---|---|
| `halow_config` | ns-3 (`--ctrl=1`), first window → `broker` | `beacon_us`, `channel_mhz`, `dtim_period`, `num_stas`, `raw_groups`, `raw_slot_us` |
| `halow_tx` | ns-3 (`--ctrl=1`), every window with HaLow TX → `broker` | `intervals: [[start_us, duration_us, node], ...]`, node 0 = AP, k = STA k (PHY TX state) |
| `beacon_phase` | any → `broker` | `tbtt_us` (overrides the predicted beacon phase) |
| `traffic_period` | fake Cooja client (`--ctrl-peer`) → peer | `node`, `period_us`, `jitter_us` (BR → AP traffic notice) |
| `channel_blacklist` | broker (coexistence, blacklist mode) → TSCH clients | `t_us`, `channels`, `hopping_sequence` |

The ns-3 client logs received records as `CTRL_RX` events. The Cooja plugin does not announce `ctrl` yet, so
blacklist records addressed to it are counted, logged in `ctrl_trace.jsonl` and not delivered; applying them inside
Contiki's TSCH hopping sequence is future work.

The broker writes every routed record and every coexistence drop to `ctrl_trace.jsonl` (`--ctrl-trace`), separate
from the delivery trace `lockstep_trace.jsonl`, whose format is unchanged. Its result JSON gains `ctrl_*` and
`drop_interference` counters (only when non-zero) and a `coexistence` summary when the model is enabled.

## 2. Sub-1 GHz coexistence model

### Scope

HaLow (902–928 MHz in the US) and IEEE 802.15.4g SUN-FSK TSCH share the Sub-1 GHz ISM band. Cooja simulates TSCH
with its own radio medium and ns-3 simulates HaLow with its own channel; neither sees the other's energy. The model
adds the interaction at the one place where both meet in this architecture: **every packet that crosses the bridge
also crosses exactly one TSCH hop at the border router** (uplink: received by the BR just before entering the bridge;
downlink: transmitted by the BR right after leaving it). It is a bridge-level abstraction of that hop, not a
replacement for Cooja's radio medium: multi-hop TSCH links inside the cluster are not affected.

### Per packet

1. **Timeslot.** Downlink: the BR transmits in the first slot starting at or after `t_rx`; uplink: the last slot whose
   frame ended by `t_tx`. `ASN = t // tsch_timeslot_us`; the frame occupies
   `[ASN·ts + tsch_tx_offset_us, + tsch_frame_us)`.
2. **Channel.** `hopping_sequence[ASN mod len]` (channel offset 0, as in the minimal schedule), with blacklisted
   channels removed. Channel `c` is centred at `tsch_ch0_mhz + c · tsch_channel_spacing_mhz`.
3. **Spectral overlap.** `|f_tsch − halow_center_mhz| < (tsch_channel_bw_mhz + halow_bw_mhz) / 2`, where
   `halow_bw_mhz` is `halow_network.channel_mhz`.
4. **Temporal overlap.** HaLow is busy at some time inside the TSCH frame.
5. **Loss.** Drop with probability `per_overlap` if both overlaps hold, otherwise `per_base`. The uniform draw is
   `SHA-256(seed | direction | sender | t_tx | index)`, so it does not depend on processing order or Python's hash seed.

With the defaults (16 channels `0, 4, …, 60` from 902.2 MHz, 200 kHz; HaLow 1 MHz at 906.5 MHz) channels 20 and 24
overlap the HaLow channel; with a 2 MHz HaLow channel the same two do.

### HaLow activity

| `halow_activity` | Source |
|---|---|
| `ns3` (default) | the real AP/STA PHY TX intervals reported by ns-3 as `halow_tx`; beyond the telemetry horizon (the current window), a predicted beacon schedule |
| `model` | the predicted beacon schedule plus the airtime of every bridged packet (`preamble_us + 8·bytes / data_rate_kbps`) |

Both add optional **background load** from neighbouring HaLow BSSs: one burst of `background_load × beacon interval`
per beacon interval, at a seed-derived offset. The beacon schedule uses `beacon_airtime_us`, `beacon_phase_us` and
the scenario's beacon interval, and is updated at run time by `halow_config` / `beacon_phase` records.

Uplink packets see the telemetry of their own window. Downlink hops lie in the future when the packet is routed, so
they see telemetry up to the current window plus the predicted beacons and background load; the model stays causal.

### Feedback (`mode: blacklist`)

Each overlap increments a per-channel counter. When a counter reaches `blacklist_threshold`, the channel is removed
from the model's hopping sequence **at the next window boundary** and a `channel_blacklist` record is queued for the
TSCH clients. Later hops on the remaining channels avoid the HaLow band, so the loss rate drops after the learning
phase.

### Configuration

```yaml
cross_layer:
  enabled: true             # ns-3 --ctrl=1 (telemetry) and the broker's ctrl_trace.jsonl
coexistence:
  enabled: true
  mode: per                 # per | blacklist
  seed: null                # null = simulation.seed
  halow_activity: ns3       # ns3 | model  (ns3 enables the ns-3 telemetry even if cross_layer is off)
  halow_center_mhz: 906.5
  tsch_ch0_mhz: 902.2
  tsch_channel_spacing_mhz: 0.2
  tsch_channel_bw_mhz: 0.2
  tsch_hopping_sequence: [0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44, 48, 52, 56, 60]
  tsch_timeslot_us: 10000
  tsch_tx_offset_us: 2120
  tsch_frame_us: 4256
  beacon_airtime_us: 1500
  beacon_phase_us: 0
  background_load: 0.0      # 0..1
  data_rate_kbps: 300       # model mode: airtime of bridged packets
  preamble_us: 560
  per_overlap: 0.9
  per_base: 0.0
  blacklist_threshold: 3
```

`scripts/generate_scenario.py` validates the section, writes `coexistence.json` into the run directory and adds
`--coexistence`/`--ctrl-trace` to the broker arguments and `--ctrl=1` to the ns-3 arguments.
`analysis/analyze_lockstep.py` attributes the dropped packets to `coexistence_tsch_uplink` /
`coexistence_tsch_downlink` instead of the HaLow segments.

## 3. Benchmark pipeline

```bash
.venv/bin/python analysis/run_matrix.py configs/default.yaml configs/coexistence.yaml \
    configs/coexistence_blacklist.yaml configs/multi_gw_10n.yaml --seeds 1 2 3 --duration-s 120 \
    --out logs/matrix-3b --csv analysis/results_matrix.csv
.venv/bin/python analysis/plot_results.py analysis/results_matrix.csv --out docs/figures
```

`run_matrix.py` runs every scenario × seed sequentially through `scripts/run_lockstep.sh` (console output in
`<run_dir>.out`), analyzes each run with `--samples`, and rewrites the summary CSV after every run. `plot_results.py`
pools the per-packet samples of all seeds of a scenario and writes, as PDF and 300 dpi PNG plus a CSV of the plotted
numbers:

* `fig_segment_latency`: mean latency of the four segments of echoed packets (TSCH uplink, HaLow uplink, HaLow
  downlink, TSCH downlink, bridge delay included in the HaLow segments); the segments sum to the mean RTT;
* `fig_rtt_cdf`: empirical CDF of the end-to-end RTT;
* `fig_node_energy_pdr`: per-node TSCH radio duty cycle (Energest) and echo PDR, mean over seeds with min–max whiskers.

## 4. Tests

| File | Covers |
|---|---|
| `tests/test_ctrl_channel.py` | CTRL encoding/validation, reserved names, capability gating, deterministic routing order, byte-identical legacy `ADVANCE`, broker-addressed telemetry, end-to-end ZeroMQ run with fake clients |
| `tests/test_interference.py` | config validation, spectral overlap, slot mapping, beacon/background/telemetry activity, deterministic PER, blacklist feedback, broker integration, run-to-run determinism over ZeroMQ |
| `tests/test_generate_scenario.py` | Phase 3B sections off by default (Phase 3A arguments unchanged), rendering and validation |
| `tests/test_analysis_pipeline.py` | `run_matrix` summary rows and `plot_results` figures on synthetic runs |

The GitHub Actions workflow `.github/workflows/ci.yml` runs pyflakes, the pytest suite, the generator over every
bundled configuration and a shell syntax check on Python 3.11 and 3.12.
