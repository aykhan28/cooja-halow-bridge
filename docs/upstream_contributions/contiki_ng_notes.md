# Contiki-NG: assessment for upstream contributions

Tree used by cooja-halow-bridge: [contiki-ng/contiki-ng](https://github.com/contiki-ng/contiki-ng) `develop` at
`b6492b2` (2026-12-09), cloned into `third_party/contiki-ng` and used **without modification**.

## Verdict

No Contiki-NG core bug was confirmed during Phases 1–4A, and none had to be patched: everything the bridge needs
(SLIP border router, TSCH/RPL, run-time hopping-sequence changes, Energest, Cooja) works with the upstream sources plus
application-level code in `contiki-side/apps/`. There is therefore no bug-fix patch to submit. Three observations may
be worth an upstream issue or a small enhancement once they are reduced to minimal examples.

## Observations

### 1. Packet queued just before a shared TSCH cell is sent one slotframe later (unexplained, Cooja)

*What we measured (Phase 3C RAW phase alignment):* an application packet handed to TSCH 2 ms before the next shared
cell of the 6TiSCH minimal schedule (slotframe 3, 10 ms timeslots, Cooja mote, `CLOCK_SECOND` = 1000) was always sent
one slotframe (30 ms) later than that cell, never in it. Queuing it 3 ms after the start of the *previous* shared cell
makes it go out in the intended cell. `contiki-side/apps/halow-ctrl.c` uses the latter.

*What the code says:* `tsch_slot_operation()` (`os/net/mac/tsch/tsch-slot-operation.c`) picks the packet for a link
at the start of the slot (`get_packet_and_neighbor_for_link()`), so a packet queued 2 ms earlier should be eligible.
The cause has not been isolated; candidates are the shared-link backoff state of the neighbour queue, the time at
which the Cooja mote's process context runs relative to the rtimer that starts the slot, or our conversion between
TSCH network time and slot boundaries.

*Status:* **not a confirmed bug.** Before reporting it, reproduce it in a two-node Cooja simulation that only queues
packets at controlled offsets from slot boundaries (`tsch_get_network_uptime_ticks()`), and log the ASN of each
transmission.

### 2. No public API to change the hopping sequence of a running network

`tsch_hopping_sequence[]` and `tsch_hopping_sequence_length` are global variables; the only built-in way to change
them at run time is the hopping-sequence IE in EBs, which a node applies when it receives an EB from its time source
(`tsch.c`, EB processing) — at a different ASN on every node. cooja-halow-bridge switches a whole cluster at one
ASN by writing the arrays directly (`memcpy` + `TSCH_ASN_DIVISOR_INIT`) at a time agreed by an application-level
announcement and keeps the EB IE (`TSCH_PACKET_CONF_EB_WITH_HOPPING_SEQUENCE`) as fallback.

*Possible enhancement:* `int tsch_set_hopping_sequence(const uint8_t *seq, uint8_t len)` with validation and a
callback, and optionally a variant that takes effect at a given ASN. This is a feature proposal, not a fix.

### 3. Sending from an IP packet processor callback reuses `uip_buf`

`netstack_ip_packet_processor.process_input` runs inside `tcpip_input()` while the received packet is still in
`uip_buf`. Sending a UDP datagram from that callback (here: the first announcement after a `#HBH` frame) overwrites
the buffer that is being processed. cooja-halow-bridge defers such sends with a one-tick `ctimer`. This is the
expected behaviour of uIP's single shared buffer, not a bug; a sentence in the `netstack.h` documentation of the
processor API would help.

## Not Contiki-NG issues

* Cooja expects the firmware of a mote type at `<source directory>/build/cooja/<id>.cooja`; the bridge's per-run
  build directories follow this convention.
* The one-slotframe effect above is the only TSCH timing behaviour we could not explain from the sources; RPL,
  6LoWPAN and SLIP behaved as documented in all runs.
