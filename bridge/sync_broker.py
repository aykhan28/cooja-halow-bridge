"""ZeroMQ lockstep zaman senkronizasyon broker'ı (Faz 2 başlangıç modülü).

Kullanım:
    python3 -m bridge.sync_broker --bind tcp://127.0.0.1:5555 --window-us 1000 \
        --clients cooja ns3 --end-us 60000000

Algoritma: tüm istemciler HELLO der; broker ADVANCE{until=T+Δ} yayınlar; her
istemci READY{t_us=until} dönünce T += Δ. PKT mesajları karşı istemcilere iletilir.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):  # `python bridge/sync_broker.py` olarak çalıştırıldığında
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from bridge.protocol import ADVANCE, BYE, HELLO, PKT, READY, Msg
else:
    from .protocol import ADVANCE, BYE, HELLO, PKT, READY, Msg

log = logging.getLogger("sync_broker")


def run(bind: str, clients: list[str], window_us: int, end_us: int) -> int:
    try:
        import zmq
    except ImportError:
        log.error("pyzmq kurulu değil: python3 -m pip install pyzmq")
        return 2

    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.ROUTER)
    sock.bind(bind)
    log.info("bind=%s clients=%s window=%dus end=%dus", bind, clients, window_us, end_us)

    ident: dict[str, bytes] = {}

    def send(name: str, msg: Msg) -> None:
        sock.send_multipart([ident[name], msg.encode()])

    # 1) HELLO bekle
    while len(ident) < len(clients):
        zid, raw = sock.recv_multipart()
        m = Msg.decode(raw)
        if m.type == HELLO and m.body.get("name") in clients:
            ident[m.body["name"]] = zid
            log.info("HELLO %s", m.body["name"])

    # 2) lockstep döngüsü
    t = 0
    while t < end_us:
        until = min(t + window_us, end_us)
        for c in clients:
            send(c, Msg(ADVANCE, {"until_us": until}))
        pending = set(clients)
        while pending:
            zid, raw = sock.recv_multipart()
            m = Msg.decode(raw)
            name = m.body.get("name") or next((k for k, v in ident.items() if v == zid), "?")
            if m.type == READY:
                if m.body.get("t_us") != until:
                    log.warning("%s READY t=%s beklenen=%d", name, m.body.get("t_us"), until)
                pending.discard(name)
            elif m.type == PKT:
                # pencere sınırı kuralı: karşı taraf paketi bir sonraki pencerede işler
                for c in clients:
                    if c != name:
                        send(c, m)
            elif m.type == BYE:
                log.info("%s BYE, sonlandırılıyor", name)
                end_us = t
                pending.clear()
        t = until

    for c in clients:
        send(c, Msg(BYE))
    log.info("bitti t=%dus", t)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bind", default="tcp://127.0.0.1:5555")
    ap.add_argument("--clients", nargs="+", default=["cooja", "ns3"])
    ap.add_argument("--window-us", type=int, default=1000)
    ap.add_argument("--end-us", type=int, default=60_000_000)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    return run(a.bind, a.clients, a.window_us, a.end_us)


if __name__ == "__main__":
    sys.exit(main())
