/*
 * cooja-halow-bridge — Phase 3C closed-loop cross-layer control inside the TSCH network (see halow-ctrl.h).
 */
#include "halow-ctrl.h"

#if HALOW_CTRL_CONF_ENABLED

#include <string.h>
#include "net/ipv6/simple-udp.h"
#include "net/ipv6/uip.h"
#include "net/mac/tsch/tsch.h"
#include "lib/random.h"
#include "sys/ctimer.h"
#include "sys/log.h"

#define LOG_MODULE "HCTL"
#define LOG_LEVEL LOG_LEVEL_INFO

#define MSG_HDR 3
#define MSG_HOPPING_LEN(n) (MSG_HDR + 2 + 4 + 1 + (n))
#define MSG_PHASE_LEN (MSG_HDR + 2 + 4 + 4)
#define REPEATS 3
#define REANNOUNCE (5 * CLOCK_SECOND)   /* re-announce state for nodes that joined late */
#define RELAY_JITTER_MS 200

void (*halow_ctrl_on_hopping_applied)(uint16_t version);

static struct simple_udp_connection conn;
static uip_ipaddr_t all_nodes;
static int is_border_router;

/* hopping sequence: version in use, and the pending one with its switch instant */
static uint16_t hop_version;
static uint16_t pend_version;
static uint8_t pend_seq[HALOW_CTRL_MAX_CHANNELS], pend_len;
static uint32_t pend_switch_ms;
static struct ctimer switch_timer;
/* border router: an update that arrived while another switch was pending (installed after it) */
static uint16_t queued_version, queued_lead_ms;
static uint8_t queued_seq[HALOW_CTRL_MAX_CHANNELS], queued_len;

/* HaLow phase: beacon interval and target phase in TSCH network time (senders, border router once associated) */
static uint16_t phase_version;
static uint32_t beacon_us, target_phase_us;
static uint8_t phase_valid;
/* border router: target instant in local clock time (converted to network time when announcing) */
static int64_t br_target_local_us;

static uint8_t msg_hop[MSG_HOPPING_LEN(HALOW_CTRL_MAX_CHANNELS)], msg_hop_len;
static uint8_t msg_phase[MSG_PHASE_LEN];
static struct ctimer hop_tx_timer, phase_tx_timer, reannounce_timer;
static uint8_t hop_tx_left, phase_tx_left;

/*---------------------------------------------------------------------------*/
static void
put_u16(uint8_t *p, uint16_t v) { p[0] = v >> 8; p[1] = v; }
static void
put_u32(uint8_t *p, uint32_t v) { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
static uint16_t
get_u16(const uint8_t *p) { return ((uint16_t)p[0] << 8) | p[1]; }
static uint32_t
get_u32(const uint8_t *p) { return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3]; }
static int
newer(uint16_t a, uint16_t b) { return (int16_t)(a - b) > 0; }
static int64_t
local_us(void) { return (int64_t)clock_time() * 1000000 / CLOCK_SECOND; }
/*---------------------------------------------------------------------------*/
int64_t
halow_ctrl_net_us(void)
{
  uint64_t ticks = tsch_get_network_uptime_ticks();
  if(ticks == (uint64_t)-1) {
    return -1;
  }
  return (int64_t)ticks * 1000000 / CLOCK_SECOND;
}
/*---------------------------------------------------------------------------*/
uint16_t
halow_ctrl_hopping_version(void)
{
  return hop_version;
}
/*---------------------------------------------------------------------------*/
static void
send_msg(const uint8_t *m, uint16_t len)
{
  simple_udp_sendto(&conn, m, len, &all_nodes);
}
/*---------------------------------------------------------------------------*/
static void
hop_tx(void *ptr)
{
  send_msg(msg_hop, msg_hop_len);
  if(hop_tx_left > 0 && --hop_tx_left > 0) {
    ctimer_set(&hop_tx_timer, CLOCK_SECOND / 2, hop_tx, NULL);
  }
}
/*---------------------------------------------------------------------------*/
static void
phase_tx(void *ptr)
{
  send_msg(msg_phase, MSG_PHASE_LEN);
  if(phase_tx_left > 0 && --phase_tx_left > 0) {
    ctimer_set(&phase_tx_timer, CLOCK_SECOND / 2, phase_tx, NULL);
  }
}
/*---------------------------------------------------------------------------*/
static void
apply_hopping(void *ptr)
{
  if(pend_len == 0 || pend_len > sizeof(tsch_hopping_sequence) || !newer(pend_version, hop_version)) {
    return;
  }
  memcpy(tsch_hopping_sequence, pend_seq, pend_len);
  TSCH_ASN_DIVISOR_INIT(tsch_hopping_sequence_length, pend_len);
  hop_version = pend_version;
  LOG_INFO("HOPPING applied version=%u len=%u asn=%lu\n", hop_version, pend_len,
           (unsigned long)tsch_current_asn.ls4b);
  if(halow_ctrl_on_hopping_applied != NULL) {
    halow_ctrl_on_hopping_applied(hop_version);
  }
  if(is_border_router && queued_len > 0) {
    /* the cluster has announced and installed the previous version: now announce the queued one */
    uint8_t len = queued_len;
    queued_len = 0;
    halow_ctrl_br_set_hopping(queued_version, queued_seq, len, queued_lead_ms);
  }
}
/*---------------------------------------------------------------------------*/
/* Store a pending sequence and arm the switch timer (network time switch_ms; late -> apply now). */
static void
schedule_hopping(uint16_t version, uint32_t switch_ms, const uint8_t *seq, uint8_t len)
{
  int64_t now = halow_ctrl_net_us();
  int64_t wait_ms;

  pend_version = version;
  pend_switch_ms = switch_ms;
  pend_len = len;
  memcpy(pend_seq, seq, len);
  wait_ms = now < 0 ? 0 : (int32_t)(switch_ms - (uint32_t)(now / 1000));
  if(wait_ms <= 0) {
    ctimer_stop(&switch_timer);
    apply_hopping(NULL);
  } else {
    ctimer_set(&switch_timer, (clock_time_t)(wait_ms * CLOCK_SECOND / 1000), apply_hopping, NULL);
  }
  LOG_INFO("HOPPING scheduled version=%u len=%u switch_ms=%lu wait_ms=%ld\n", version, len,
           (unsigned long)switch_ms, (long)wait_ms);
}
/*---------------------------------------------------------------------------*/
static void
build_hop_msg(void)
{
  msg_hop[0] = 'H';
  msg_hop[1] = 'C';
  msg_hop[2] = 'H';
  put_u16(msg_hop + 3, pend_version);
  put_u32(msg_hop + 5, pend_switch_ms);
  msg_hop[9] = pend_len;
  memcpy(msg_hop + 10, pend_seq, pend_len);
  msg_hop_len = MSG_HOPPING_LEN(pend_len);
}
/*---------------------------------------------------------------------------*/
static void
build_phase_msg(void)
{
  msg_phase[0] = 'H';
  msg_phase[1] = 'C';
  msg_phase[2] = 'S';
  put_u16(msg_phase + 3, phase_version);
  put_u32(msg_phase + 5, beacon_us);
  put_u32(msg_phase + 9, target_phase_us);
}
/*---------------------------------------------------------------------------*/
/* Border router: convert the local-time target to a network-time phase (needs TSCH running). */
static int
br_update_phase(void)
{
  int64_t net = halow_ctrl_net_us();
  int64_t t;
  if(!phase_version || beacon_us == 0 || net < 0) {
    return 0;
  }
  if(phase_valid) {
    /* converted once per version: re-conversions would add +-1 clock tick of jitter */
    return 1;
  }
  t = br_target_local_us + (net - local_us());
  target_phase_us = (uint32_t)(((t % beacon_us) + beacon_us) % beacon_us);
  phase_valid = 1;
  build_phase_msg();
  return 1;
}
/*---------------------------------------------------------------------------*/
static void
reannounce(void *ptr)
{
  if(hop_version != 0 && pend_len > 0) {
    build_hop_msg();
    send_msg(msg_hop, msg_hop_len);
  }
  if(br_update_phase()) {
    send_msg(msg_phase, MSG_PHASE_LEN);
  }
  ctimer_set(&reannounce_timer, REANNOUNCE, reannounce, NULL);
}
/*---------------------------------------------------------------------------*/
void
halow_ctrl_br_set_hopping(uint16_t version, const uint8_t *seq, uint8_t len, uint16_t lead_ms)
{
  int64_t now = halow_ctrl_net_us();
  uint32_t slot_ms = HALOW_CTRL_TIMESLOT_US / 1000;
  uint32_t sw;

  if(len == 0 || len > HALOW_CTRL_MAX_CHANNELS || len > sizeof(tsch_hopping_sequence)
     || !newer(version, pend_version)) {
    return;
  }
  if(pend_version != hop_version) {
    /* a switch is still pending and nodes may already have scheduled it: never cancel it, queue this one */
    queued_version = version;
    queued_lead_ms = lead_ms;
    queued_len = len;
    memcpy(queued_seq, seq, len);
    LOG_INFO("HOPPING queued version=%u behind pending version=%u\n", version, pend_version);
    return;
  }
  if(now < 0) {
    /* TSCH not running yet: nothing to synchronize with, install immediately */
    pend_version = version;
    pend_len = len;
    memcpy(pend_seq, seq, len);
    pend_switch_ms = 0;
    apply_hopping(NULL);
    return;
  }
  /* middle of a timeslot at least lead_ms ahead: every node switches between the same two slots */
  sw = (uint32_t)(now / 1000) + lead_ms;
  sw = (sw / slot_ms + 1) * slot_ms + slot_ms / 2;
  schedule_hopping(version, sw, seq, len);
  build_hop_msg();
  hop_tx_left = REPEATS;
  /* first transmission from a timer: the caller may be the IP input path, whose uip_buf is still in use */
  ctimer_set(&hop_tx_timer, 1, hop_tx, NULL);
}
/*---------------------------------------------------------------------------*/
void
halow_ctrl_br_set_phase(uint16_t version, uint32_t beacon, uint32_t target_delay_us)
{
  if(beacon == 0 || !newer(version, phase_version)) {
    return;
  }
  phase_version = version;
  beacon_us = beacon;
  phase_valid = 0;
  br_target_local_us = local_us() + target_delay_us;
  if(br_update_phase()) {
    LOG_INFO("PHASE version=%u beacon_us=%lu target_phase_us=%lu\n", phase_version,
             (unsigned long)beacon_us, (unsigned long)target_phase_us);
    phase_tx_left = REPEATS;
    ctimer_set(&phase_tx_timer, 1, phase_tx, NULL);
  }
}
/*---------------------------------------------------------------------------*/
static void
relay_hop(void *ptr)
{
  send_msg(msg_hop, msg_hop_len);
}
static void
relay_phase(void *ptr)
{
  send_msg(msg_phase, MSG_PHASE_LEN);
}
/*---------------------------------------------------------------------------*/
static void
udp_rx(struct simple_udp_connection *c, const uip_ipaddr_t *sender, uint16_t sport,
       const uip_ipaddr_t *receiver, uint16_t rport, const uint8_t *d, uint16_t len)
{
  if(is_border_router || len < MSG_HDR + 2 || d[0] != 'H' || d[1] != 'C') {
    return;
  }
  if(d[2] == 'H' && len >= MSG_HOPPING_LEN(0) && len == MSG_HOPPING_LEN(d[9])
     && d[9] > 0 && d[9] <= HALOW_CTRL_MAX_CHANNELS) {
    uint16_t v = get_u16(d + 3);
    if(!newer(v, pend_version)) {
      return;
    }
    schedule_hopping(v, get_u32(d + 5), d + 10, d[9]);
    build_hop_msg();
    ctimer_set(&hop_tx_timer, (clock_time_t)(random_rand() % RELAY_JITTER_MS) * CLOCK_SECOND / 1000,
               relay_hop, NULL);
  } else if(d[2] == 'S' && len == MSG_PHASE_LEN) {
    uint16_t v = get_u16(d + 3);
    if(!newer(v, phase_version) || get_u32(d + 5) == 0) {
      return;
    }
    phase_version = v;
    beacon_us = get_u32(d + 5);
    target_phase_us = get_u32(d + 9) % beacon_us;
    phase_valid = 1;
    build_phase_msg();
    LOG_INFO("PHASE version=%u beacon_us=%lu target_phase_us=%lu\n", phase_version,
             (unsigned long)beacon_us, (unsigned long)target_phase_us);
    ctimer_set(&phase_tx_timer, (clock_time_t)(random_rand() % RELAY_JITTER_MS) * CLOCK_SECOND / 1000,
               relay_phase, NULL);
  }
}
/*---------------------------------------------------------------------------*/
clock_time_t
halow_ctrl_sync_delay(void)
{
#if HALOW_CTRL_CONF_SYNC
  const int64_t sf = (int64_t)HALOW_CTRL_TIMESLOT_US * TSCH_SCHEDULE_DEFAULT_LENGTH;
  /* enqueue instant relative to the target cell: just after the previous shared cell started */
  const int64_t lead = sf - HALOW_CTRL_ENQUEUE_AFTER_PREV_US;
  int64_t now = halow_ctrl_net_us();
  int64_t cell;

  if(!phase_valid || now < 0) {
    return 0;
  }
  /* shared cells start at network times that are multiples of the slotframe duration */
  for(cell = ((now + lead) / sf + 1) * sf;
      cell - lead - now <= (int64_t)HALOW_CTRL_CONF_SYNC_MAX_WAIT_MS * 1000;
      cell += sf) {
    int64_t arrival = cell + HALOW_CTRL_RX_OFFSET_US;
    int64_t to_target = (((int64_t)target_phase_us - arrival % beacon_us) % beacon_us + beacon_us) % beacon_us;
    if(to_target <= HALOW_CTRL_CONF_SYNC_WINDOW_US) {
      return (clock_time_t)((cell - lead - now) * CLOCK_SECOND / 1000000);
    }
  }
#endif /* HALOW_CTRL_CONF_SYNC */
  return 0;
}
/*---------------------------------------------------------------------------*/
void
halow_ctrl_init(int is_br)
{
  is_border_router = is_br;
  uip_create_linklocal_allnodes_mcast(&all_nodes);
  simple_udp_register(&conn, HALOW_CTRL_UDP_PORT, NULL, HALOW_CTRL_UDP_PORT, udp_rx);
  if(is_br) {
    ctimer_set(&reannounce_timer, REANNOUNCE, reannounce, NULL);
  }
  LOG_INFO("INIT role=%s sync=%u window_us=%u\n", is_br ? "br" : "node", HALOW_CTRL_CONF_SYNC,
           (unsigned)HALOW_CTRL_CONF_SYNC_WINDOW_US);
}
/*---------------------------------------------------------------------------*/
#endif /* HALOW_CTRL_CONF_ENABLED */
