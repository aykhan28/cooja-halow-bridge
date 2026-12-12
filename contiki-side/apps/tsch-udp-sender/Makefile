CONTIKI_PROJECT = tsch-udp-sender
all: $(CONTIKI_PROJECT)

# Isolation: project-local Contiki-NG only
CONTIKI ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../../../third_party/contiki-ng)

MAKE_MAC = MAKE_MAC_TSCH
MAKE_ROUTING ?= MAKE_ROUTING_RPL_LITE
# Phase 3C: shared closed-loop control module (../halow-ctrl.c; empty unless HALOW_CTRL_CONF_ENABLED)
MODULES_REL += ..

# Destination address/port can be overridden at build time: make APP_DEST=fd01::1 APP_DPORT=9000
APP_DEST ?= fd01::1
APP_DPORT ?= 9000
CFLAGS += -DAPP_DEST_ADDR=\"$(APP_DEST)\" -DAPP_DEST_PORT=$(APP_DPORT)

include $(CONTIKI)/Makefile.include
