# Phase 3B/3C: Cross-Layer Control Channel, Sub-1 GHz Coexistence Model and Closed Loop

Sections 1-4 describe Phase 3B. Phase 3C (sections 5-6) closes the control loop inside Cooja — the border router
applies channel blacklists to the live TSCH hopping sequence and the TSCH senders align their uplink to the HaLow
RAW phase — and builds the Contiki firmware of every run in a private directory.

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
| `beacon_phase` | ns-3 (`--beaconCtrl=1`, 3C) or any → `broker` | `tbtt_us`, optional `airtime_us` (overrides the predicted beacon phase; feeds the phase aligner) |
| `traffic_period` | fake Cooja client (`--ctrl-peer`) → peer | `node`, `period_us`, `jitter_us` (BR → AP traffic notice) |
| `channel_blacklist` | broker (coexistence, blacklist mode) → TSCH clients | `t_us`, `channels`, `hopping_sequence`; with a radio-channel mapping (3C) also `radio_channels`, `radio_hopping_sequence` |
| `raw_phase` | broker (phase aligner, 3C) → Cooja | `version`, `beacon_us`, `tbtt_us`, `airtime_us`, `targets: [[br, target_offset_us, slot_start_us, slot_us], ...]` |
| `tsch_hopping` | Cooja border router (3C) → `broker` | `br`, `net_us`, `asn`, `version`, `sequence` (IEEE 802.15.4 channels in use) |
| `br_status` | Cooja border router (3C), every telemetry period → `broker` | `br`, `net_us`, `asn`, `queue`, `routes`, `hop_len`, `hop_version` |

The ns-3 client logs received records as `CTRL_RX` events. In Phase 3B the Cooja plugin did not announce `ctrl`, so
blacklist records addressed to it were only counted and logged; since Phase 3C it announces the capability when
`cross_layer.cooja_ctrl` (or a feature that needs it) is on and applies them (section 5).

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
| `tests/test_generate_scenario.py` | Phase 3B sections off by default (Phase 3A arguments unchanged), rendering and validation; Phase 3C run-private firmware, closed-loop and phase-alignment rendering and validation; Phase 4A example/ablation configs (rendering, STA sleep cycle below the AP MAC queue lifetime) |
| `tests/test_closed_loop.py` | Phase 3C RAW slot layout, phase aligner (emission on change, integer-only records), closed-loop coexistence model (blacklist effective only once reported, radio-channel mapping, network-time ASN alignment), broker routing of `raw_phase` |
| `tests/test_analysis_pipeline.py` | `run_matrix` summary rows (Phase 3C columns included) and `plot_results` figures, `--prefix`, `--compare` and `--ablation`, on synthetic runs |

The GitHub Actions workflow `.github/workflows/ci.yml` runs pyflakes, the pytest suite, the generator over every
bundled configuration and a shell syntax check on Python 3.11 and 3.12.

The Java plugin's SLIP/JSON self-test (`contiki-side/cooja-lockstep/test/LockstepSelfTest.java`, run by
`scripts/build_cooja_lockstep.sh`) covers the Phase 3C bridge control frames and the JSON writer.

## 5. Phase 3C: closed loop inside Cooja

### Data path

```
ns-3 ──halow_config, halow_tx, beacon_phase──▶ broker ──channel_blacklist, raw_phase──▶ Cooja plugin
  ▲                                              ▲                                          │ SLIP "#HBH" / "#HBS"
  │                                              └──────tsch_hopping, br_status (CTRL)──────┤ SLIP "#HBJ"
  └──────────────── data packets (unchanged) ─────────────────────────────────────────── border router
                                                                                            │ UDP ff02::1:9101
                                                                                        TSCH senders
```

Every arrow is deterministic: CTRL records cross the broker at window boundaries (section 1), SLIP frames are
written by the plugin on the Cooja simulation thread at the window start, and the TSCH side acts at instants of TSCH
network time.

### Bridge control frames on the border router's serial line

The plugin and the border router share the SLIP line that carries IPv6. Control frames start with `#HB` and can never
be IPv6 (whose first byte is `0x6X`); in Contiki they reach `tcpip_input()` like any SLIP frame and are consumed by a
`netstack_ip_packet_processor` before the IPv6 stack sees them.

| Frame | Direction | Payload (big-endian) |
|---|---|---|
| `#HBH` | plugin → BR | `version u16`, `lead_ms u16`, `len u8`, `channels[len]`: new hopping sequence |
| `#HBS` | plugin → BR | `version u16`, `beacon_us u32`, `target_delay_us u32`: time from now to the next uplink target |
| `#HB?` | BR → plugin | request for the current state (sent once TSCH runs; the plugin re-sends the cached frames) |
| `#HBJ` | BR → plugin | `{"kind": ..., "data": {...}}` telemetry, forwarded to the broker as `CTRL` with the frame's virtual time |

### Interference-aware channel blacklisting (`cross_layer.tsch_blacklist`)

1. The coexistence model (blacklist mode) decides to drop a channel and emits `channel_blacklist` with the
   remaining sequence translated to IEEE 802.15.4 radio channels: entry *i* of `tsch_network.hopping_sequence` (the
   channels Cooja hops over) is entry *i* of `coexistence.tsch_hopping_sequence` (the Sub-1 GHz frequency plan).
2. The plugin writes `#HBH` to every border router.
3. The border router picks a switch instant in TSCH network time (`tsch_get_network_uptime_ticks()`, derived from the
   ASN and therefore common to every synchronized node), at least `cross_layer.hop_switch_lead_ms` ahead and in the
   middle of a timeslot, and announces `{version, switch time, sequence}` to its cluster with link-local multicast UDP
   (three times, 0.5 s apart; re-announced every 5 s). Nodes relay a new version once (bounded flood for multi-hop
   clusters) and install it with a timer at the switch instant, so the whole cluster changes channels between the
   same two timeslots. If another update arrives while a switch is pending, the border router queues it instead of
   cancelling the pending switch, which nodes may already have scheduled.
4. Nodes that missed the announcements still converge: EBs carry the hopping-sequence IE
   (`TSCH_PACKET_CONF_EB_WITH_HOPPING_SEQUENCE`) and Contiki adopts its time source's sequence from its EBs.
5. After the switch the border router reports `tsch_hopping`. With `closed_loop: true` (set by the generator when
   Cooja reports telemetry and a radio-channel mapping exists) the coexistence model takes the channel of every hop
   from the sequence the border router reported for that time, and the ASN from the reported TSCH network time
   (`net_us` paired with the frame's virtual time), instead of from its own decisions and `t // timeslot`. A
   blacklist decision therefore only protects packets once the TSCH network really avoids the channel.

### HaLow RAW phase alignment (`cross_layer.cross_layer_sync`)

ns-3 buffers the AP's reply for the dozing ghost STA until that STA's next RAW slot. A packet that reaches the bridge
outside the STA's slot waits for the slot, and its reply then waits for the slot of the next beacon interval; a
packet that arrives late inside the slot is sent at once and its reply waits the least. Alignment:

1. ns-3 (`--beaconCtrl=1`) reports `beacon_phase`: the TBTT is the time of the AP's `S1gBeaconBroadcasted` trace,
   the airtime that of the AP PHY transmission starting within 2 ms of it; a record is sent only when the phase changes.
2. The broker's phase aligner (`bridge/closed_loop.py`, `--phase-align`) computes the RAW slot of the STA that serves
   each border router (same layout rules as the ns-3 client and the 802.11ah STA MAC) and sends `raw_phase` with the
   target offset = end of the slot − `cross_layer.sync_guard_us`.
3. The plugin converts the target to a delay from the current virtual time (`#HBS`); the border router converts it
   to a phase of TSCH network time and announces it like a hopping update.
4. A sender holds each periodic packet (at most `sync_max_wait_ms`; the send period is unchanged) and hands it to
   TSCH in time for the first shared cell (6TiSCH minimal schedule: timeslot 0 of every slotframe) whose reception at
   the border router falls in the `sync_window_us` window that ends at the target. The packet is queued 3 ms after the
   previous shared cell starts: in Cooja, a packet queued 2 ms before the target cell was always sent one slotframe
   later (measured; the cause inside the TSCH slot operation has not been isolated, see
   [`upstream_contributions/contiki_ng_notes.md`](upstream_contributions/contiki_ng_notes.md)).

### Configuration

```yaml
tsch_network:
  hopping_sequence: [11, 12, 13, 14, 15, 16, 17, 18]   # null = Contiki default (single channel 20)
  eb_period_s: 1                                       # null = Contiki default (multi-channel joins faster)
cross_layer:
  enabled: true
  cooja_ctrl: true          # plugin caps ["ctrl"], BR telemetry; implied by the two switches below
  tsch_blacklist: false     # apply channel_blacklist in Contiki (needs coexistence mode blacklist + hopping_sequence)
  cross_layer_sync: false   # RAW phase alignment (also enables ns-3 --ctrl=1 --beaconCtrl=1)
  hop_switch_lead_ms: 3000
  sync_guard_us: 4000
  sync_window_us: 10000
  sync_max_wait_ms: 1000
coexistence:
  tsch_hopping_sequence: [0, 8, 16, 20, 24, 32, 40, 48]  # same length as tsch_network.hopping_sequence
```

All Phase 3C switches are off by default; with them off the generated firmware configuration, plugin configuration
and broker/ns-3 arguments are those of Phase 3B (only the firmware location changes, section 6).

### Results

Matrix: `configs/closed_loop_{baseline,blacklist,sync,combined}.yaml` × seeds 1–3, 120 s virtual time, Δ = L = 1 ms
(summary in [`analysis/results_closed_loop.csv`](../analysis/results_closed_loop.csv)). Six TSCH nodes send every 2 s
over an 8-channel hopping sequence (radio channels 11–18 ↔ model channels 0–48, two of which overlap the 1 MHz HaLow
channel), with 50 % background HaLow load and two STAs sharing the beacon interval as RAW slots. The baseline has the
closed-loop telemetry on and both features off; (c) Combined (Phase 4A) switches both on.

| Mean over 3 seeds (min–max) | Baseline | (a) Blacklisting | (b) RAW phase align | (c) Combined |
|---|---|---|---|---|
| Echo PDR | 71.8 % (69.5–73.4) | **95.1 %** (93.6–96.5) | 68.5 % (67.6–69.2) | **95.7 %** (95.4–96.2) |
| Uplink PDR at the AP | 88.4 % | 98.5 % | 84.2 % | 98.6 % |
| Coexistence drops per run | 77.3 (70–85) | **6.0** (5–7) | 86.3 (83–92) | 6.7 (6–7) |
| BR hops overlapping HaLow / checked | 89 / 541 | 7 / 574 | 98 / 537 | 7 / 581 |
| Hopping-sequence switches | – | 2 (both overlapping channels, at 27–35 s) | – | 2 |
| HaLow latency (uplink + downlink), mean | 113.6 ms | 112.6 ms | **104.0 ms** | 107.0 ms |
| HaLow uplink / downlink, median | 8.8 / 104.6 ms | 6.6 / 98.8 ms | **4.2 / 90.6 ms** | **4.2** / 92.0 ms |
| TSCH uplink, median | 47.9 ms | 66.2 ms | 59.3 ms | 88.3 ms |
| RTT mean (pooled median / p95) | 412 ms (277 / 1249) | 613 ms (301 / 2758) | 397 ms (269 / 1050) | 475 ms (329 / 1349) |
| Packets held for alignment, mean hold | – | – | 294 per run, 44 ms | 295 per run, 44 ms |
| Radio duty cycle (mean per node) | 14.0 % | 14.1 % | 14.2 % | 14.2 % |
| Clock drift | 0.0 ms | 0.0 ms | 0.0 ms | 0.0 ms |

* **Blacklisting closes the loop as intended.** Both overlapping channels are removed in every seed; each switch is
  applied by all seven motes at the same ASN, and the coexistence model, which follows the sequence the border router
  reports, sees overlaps drop from 89 to 7 per run (the remaining ones precede the switches). Echo PDR rises by
  23 points. Latency statistics are over delivered packets, and blacklisting delivers a third more of them; seed 2
  forms its network late (nodes join RPL at 16–20 s) and its queues stay long until ~60 s, which inflates the mean RTT
  (1082 ms for that seed, 334 and 424 ms for the others) and the p95.
* **RAW phase alignment shortens the HaLow segment.** Uplink packets reach the bridge late inside their STA's RAW
  slot, so the HaLow uplink median halves and the echo leaves the AP one RAW slot earlier (downlink median −14 ms);
  the mean RTT and its spread decrease. The cost is the hold on the TSCH side (TSCH uplink median +11 ms). Aligning
  the border router's traffic to the RAW slot also aligns it with HaLow's own transmissions, so on a hopping
  sequence that still contains overlapping channels the coexistence losses grow (77 → 86 per run) and echo PDR drops
  by 3 points. Phase alignment therefore pays off when the overlapping channels are blacklisted or the bands are
  separated; the two switches can be combined.
* **Combined (Phase 4A): the protections compose, the TSCH costs add up.** With both switches on, blacklisting removes
  the same two channels in every seed and the coexistence losses stay at the blacklisting level (6.7 per run), so
  the aligned border-router hop no longer collides with HaLow: echo PDR is the highest of the four conditions
  (95.7 %, the narrowest spread across seeds). Phase alignment keeps its HaLow benefit (uplink median 4.2 ms, HaLow
  mean −6.6 ms vs. the baseline). The price is on the TSCH side: the TSCH uplink median (88 ms) exceeds that of
  either feature alone (66 and 59 ms), so the RTT median (329 ms pooled) is above all other conditions while the RTT
  mean (475 ms) and p95 stay well below those of blacklisting alone. A plausible cause, not isolated: the coexistence
  model drops downlink echoes before they enter TSCH (about 41 per baseline run), so with blacklisting more echoes
  occupy the single shared cell that the uplink also uses (blacklisting alone: +18 ms), and alignment confines the
  uplink to the few shared cells inside its window (+11 ms alone). The combination is the right choice when delivery matters
  more than median latency; a dedicated TSCH cell for the border router's parent links (instead of the single
  shared minimal-schedule cell) is the obvious next step to recover the TSCH latency.
* Determinism and isolation: a rerun of seed 1 of the blacklisting, the sync and the combined scenario is byte-identical to the
  matrix run (delivery trace, Cooja events, ns-3 log, virtual CSV and `ctrl_trace.jsonl`), and `configs/default.yaml`
  with Phase 3C code is byte-identical to the Phase 3B run. These three reruns were executed in parallel, each with its
  own compile-time configuration in its own firmware directory.

![Closed-loop comparison](figures/closed_loop_fig_closed_loop.png)

Further figures for the matrix: `docs/figures/closed_loop_fig_segment_latency.*`, `closed_loop_fig_rtt_cdf.*`,
`closed_loop_fig_node_energy_pdr.*`.

## 6. Per-run build isolation

`scripts/generate_scenario.py` copies `contiki-side/apps` (without build outputs) into `<run_dir>/firmware/` and
writes `scenario-conf.h` there; the generated `.csc` points Cooja at these sources and passes the project-local
`CONTIKI` path. `common-tsch-conf.h` includes `scenario-conf.h` from its own directory, so each run compiles against
its own header into its own `build/` directory. Consequences:

* two runs with different compile-time values (slotframe length, hopping sequence, closed-loop switches) can be
  generated and executed back to back or in parallel (with different broker ports) without overwriting each other's
  header, objects or firmware images;
* the shared source tree is never modified by a run, and a run directory documents the exact firmware sources it used;
* `scenario-conf.h` is rewritten only when its content changes, so regenerating into an existing run directory does
  not force a rebuild. The cost is one full firmware build per run (a few seconds with `-j`).
