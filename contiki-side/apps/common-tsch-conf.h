/* cooja-halow-bridge: shared TSCH + RPL settings (BR and sender must use the same settings). */
#ifndef COMMON_TSCH_CONF_H_
#define COMMON_TSCH_CONF_H_

#define IEEE802154_CONF_PANID 0x81a5
/* Single channel for fast join in Cooja (same as tests/17-tun-rpl-br/02-...-tsch.csc) */
#define TSCH_CONF_DEFAULT_HOPPING_SEQUENCE TSCH_HOPPING_SEQUENCE_1_1
/* Optional scenario parameters written by scripts/generate_scenario.py (gitignored). The Contiki build tracks
 * header dependencies, so changing this file rebuilds every object that depends on it. */
#if defined(__has_include)
#if __has_include("scenario-conf.h")
#include "scenario-conf.h"
#endif
#endif

#ifndef TSCH_SCHEDULE_CONF_DEFAULT_LENGTH
#define TSCH_SCHEDULE_CONF_DEFAULT_LENGTH 3
#endif

/* Energest accounting for per-node energy and radio duty cycle (Phase 3A telemetry) */
#define ENERGEST_CONF_ON 1
#define TSCH_CONF_AUTOSTART 1

#define LOG_CONF_LEVEL_RPL  LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_TCPIP LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_IPV6 LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_6LOWPAN LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_MAC  LOG_LEVEL_WARN
#define LOG_CONF_LEVEL_FRAMER LOG_LEVEL_WARN
#define TSCH_LOG_CONF_PER_SLOT 0

#endif
