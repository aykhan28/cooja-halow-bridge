/*
 * cooja-halow-bridge — TSCH + RPL border router (SLIP -> tunslip6).
 * The os/services/rpl-border-router module handles the SLIP bridge, prefix request ('?P'), and
 * RPL root/TSCH coordinator startup; this file defines the process and log message.
 *
 * Phase 3C (HALOW_CTRL_CONF_ENABLED): bridge control frames on the same SLIP line. Frames that start with
 * "#HB" are never IPv6 (whose first byte is 0x6X); they reach tcpip_input() like any other SLIP frame and are
 * consumed by an IP input processor before the IPv6 stack sees them.
 *
 *   host -> BR   "#HBH" version u16, lead_ms u16, len u8, channels[len]    new TSCH hopping sequence
 *   host -> BR   "#HBS" version u16, beacon_us u32, target_delay_us u32     HaLow phase (delay from reception)
 *   BR -> host   "#HB?"                                                     request the current state
 *   BR -> host   "#HBJ" {"kind":"...","data":{...}}                         telemetry, forwarded as CTRL
 *
 * Telemetry kinds: tsch_hopping (sequence in use, sent when TSCH starts and after every switch) and br_status
 * (every APP_TELEMETRY_INTERVAL_MS: TSCH network time, ASN, queued packets, source routes, sequence version).
 * Both carry net_us, the TSCH network time at emission, which the bridge pairs with the virtual time of the
 * frame to place TSCH slot boundaries.
 */
#include "contiki.h"
#include "sys/log.h"
#include "../halow-ctrl.h"
#define LOG_MODULE "BR"
#define LOG_LEVEL LOG_LEVEL_INFO

#if HALOW_CTRL_CONF_ENABLED
#include <stdio.h>
#include <string.h>
#include "dev/slip.h"
#include "net/ipv6/uip.h"
#include "net/ipv6/uip-sr.h"
#include "net/mac/tsch/tsch.h"
#include "net/netstack.h"
#include "sys/node-id.h"

#ifndef APP_TELEMETRY_INTERVAL_MS
#define APP_TELEMETRY_INTERVAL_MS 10000
#endif
#define JSON_MAX 300

/*---------------------------------------------------------------------------*/
static void
emit(const char *kind, const char *data)
{
  static char buf[JSON_MAX + 4];
  int n = snprintf(buf, sizeof(buf), "#HBJ{\"kind\":\"%s\",\"data\":%s}", kind, data);
  if(n > 0 && n < (int)sizeof(buf)) {
    slip_write(buf, n);
  }
}
/*---------------------------------------------------------------------------*/
static int
common_fields(char *p, int size)
{
  return snprintf(p, size, "\"br\":%u,\"net_us\":%lld,\"asn\":%lu", node_id,
                  (long long)halow_ctrl_net_us(), (unsigned long)tsch_current_asn.ls4b);
}
/*---------------------------------------------------------------------------*/
static void
report_hopping(uint16_t version)
{
  char d[JSON_MAX - 48];
  int n = 0, i;
  d[n++] = '{';
  n += common_fields(d + n, sizeof(d) - n);
  n += snprintf(d + n, sizeof(d) - n, ",\"version\":%u,\"sequence\":[", version);
  for(i = 0; i < tsch_hopping_sequence_length.val && n < (int)sizeof(d) - 8; i++) {
    n += snprintf(d + n, sizeof(d) - n, i ? ",%u" : "%u", tsch_hopping_sequence[i]);
  }
  snprintf(d + n, sizeof(d) - n, "]}");
  emit("tsch_hopping", d);
}
/*---------------------------------------------------------------------------*/
static void
report_status(void)
{
  char d[JSON_MAX - 48];
  int n = 0;
  d[n++] = '{';
  n += common_fields(d + n, sizeof(d) - n);
  snprintf(d + n, sizeof(d) - n, ",\"queue\":%d,\"routes\":%d,\"hop_len\":%u,\"hop_version\":%u}",
           tsch_queue_global_packet_count(), uip_sr_num_nodes(), (unsigned)tsch_hopping_sequence_length.val,
           halow_ctrl_hopping_version());
  emit("br_status", d);
}
/*---------------------------------------------------------------------------*/
static enum netstack_ip_action
ctrl_input(void)
{
  const uint8_t *b = uip_buf;
  if(uip_len < 4 || b[0] != '#' || b[1] != 'H' || b[2] != 'B') {
    return NETSTACK_IP_PROCESS;
  }
  if(b[3] == 'H' && uip_len >= 9 && uip_len == 9 + b[8]) {
    uint16_t version = ((uint16_t)b[4] << 8) | b[5];
    uint16_t lead_ms = ((uint16_t)b[6] << 8) | b[7];
    LOG_INFO("CTRL hopping version=%u len=%u lead_ms=%u\n", version, b[8], lead_ms);
    halow_ctrl_br_set_hopping(version, b + 9, b[8], lead_ms);
  } else if(b[3] == 'S' && uip_len == 14) {
    uint16_t version = ((uint16_t)b[4] << 8) | b[5];
    uint32_t beacon = ((uint32_t)b[6] << 24) | ((uint32_t)b[7] << 16) | ((uint32_t)b[8] << 8) | b[9];
    uint32_t delay = ((uint32_t)b[10] << 24) | ((uint32_t)b[11] << 16) | ((uint32_t)b[12] << 8) | b[13];
    halow_ctrl_br_set_phase(version, beacon, delay);
  } else {
    LOG_WARN("CTRL unknown frame type=0x%02x len=%u\n", b[3], uip_len);
  }
  return NETSTACK_IP_DROP;
}

static struct netstack_ip_packet_processor ctrl_processor = {
  .process_input = ctrl_input,
  .process_output = NULL,
};
#endif /* HALOW_CTRL_CONF_ENABLED */

PROCESS(halow_br_process, "cooja-halow-bridge BR");
AUTOSTART_PROCESSES(&halow_br_process);

PROCESS_THREAD(halow_br_process, ev, data)
{
#if HALOW_CTRL_CONF_ENABLED
  static struct etimer et;
#endif
  PROCESS_BEGIN();
  LOG_INFO("START TSCH+RPL border router (waiting for prefix from tunslip6)\n");
#if HALOW_CTRL_CONF_ENABLED
  netstack_ip_packet_processor_add(&ctrl_processor);
  halow_ctrl_on_hopping_applied = report_hopping;
  halow_ctrl_init(1);
  /* the TSCH coordinator starts once the prefix has been set; then publish the time base and ask for state */
  etimer_set(&et, CLOCK_SECOND / 10);
  while(halow_ctrl_net_us() < 0) {
    PROCESS_WAIT_EVENT_UNTIL(ev == PROCESS_EVENT_TIMER && etimer_expired(&et));
    etimer_reset(&et);
  }
  report_hopping(halow_ctrl_hopping_version());
  slip_write("#HB?", 4);
  etimer_set(&et, (clock_time_t)APP_TELEMETRY_INTERVAL_MS * CLOCK_SECOND / 1000);
  while(1) {
    PROCESS_WAIT_EVENT_UNTIL(ev == PROCESS_EVENT_TIMER && etimer_expired(&et));
    etimer_reset(&et);
    report_status();
  }
#endif
  PROCESS_END();
}
