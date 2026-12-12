# ns3-side

ns-3-802.11ah side. Source: `../third_party/ns-3-802.11ah`.

| Path | Contents |
|---|---|
| `scratch/halow_tap_bridge.cc` | Phase 1B: 1 AP + 1 STA S1G cell with RAW, `RealtimeSimulatorImpl`, STA attached to a host tap via `TapBridge` (UseLocal), IPv6 UDP echo on the AP. |
| `scratch/halow_lockstep_bridge.cc` | Phase 2/3A: S1G cell with 1..63 ghost STAs under `DefaultSimulatorImpl`, driven by the ZeroMQ broker (Stop/Run per window). Each ghost STA injects broker packets with `WifiNetDevice::Send` and captures unicast IPv6 replies with a promiscuous protocol handler; per-STA MAC/PHY statistics are written as JSON. |
| `scratch/zmq_smoke.cc` | Link test for libzmq inside the ns-3 build. |
| `patches/` | `0001-py3-gcc13-build-fixes.patch` (build fixes + 802.11ah IPv6 fixes) against `patches/BASE_COMMIT`. |
| `pyshim/` | Python 3.12 compatibility shims for waf 1.8.19 (`imp`, `open(..., 'rU')`). |

The upstream fork is https://github.com/imec-idlab/IEEE-802.11ah-ns-3 (pinned in `patches/BASE_COMMIT`).
`scripts/waf.sh` links libzmq with `-Wl,--no-as-needed -lzmq` (a plain `-lzmq` is dropped by `--as-needed` because waf
places link flags before the object files).

## Build (Python 3.12 + GCC 13)

```bash
cd third_party/ns-3-802.11ah && git checkout $(cat ../../ns3-side/patches/BASE_COMMIT) \
  && git apply ../../ns3-side/patches/0001-py3-gcc13-build-fixes.patch && cd ../..
scripts/waf.sh configure --enable-examples --enable-tests   # CXXFLAGS_EXTRA default: -Wno-error -Werror=return-type
scripts/waf.sh build > logs/build-ns3.log 2>&1
```

- `pyshim/`: `imp` and `open(...,'rU')` compatibility for waf 1.8.19; `scripts/waf.sh` fixes `raise StopIteration` (PEP 479) in waflib.
- `patches/0001-...`: 5 build scripts ported to Python 3 (fissix/2to3), `file()`→`open()`, md5 `.encode()`; C++: `delete`→`delete[]` (tcp-client, TCPFirmwareServer), `return-type` (s1g-raw-control, SimpleTCPClient), `SetReference` default frequency, `TcpSocketBase::m_state` protected, removed Tahoe/Reno from `tcp-variants-comparison`.
  802.11ah IPv6 fixes (Phase 1B): `ap-wifi-mac.cc` ForwardDown entered an infinite loop on unbounded AID lookup for group addresses (IPv6 multicast) → `IsGroup()` + bounds-checked lookup; `edca-txop-n.cc` `m_sleepList.find()->second` end() dereference (UB) → guard.

## Lockstep scenario: `scratch/halow_lockstep_bridge.cc`

Normally started by `scripts/run_lockstep.sh` with the arguments rendered from the YAML scenario (`<run_dir>/ns3.args`).

| Option | Meaning |
|---|---|
| `--numStas` | Ghost STAs (1..63, one TIM block). STA k gets MAC `02:00:00:00:HH:LL` = k, hence AID k. |
| `--subnets` | Cooja-side subnets and the STA serving each, e.g. `fd00::/64@1,fd00:0:0:1::/64@2`. A broker packet is sent by the STA serving its source address; the AP routes each subnet to that STA. |
| `--channelWidth`, `--beaconUs`, `--dtimPeriod` | 1 or 2 MHz (300 / 650 kbit/s MCS), beacon interval, DTIM period. |
| `--rawGroups`, `--rawSlotUs` | AIDs 1..N are split into contiguous RAW groups, one slot per STA of a group. Slot duration is `500 + 120 * count` us; `0` fills the beacon interval minus 6 ms (Phase 1B layout). Format 1 (count < 2048, at most 7 slots per group) is used when possible, otherwise format 0 (count < 256, at most 63 slots). |
| `--statsJson` | Per-STA JSON at the end: `tx_pkts`, `rx_pkts`, `mac_tx_drop`, `uplink_retries` / `downlink_retries` (failed data attempts of the STA and of the AP towards it), final failures, `sleep_periods`, time per PHY state (`idle`, `cca_busy`, `tx`, `rx`, `switching`, `sleep`) and `sleep_ratio`. |
| `--ctrl` | Phase 3B cross-layer channel (default off): announces `caps: ["ctrl"]`, sends `halow_config` in the first window and `halow_tx` (AP/STA PHY TX intervals `[start_us, duration_us, node]`) in every window with HaLow transmissions to the broker, and logs received control records as `CTRL_RX`. See [`docs/cross_layer.md`](../docs/cross_layer.md). |

Routing detail: the default route of the AP points to the link-local address of the first subnet's STA (as in
Phase 2). Further subnets use an on-link global next hop (EUI-64 of the STA MAC in the AP prefix) with a PERMANENT ND
entry, because for non-default routes this ns-3 version selects the source address from the gateway: with a
link-local gateway the AP would answer from `fe80::`, and RPL does not forward link-local sources.

## Phase 1B scenario: `scratch/halow_tap_bridge.cc`

`scripts/waf.sh` copies `ns3-side/scratch/*.cc` into ns-3 `scratch/` on every invocation.
Important fork behaviors (discovered during runs):
- **AID = lower 13 bits of STA MAC** (`ApWifiMac::SendAssocResp`). `--staMac` must match an AID in the RAW group (default `02:00:00:00:00:01` → AID 1).
- TapBridge `UseLocal`: host tap MAC = STA MAC (otherwise MAC changes and corrupts the AID table).
- `Ipv6Interface` does not add link-local to the interface for Mac48 → scenario adds it manually (otherwise ND fails + assert).
- A TIM-sleeping STA misses the AP's multicast NS → AP default route next-hop = host tap link-local, with a PERMANENT ND entry for this neighbor (`--staticNeighbor=1`).
