/*
 * cooja-halow-bridge — TSCH + RPL UDP telemetry sender.
 *
 * After joining the network (TSCH + RPL), sends APP_PAYLOAD_LEN-byte timestamped telemetry
 * to APP_DEST_ADDR:APP_DEST_PORT every APP_SEND_INTERVAL_MS and logs the echo reply with RTT.
 * Every APP_TELEMETRY_INTERVAL_MS it also logs cumulative Energest times and TSCH/RPL state.
 * Scenario values come from <run_dir>/firmware/scenario-conf.h (scripts/generate_scenario.py).
 *
 * Payload format (APP_PAYLOAD_LEN >= 24 bytes, big-endian; bytes after offset 24 are zero padding):
 *   0  magic   u32  0x484C5731 ("HLW1")
 *   4  node    u16  node_id
 *   6  len     u16  APP_PAYLOAD_LEN
 *   8  seq     u32
 *   12 tx_us   u64  transmission time, node clock (clock_time -> us)
 *   20 asn     u32  TSCH ASN (ls4b), for clock drift analysis
 *
 * Log lines:
 *   APP TX seq=<n> dst=<addr> t_ms=<ms> asn=<asn>
 *   APP RX echo seq=<n> from=<addr> rtt_ms=<ms>
 *   APP ENERGEST t_ms=<ms> cpu=<t> lpm=<t> deep_lpm=<t> tx=<t> listen=<t> total=<t> second=<ticks per s>
 *   APP TSCH t_ms=<ms> asn=<asn> assoc=<0|1> joined=<0|1> q=<packets in TSCH queues> tx_seq=<n> echo_rx=<n>
 *   APP SYNC seq=<n> hold_ms=<ms>     (Phase 3C cross_layer_sync: the packet was held to align with HaLow RAW)
 *
 * Phase 3C (HALOW_CTRL_CONF_ENABLED): ../halow-ctrl.c relays hopping-sequence updates and the HaLow phase inside
 * the cluster; with HALOW_CTRL_CONF_SYNC the periodic packet is held until just before the shared cell that
 * delivers it to the border router shortly before the end of the serving STA's RAW slot. The send period is
 * unchanged (the hold does not shift later packets) and the payload timestamp is taken when the packet is sent.
 */
#include "contiki.h"
#include <string.h>
#include "net/routing/routing.h"
#include "net/netstack.h"
#include "net/ipv6/simple-udp.h"
#include "net/ipv6/uiplib.h"
#include "net/mac/tsch/tsch.h"
#include "sys/node-id.h"
#include "sys/energest.h"
#include "sys/log.h"
#include "../halow-ctrl.h"

#define LOG_MODULE "APP"
#define LOG_LEVEL LOG_LEVEL_INFO

#ifndef APP_DEST_ADDR
#define APP_DEST_ADDR "fd01::1"
#endif
#ifndef APP_DEST_PORT
#define APP_DEST_PORT 9000
#endif
#define APP_LOCAL_PORT 8765
#ifndef APP_SEND_INTERVAL_MS
#define APP_SEND_INTERVAL_MS 5000
#endif
#ifndef APP_PAYLOAD_LEN
#define APP_PAYLOAD_LEN 24
#endif
#ifndef APP_TELEMETRY_INTERVAL_MS
#define APP_TELEMETRY_INTERVAL_MS 10000
#endif
#define SEND_INTERVAL ((clock_time_t)APP_SEND_INTERVAL_MS * CLOCK_SECOND / 1000)
#define TELEMETRY_INTERVAL ((clock_time_t)APP_TELEMETRY_INTERVAL_MS * CLOCK_SECOND / 1000)
#define PAYLOAD_LEN APP_PAYLOAD_LEN
#define PAYLOAD_HDR_LEN 24
#define PAYLOAD_MAGIC 0x484C5731UL
#if PAYLOAD_LEN < PAYLOAD_HDR_LEN
#error "APP_PAYLOAD_LEN must be at least 24 bytes"
#endif

static struct simple_udp_connection conn;
static uip_ipaddr_t dest;
static uint32_t seq, echo_rx;

PROCESS(tsch_udp_sender_process, "TSCH UDP sender");
AUTOSTART_PROCESSES(&tsch_udp_sender_process);

static void
put_u16(uint8_t *p, uint16_t v) { p[0] = v >> 8; p[1] = v; }
static void
put_u32(uint8_t *p, uint32_t v) { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
static uint32_t
get_u32(const uint8_t *p) { return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3]; }
static uint64_t
now_us(void) { return (uint64_t)clock_time() * 1000000ULL / CLOCK_SECOND; }

static void
udp_rx_callback(struct simple_udp_connection *c,
                const uip_ipaddr_t *sender_addr, uint16_t sender_port,
                const uip_ipaddr_t *receiver_addr, uint16_t receiver_port,
                const uint8_t *data, uint16_t datalen)
{
  if(datalen < PAYLOAD_HDR_LEN || get_u32(data) != PAYLOAD_MAGIC) {
    LOG_WARN("RX unknown len=%u from=", datalen);
    LOG_WARN_6ADDR(sender_addr);
    LOG_WARN_("\n");
    return;
  }
  uint64_t tx = ((uint64_t)get_u32(data + 12) << 32) | get_u32(data + 16);
  uint32_t rtt_ms = (uint32_t)((now_us() - tx) / 1000);
  echo_rx++;
  LOG_INFO("RX echo seq=%lu from=", (unsigned long)get_u32(data + 8));
  LOG_INFO_6ADDR(sender_addr);
  LOG_INFO_(" rtt_ms=%lu\n", (unsigned long)rtt_ms);
}

static void
log_telemetry(void)
{
  unsigned long t_ms = (unsigned long)(now_us() / 1000);
  energest_flush();
  LOG_INFO("ENERGEST t_ms=%lu cpu=%llu lpm=%llu deep_lpm=%llu tx=%llu listen=%llu total=%llu second=%llu\n",
           t_ms,
           (unsigned long long)energest_type_time(ENERGEST_TYPE_CPU),
           (unsigned long long)energest_type_time(ENERGEST_TYPE_LPM),
           (unsigned long long)energest_type_time(ENERGEST_TYPE_DEEP_LPM),
           (unsigned long long)energest_type_time(ENERGEST_TYPE_TRANSMIT),
           (unsigned long long)energest_type_time(ENERGEST_TYPE_LISTEN),
           (unsigned long long)ENERGEST_GET_TOTAL_TIME(),
           (unsigned long long)ENERGEST_SECOND);
  LOG_INFO("TSCH t_ms=%lu asn=%lu assoc=%u joined=%u q=%d tx_seq=%lu echo_rx=%lu\n",
           t_ms, (unsigned long)tsch_current_asn.ls4b, (unsigned)tsch_is_associated,
           (unsigned)NETSTACK_ROUTING.node_is_reachable(), tsch_queue_global_packet_count(),
           (unsigned long)seq, (unsigned long)echo_rx);
}

static void
send_packet(void)
{
  static uint8_t buf[PAYLOAD_LEN];
  uint64_t t = now_us();
  uint32_t asn = tsch_current_asn.ls4b;
  seq++;
  put_u32(buf, PAYLOAD_MAGIC);
  put_u16(buf + 4, node_id);
  put_u16(buf + 6, PAYLOAD_LEN);
  put_u32(buf + 8, seq);
  put_u32(buf + 12, (uint32_t)(t >> 32));
  put_u32(buf + 16, (uint32_t)t);
  put_u32(buf + 20, asn);
  memset(buf + PAYLOAD_HDR_LEN, 0, PAYLOAD_LEN - PAYLOAD_HDR_LEN);
  simple_udp_sendto(&conn, buf, PAYLOAD_LEN, &dest);
  LOG_INFO("TX seq=%lu dst=%s t_ms=%lu asn=%lu\n", (unsigned long)seq, APP_DEST_ADDR,
           (unsigned long)(t / 1000), (unsigned long)asn);
}

PROCESS_THREAD(tsch_udp_sender_process, ev, data)
{
  static struct etimer periodic;
  static struct etimer telemetry;
#if HALOW_CTRL_CONF_ENABLED
  static struct etimer hold;
  static clock_time_t hold_ticks;
#endif

  PROCESS_BEGIN();

  if(uiplib_ipaddrconv(APP_DEST_ADDR, &dest) == 0) {
    LOG_ERR("invalid APP_DEST_ADDR %s\n", APP_DEST_ADDR);
    PROCESS_EXIT();
  }
  simple_udp_register(&conn, APP_LOCAL_PORT, NULL, APP_DEST_PORT, udp_rx_callback);
  LOG_INFO("START node=%u dest=%s port=%u\n", node_id, APP_DEST_ADDR, APP_DEST_PORT);
#if HALOW_CTRL_CONF_ENABLED
  halow_ctrl_init(0);
#endif

  etimer_set(&periodic, SEND_INTERVAL);
  etimer_set(&telemetry, TELEMETRY_INTERVAL);
  while(1) {
    PROCESS_WAIT_EVENT_UNTIL(ev == PROCESS_EVENT_TIMER);
    if(data == &telemetry) {
      etimer_reset(&telemetry);
      log_telemetry();
      continue;
    }
#if HALOW_CTRL_CONF_ENABLED
    if(data == &hold) {
      LOG_INFO("SYNC seq=%lu hold_ms=%lu\n", (unsigned long)seq + 1,
               (unsigned long)(hold_ticks * 1000 / CLOCK_SECOND));
      send_packet();
      continue;
    }
#endif
    if(data != &periodic) {
      continue;
    }
    etimer_reset(&periodic);

    if(!NETSTACK_ROUTING.node_is_reachable()) {
      LOG_INFO("WAIT not joined (tsch=%u)\n", tsch_is_associated);
      continue;
    }

#if HALOW_CTRL_CONF_ENABLED
    hold_ticks = halow_ctrl_sync_delay();
    if(hold_ticks > 0) {
      etimer_set(&hold, hold_ticks);
      continue;
    }
#endif
    send_packet();
  }

  PROCESS_END();
}
