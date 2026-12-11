CONTIKI_PROJECT = tsch-udp-sender
all: $(CONTIKI_PROJECT)

# İzolasyon: yalnızca proje içindeki Contiki-NG
CONTIKI ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../../../third_party/contiki-ng)

MAKE_MAC = MAKE_MAC_TSCH
MAKE_ROUTING ?= MAKE_ROUTING_RPL_LITE

# Hedef adres/port derleme zamanında değiştirilebilir: make APP_DEST=fd01::1 APP_DPORT=9000
APP_DEST ?= fd01::1
APP_DPORT ?= 9000
CFLAGS += -DAPP_DEST_ADDR=\"$(APP_DEST)\" -DAPP_DEST_PORT=$(APP_DPORT)

include $(CONTIKI)/Makefile.include
