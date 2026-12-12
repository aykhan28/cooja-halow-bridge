# contiki-side

Contiki-NG / Cooja side of the bridge. Firmware is built against `../third_party/contiki-ng`
(pinned to the commit in `BASE_COMMIT`); Cooja compiles it when a simulation is loaded.

| Path | Contents |
|---|---|
| `apps/border-router/` | TSCH + RPL-Lite border router (`rpl-border-router` module, SLIP fallback interface). Requests its /64 prefix with `?P` on the serial line. |
| `apps/tsch-udp-sender/` | TSCH node that sends a 24-byte telemetry payload (`HLW1` magic, node, length, seq, tx_us, ASN) to `fd01::1:9000` and logs `APP TX` / `APP RX echo ... rtt_ms=`. |
| `apps/common-tsch-conf.h` | Shared TSCH/RPL configuration. |
| `scenarios/mvp_1br_3tsch.csc` | Phase 1B real-time scenario: 1 BR + 3 nodes, `SerialSocketServer` on TCP 60001 for tunslip6, ScriptRunner logging with wall-clock stamps. |
| `scenarios/mvp_lockstep.csc` | Phase 2 template of the same network with `halowbridge.LockstepBridgePlugin`; `@...@` fields are filled in by `scripts/run_lockstep.sh`. |
| `cooja-lockstep/` | Cooja lockstep plugin (Java, JeroMQ): `src/halowbridge/{LockstepBridgePlugin,Slip,MiniJson}.java`, `cooja.config`, `test/` (SLIP/JSON self-test, JeroMQ interop smoke test). Built by `scripts/build_cooja_lockstep.sh` into `cooja-lockstep/lib/` (not committed). |

How the plugin works: it replaces tunslip6 on the border router's serial line (answers `?P` with `!P` + prefix,
deframes SLIP, forwards IPv6 frames to the broker in `READY`, injects broker deliveries as SLIP at `t_rx`), and blocks
the Cooja simulation thread in a barrier event exactly at every window boundary. See `docs/lockstep_design.md` §5.
