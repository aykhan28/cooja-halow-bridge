/*
 * cooja-halow-bridge — TSCH + RPL UDP telemetri göndericisi.
 *
 * Ağa (TSCH + RPL) katıldıktan sonra her SEND_INTERVAL'de APP_DEST_ADDR:APP_DEST_PORT'a
 * 24 baytlık zaman damgalı telemetri gönderir ve echo yanıtını RTT ile loglar.
 *
 * Yük biçimi (24 bayt, big-endian):
 *   0  magic   u32  0x484C5731 ("HLW1")
 *   4  node    u16  node_id
 *   6  len     u16  24
 *   8  seq     u32
 *   12 tx_us   u64  gönderim anı, düğüm saati (clock_time -> us)
 *   20 asn     u32  TSCH ASN (ls4b), saat kayması analizi için
 *
 * Log satırları:
 *   APP TX seq=<n> dst=<addr> t_ms=<ms> asn=<asn>
 *   APP RX echo seq=<n> from=<addr> rtt_ms=<ms>
 */
#include "contiki.h"
#include "net/routing/routing.h"
#include "net/netstack.h"
#include "net/ipv6/simple-udp.h"
#include "net/ipv6/uiplib.h"
#include "net/mac/tsch/tsch.h"
#include "sys/node-id.h"
#include "sys/log.h"

#define LOG_MODULE "APP"
#define LOG_LEVEL LOG_LEVEL_INFO

#ifndef APP_DEST_ADDR
#define APP_DEST_ADDR "fd01::1"
#endif
#ifndef APP_DEST_PORT
#define APP_DEST_PORT 9000
#endif
#define APP_LOCAL_PORT 8765
#define SEND_INTERVAL (5 * CLOCK_SECOND)
#define PAYLOAD_LEN 24
#define PAYLOAD_MAGIC 0x484C5731UL

static struct simple_udp_connection conn;
static uip_ipaddr_t dest;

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
  if(datalen < PAYLOAD_LEN || get_u32(data) != PAYLOAD_MAGIC) {
    LOG_WARN("RX unknown len=%u from=", datalen);
    LOG_WARN_6ADDR(sender_addr);
    LOG_WARN_("\n");
    return;
  }
  uint64_t tx = ((uint64_t)get_u32(data + 12) << 32) | get_u32(data + 16);
  uint32_t rtt_ms = (uint32_t)((now_us() - tx) / 1000);
  LOG_INFO("RX echo seq=%lu from=", (unsigned long)get_u32(data + 8));
  LOG_INFO_6ADDR(sender_addr);
  LOG_INFO_(" rtt_ms=%lu\n", (unsigned long)rtt_ms);
}

PROCESS_THREAD(tsch_udp_sender_process, ev, data)
{
  static struct etimer periodic;
  static uint32_t seq;
  static uint8_t buf[PAYLOAD_LEN];

  PROCESS_BEGIN();

  if(uiplib_ipaddrconv(APP_DEST_ADDR, &dest) == 0) {
    LOG_ERR("invalid APP_DEST_ADDR %s\n", APP_DEST_ADDR);
    PROCESS_EXIT();
  }
  simple_udp_register(&conn, APP_LOCAL_PORT, NULL, APP_DEST_PORT, udp_rx_callback);
  LOG_INFO("START node=%u dest=%s port=%u\n", node_id, APP_DEST_ADDR, APP_DEST_PORT);

  etimer_set(&periodic, SEND_INTERVAL);
  while(1) {
    PROCESS_WAIT_EVENT_UNTIL(etimer_expired(&periodic));
    etimer_reset(&periodic);

    if(!NETSTACK_ROUTING.node_is_reachable()) {
      LOG_INFO("WAIT not joined (tsch=%u)\n", tsch_is_associated);
      continue;
    }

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
    simple_udp_sendto(&conn, buf, PAYLOAD_LEN, &dest);
    LOG_INFO("TX seq=%lu dst=%s t_ms=%lu asn=%lu\n", (unsigned long)seq, APP_DEST_ADDR,
             (unsigned long)(t / 1000), (unsigned long)asn);
  }

  PROCESS_END();
}
