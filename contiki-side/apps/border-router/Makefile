CONTIKI_PROJECT = border-router
all: $(CONTIKI_PROJECT)

CONTIKI ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../../../third_party/contiki-ng)

MAKE_MAC = MAKE_MAC_TSCH
MAKE_ROUTING ?= MAKE_ROUTING_RPL_LITE
MODULES += $(CONTIKI_NG_SERVICES_DIR)/rpl-border-router

include $(CONTIKI)/Makefile.include
