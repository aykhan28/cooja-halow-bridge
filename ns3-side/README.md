# ns3-side

ns-3-802.11ah side. Source: `../third_party/ns-3-802.11ah`.

| Path | Contents |
|---|---|
| `scratch/halow_tap_bridge.cc` | Phase 1B: 1 AP + 1 STA S1G cell with RAW, `RealtimeSimulatorImpl`, STA attached to a host tap via `TapBridge` (UseLocal), IPv6 UDP echo on the AP. |
| `scratch/halow_lockstep_bridge.cc` | Phase 2: same cell under `DefaultSimulatorImpl`, driven by the ZeroMQ broker (Stop/Run per window). A ghost STA injects broker packets with `WifiNetDevice::Send` and captures unicast IPv6 replies with a promiscuous protocol handler. |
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

## Phase 1B scenario: `scratch/halow_tap_bridge.cc`

`scripts/waf.sh` copies `ns3-side/scratch/*.cc` into ns-3 `scratch/` on every invocation.
Important fork behaviors (discovered during runs):
- **AID = lower 13 bits of STA MAC** (`ApWifiMac::SendAssocResp`). `--staMac` must match an AID in the RAW group (default `02:00:00:00:00:01` → AID 1).
- TapBridge `UseLocal`: host tap MAC = STA MAC (otherwise MAC changes and corrupts the AID table).
- `Ipv6Interface` does not add link-local to the interface for Mac48 → scenario adds it manually (otherwise ND fails + assert).
- A TIM-sleeping STA misses the AP's multicast NS → AP default route next-hop = host tap link-local, with a PERMANENT ND entry for this neighbor (`--staticNeighbor=1`).
