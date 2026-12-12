/*
 * cooja-halow-bridge — TSCH + RPL border router (SLIP -> tunslip6).
 * The os/services/rpl-border-router module handles the SLIP bridge, prefix request ('?P'), and
 * RPL root/TSCH coordinator startup; this file only defines the process and log message.
 */
#include "contiki.h"
#include "sys/log.h"
#define LOG_MODULE "BR"
#define LOG_LEVEL LOG_LEVEL_INFO

PROCESS(halow_br_process, "cooja-halow-bridge BR");
AUTOSTART_PROCESSES(&halow_br_process);

PROCESS_THREAD(halow_br_process, ev, data)
{
  PROCESS_BEGIN();
  LOG_INFO("START TSCH+RPL border router (waiting for prefix from tunslip6)\n");
  PROCESS_END();
}
