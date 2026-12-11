/* cooja-halow-bridge: TSCH + RPL ortak ayarları (BR ve sender aynı ayarları kullanmalı). */
#ifndef COMMON_TSCH_CONF_H_
#define COMMON_TSCH_CONF_H_

#define IEEE802154_CONF_PANID 0x81a5
/* Cooja'da hızlı katılım için tek kanal (tests/17-tun-rpl-br/02-...-tsch.csc ile aynı) */
#define TSCH_CONF_DEFAULT_HOPPING_SEQUENCE TSCH_HOPPING_SEQUENCE_1_1
#define TSCH_SCHEDULE_CONF_DEFAULT_LENGTH 3
#define TSCH_CONF_AUTOSTART 1

#define LOG_CONF_LEVEL_RPL  LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_TCPIP LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_IPV6 LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_6LOWPAN LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_MAC  LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_FRAMER LOG_LEVEL_WARN
#define TSCH_LOG_CONF_PER_SLOT 0

#endif
