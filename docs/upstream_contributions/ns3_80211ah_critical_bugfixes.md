# ns-3 802.11ah: critical runtime fixes (issue and pull request text)

Submitted upstream: [imec-idlab/IEEE-802.11ah-ns-3#29](https://github.com/imec-idlab/IEEE-802.11ah-ns-3/pull/29).

Target: [imec-idlab/IEEE-802.11ah-ns-3](https://github.com/imec-idlab/IEEE-802.11ah-ns-3), base commit
`771764a23e7b204ed398cc10731394812b4ff409` (2021-05-17).
Patch: [`ns3_80211ah_critical_bugfixes.patch`](ns3_80211ah_critical_bugfixes.patch) (`git am` format, 5 files,
+29/−8). It is independent of the build patch [`ns3_80211ah_py3_gcc13.patch`](ns3_80211ah_py3_gcc13.md): each applies
on its own to the base commit, and together they are equivalent to `ns3-side/patches/0001-py3-gcc13-build-fixes.patch`
of this repository except for comments and one error message.

```bash
cd IEEE-802.11ah-ns-3 && git checkout 771764a23 && git am /path/to/ns3_80211ah_critical_bugfixes.patch
```

Verification in cooja-halow-bridge: the three Wi-Fi sources build with `-Wall -Werror=return-type` (GCC 13.3), and
every lockstep run of this repository (Phases 2–4A, 1–63 STAs, IPv6 unicast and multicast through the AP) runs with
these fixes.

---

## Issue

**Title:** AP hangs in `ApWifiMac::ForwardDown` on IPv6 multicast; `end()` dereferences in `EdcaTxopN` and
`S1gRawCtr`; `new[]`/`delete` mismatches

**Summary**

Four defects cause hangs, undefined behaviour or heap corruption at run time. The first one makes the AP unusable
for IPv6: the simulation stops making progress as soon as the AP forwards its first IPv6 multicast frame (for
example a neighbour solicitation to `33:33:ff:xx:xx:xx`).

1. **Infinite loop in `ApWifiMac::ForwardDown` (`src/wifi/model/ap-wifi-mac.cc`).**
   ```cpp
   int aid = 0;
   if (!to.IsBroadcast ())
   {
     do {aid++;}
     while (m_AidToMacAddr.find(aid)->second != to);
   ```
   `IsBroadcast ()` is true only for `ff:ff:ff:ff:ff:ff`. For any other group address (IPv6 multicast maps to
   `33:33:xx:xx:xx:xx`) and for a unicast address that is not associated, no entry of `m_AidToMacAddr` matches:
   `find (aid)` returns `end ()` once `aid` exceeds the table, `end ()->second` is dereferenced (undefined behaviour),
   and the loop does not terminate in practice.

2. **`end ()` dereference in `EdcaTxopN::NotifyAccessGranted` (`src/wifi/model/edca-txop-n.cc`).**
   `m_sleepList.find (m_currentHdr.GetAddr1 ())->second` is read without checking for `end ()`. Group addresses and
   stations missing from `m_sleepList` take this path on the AP.

3. **Missing return in `S1gRawCtr::LookupLastTransmission` (`src/wifi/model/s1g-raw-control.cc`).**
   The function ends with `NS_ASSERT ("ERROR OCUURS");`, which is always true (a non-null string literal), and then
   falls off the end of a function returning an iterator: undefined behaviour, and a hard error with
   `-Werror=return-type`.

4. **`new[]` released with `delete`** in `TcpClient::ReceivePacket`, `TcpClient::Write`, `TcpClient::Flush`,
   `TcpClient::ReadString` (`src/applications/model/tcp-client.cc`) and `TCPFirmwareServer::SendFirmwareBlock`
   (`scratch/test/TCPFirmwareServer.cc`). GCC 13 reports `-Wmismatched-new-delete`; with ASan it is a
   `alloc-dealloc-mismatch` error.

**How to reproduce (defect 1)**

Install the IPv6 stack on an AP and at least one associated STA (`InternetStackHelper` + `Ipv6AddressHelper`) and
send any IPv6 packet from the AP's side: address resolution makes the AP send a neighbour solicitation to the
solicited-node multicast MAC `33:33:ff:..`. `ApWifiMac::ForwardDown` does not return and simulation time stops
advancing (in debug builds it may instead crash on the invalid iterator, depending on the heap layout).

**Environment:** base commit `771764a23`, Ubuntu 24.04, GCC 13.3, debug build.

---

## Pull request

**Title:** wifi: fix AP downlink hang on group/unknown addresses and memory errors

**Description**

This PR fixes four run-time defects (details and reproduction in #ISSUE):

| File | Change |
|---|---|
| `src/wifi/model/ap-wifi-mac.cc` | `ForwardDown`: test `IsGroup ()` instead of `IsBroadcast ()` (multicast has no AID, same path as broadcast); for unicast, drop the frame with a debug log if the destination is not associated, before the AID search. The search itself is unchanged for associated stations. |
| `src/wifi/model/edca-txop-n.cc` | `NotifyAccessGranted`: hold the frame only for a known, dozing unicast peer (`!IsGroup () && it != end () && it->second`); previously `find ()` could return `end ()` and was dereferenced. |
| `src/wifi/model/s1g-raw-control.cc` | `LookupLastTransmission`: replace the always-true `NS_ASSERT` with `NS_FATAL_ERROR` (with the AID) and return `end ()` so the function has a defined result. |
| `src/applications/model/tcp-client.cc`, `scratch/test/TCPFirmwareServer.cc` | `delete` → `delete[]` for buffers allocated with `new[]`. |

**Behaviour changes:** multicast frames from the AP are now queued like broadcast frames instead of hanging the
simulation. Unicast frames to stations that are not associated are dropped at the AP (with `NS_LOG_DEBUG`) instead of
looping. Results of existing IPv4 unicast scenarios are unchanged: the code paths for associated stations are
identical.

**Testing**

* Builds without warnings in the changed files with `-Wall -Werror=return-type` (GCC 13.3, `-std=c++11`).
* IPv6 unicast and multicast through the AP with 1–63 associated STAs in 1–2 RAW groups, dozens of runs of
  60–300 simulated seconds, in the [cooja-halow-bridge](https://github.com/aykhan28/cooja-halow-bridge)
  co-simulation, which hung without fix 1.
* Repeated runs are byte-identical (traces and logs), so the fixes introduce no non-determinism.

**Checklist:** one logical change per file; no API changes; no new dependencies.
