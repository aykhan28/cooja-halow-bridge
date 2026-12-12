/*
 * cooja-halow-bridge — Phase 3C closed-loop cross-layer control inside the TSCH network.
 *
 * Shared by the border router and the TSCH senders (compiled only when HALOW_CTRL_CONF_ENABLED is 1, which
 * scripts/generate_scenario.py sets in <run_dir>/firmware/scenario-conf.h when cross_layer.cooja_ctrl,
 * cross_layer.tsch_blacklist or cross_layer.cross_layer_sync is on).
 *
 * 1. Hopping-sequence update (channel blacklisting). The border router receives a new sequence from the bridge,
 *    picks a switch instant in TSCH network time (ASN-based, identical on every synchronized node) at least
 *    hop_lead_ms ahead, in the middle of a timeslot, and announces {version, switch time, sequence} to the
 *    cluster with link-local multicast UDP (ff02::1, port HALOW_CTRL_UDP_PORT), three times. Every node relays a
 *    new version once (bounded flood for multi-hop clusters) and installs the sequence at the switch instant, so
 *    the whole cluster changes channels in the same timeslot. Nodes that miss the announcement still converge:
 *    enhanced beacons carry the hopping-sequence IE (TSCH_PACKET_CONF_EB_WITH_HOPPING_SEQUENCE) and Contiki
 *    adopts the time source's sequence from its EBs; the border router also re-announces its state every 5 s.
 *
 * 2. HaLow phase (cross_layer_sync). The border router receives the HaLow beacon interval and the target phase
 *    (when an uplink packet should reach the bridge: shortly before the end of the serving STA's RAW slot),
 *    converts it to TSCH network time and announces it the same way. A sender then holds each uplink packet
 *    (at most HALOW_CTRL_CONF_SYNC_MAX_WAIT_MS) and hands it to TSCH in time for the first shared cell whose
 *    reception at the border router falls in the HALOW_CTRL_CONF_SYNC_WINDOW_US window before the target.
 *
 * UDP message (big-endian): 'H' 'C' type ...
 *   type 'H': version u16, switch_ms u32 (TSCH network time, ms), len u8, channels[len]
 *   type 'S': version u16, beacon_us u32, target_phase_us u32 (network time modulo beacon_us)
 */
#ifndef HALOW_CTRL_H_
#define HALOW_CTRL_H_

#include "contiki.h"

#ifndef HALOW_CTRL_CONF_ENABLED
#define HALOW_CTRL_CONF_ENABLED 0
#endif
#ifndef HALOW_CTRL_CONF_SYNC
#define HALOW_CTRL_CONF_SYNC 0
#endif
#ifndef HALOW_CTRL_CONF_SYNC_WINDOW_US
#define HALOW_CTRL_CONF_SYNC_WINDOW_US 10000
#endif
#ifndef HALOW_CTRL_CONF_SYNC_MAX_WAIT_MS
#define HALOW_CTRL_CONF_SYNC_MAX_WAIT_MS 1000
#endif

#define HALOW_CTRL_UDP_PORT 9101
#define HALOW_CTRL_MAX_CHANNELS 16
/* TSCH timeslot of the default 10 ms timing template; the shared cell of the 6TiSCH minimal schedule is at
 * timeslot 0 of a slotframe of TSCH_SCHEDULE_DEFAULT_LENGTH slots */
#define HALOW_CTRL_TIMESLOT_US 10000
/* a frame received in a shared cell reaches the bridge about this long after the cell starts
 * (TxOffset 2120 us + a short data frame) */
#define HALOW_CTRL_RX_OFFSET_US 5000
/* TSCH picks the packet for an active cell at the end of the previous active slot, so a packet queued shortly
 * before a cell waits a whole slotframe. The packet is therefore handed to TSCH this long after the START of the
 * previous shared cell (while that slot runs, its packet is already chosen; the decision for the target cell is
 * made at the end of that slot) */
#define HALOW_CTRL_ENQUEUE_AFTER_PREV_US 3000

#if HALOW_CTRL_CONF_ENABLED

/* Called once after the network stack is up. is_br: border router (announces) or sender (relays). */
void halow_ctrl_init(int is_br);

/* TSCH network time in microseconds (ASN-based, common to the cluster), or -1 if not associated. */
int64_t halow_ctrl_net_us(void);

/* Border router: install a new hopping sequence lead_ms (or later) from now and announce it. */
void halow_ctrl_br_set_hopping(uint16_t version, const uint8_t *seq, uint8_t len, uint16_t lead_ms);

/* Border router: HaLow phase. tbtt_delay_us / target_delay_us: time from now to the next TBTT / next target. */
void halow_ctrl_br_set_phase(uint16_t version, uint32_t beacon_us, uint32_t target_delay_us);

/* Called (border router) after a hopping sequence was installed; set by border-router.c to report it. */
extern void (*halow_ctrl_on_hopping_applied)(uint16_t version);

/* Version of the hopping sequence in use (0 = the compile-time default). */
uint16_t halow_ctrl_hopping_version(void);

/* Sender: clock ticks to hold the next uplink packet (0 = send now). */
clock_time_t halow_ctrl_sync_delay(void);

#endif /* HALOW_CTRL_CONF_ENABLED */
#endif /* HALOW_CTRL_H_ */
