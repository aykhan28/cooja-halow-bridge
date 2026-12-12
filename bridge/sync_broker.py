"""ZeroMQ lockstep zaman senkronizasyon broker'ı — protokol v2 (docs/lockstep_design.md).

    python3 -m bridge.sync_broker --bind tcp://127.0.0.1:5555 --clients cooja ns3 \
        --window-us 1000 --link-delay-us 1000 --end-us 60000000 \
        --trace logs/run-x/lockstep_trace.jsonl --csv logs/run-x/lockstep.csv

Algoritma (yarı açık pencereler [T, T+Δ)):
  1. Tüm istemciler HELLO{name, proto:2, prefixes} der.
  2. Broker her istemciye ADVANCE{until=T+Δ, pkts=teslimler} yollar.
  3. İstemci [T, until) olaylarını işler, bu pencerede ürettiği IPv6 paketlerini READY{t_us=until, pkts} ile döner.
  4. Her paket hedef IPv6 adresinin önekine göre (en uzun eşleşme) hedef istemciye yönlendirilir,
     t_rx = t_tx + L ile beklemeye alınır ve t_rx'i içeren pencerenin ADVANCE'ında teslim edilir.
     Δ <= L ise t_rx >= sonraki pencere başı her zaman sağlanır (nedensellik hatası 0); Δ > L'de geç kalan
     paket pencere başına çekilir ve late_us olarak sayılır.
  5. Teslim sırası deterministiktir: (t_rx_us, gönderen adı, gönderen içi sıra) — ZMQ mesaj varış sırasından bağımsız.

Yönlendirme/teslim mantığı soketsiz `LockstepCore` sınıfındadır (birim testleri); `run()` ZMQ ROUTER sarmalayıcısıdır.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):  # `python bridge/sync_broker.py` olarak çalıştırıldığında
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from bridge.protocol import (BYE, HELLO, PROTO_VERSION, READY, Msg, ProtocolError,
                                 advance, bye, ipv6_endpoints)
else:
    from .protocol import (BYE, HELLO, PROTO_VERSION, READY, Msg, ProtocolError, advance, bye,
                           ipv6_endpoints)

log = logging.getLogger("sync_broker")


@dataclass(order=True)
class _Pending:
    t_rx_us: int
    src_client: str
    src_index: int          # gönderenin READY'sindeki sıra (deterministik eşitlik bozucu)
    t_tx_us: int = field(compare=False)
    dst_client: str = field(compare=False)
    src: str = field(compare=False)
    dst: str = field(compare=False)
    data_hex: str = field(compare=False)


@dataclass
class Stats:
    windows: int = 0
    forwarded: int = 0
    delivered: int = 0
    late: int = 0
    late_us_max: int = 0
    drop_noroute: int = 0
    drop_multicast: int = 0
    drop_loop: int = 0
    drop_malformed: int = 0
    drop_end: int = 0  # simülasyon bitişinde teslim edilmemiş

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


class LockstepCore:
    """Soketsiz lockstep durum makinesi: pencere sayacı, önek yönlendirme, gecikmeli toplu teslim."""

    def __init__(self, window_us: int, link_delay_us: int, end_us: int):
        if window_us <= 0 or link_delay_us < 0 or end_us <= 0:
            raise ValueError("window_us > 0, link_delay_us >= 0, end_us > 0 olmalı")
        self.window_us = window_us
        self.link_delay_us = link_delay_us
        self.end_us = end_us
        self.t_us = 0  # mevcut pencere başı T
        self.routes: list[tuple[ipaddress.IPv6Network, str]] = []
        self.clients: list[str] = []
        self.pending: list[_Pending] = []
        self.stats = Stats()
        if window_us > link_delay_us:
            log.warning("Δ=%dus > L=%dus: paketler pencere başına çekilebilir (late_us); kesinlik için Δ <= L",
                        window_us, link_delay_us)

    # ---- kayıt ----
    def register(self, hello_body: dict[str, Any]) -> str:
        name = hello_body.get("name")
        if hello_body.get("proto") != PROTO_VERSION:
            raise ProtocolError(f"{name}: proto={hello_body.get('proto')} (beklenen {PROTO_VERSION})")
        if not name or name in self.clients:
            raise ProtocolError(f"geçersiz/tekrarlanan istemci adı: {name!r}")
        for p in hello_body.get("prefixes", []):
            net = ipaddress.IPv6Network(p, strict=False)
            # iç içe önekler serbest (en uzun önek kazanır); aynı öneki iki istemci sahiplenemez
            for other, owner in self.routes:
                if net == other:
                    raise ProtocolError(f"{name} öneki {net} zaten {owner} istemcisine ait")
            self.routes.append((net, name))
        self.routes.sort(key=lambda r: r[0].prefixlen, reverse=True)  # en uzun önek önce
        self.clients.append(name)
        return name

    def route(self, dst: ipaddress.IPv6Address) -> str | None:
        for net, owner in self.routes:
            if dst in net:
                return owner
        return None

    # ---- pencere ----
    @property
    def until_us(self) -> int:
        return min(self.t_us + self.window_us, self.end_us)

    @property
    def finished(self) -> bool:
        return self.t_us >= self.end_us

    def deliveries_for_window(self) -> dict[str, list[dict[str, Any]]]:
        """Mevcut pencere [T, until) için her istemcinin teslim listesi; teslim edilenler kuyruktan çıkar."""
        T, until = self.t_us, self.until_us
        out: dict[str, list[dict[str, Any]]] = {c: [] for c in self.clients}
        keep: list[_Pending] = []
        for p in sorted(self.pending):
            if p.t_rx_us >= until:
                keep.append(p)
                continue
            t_rx = p.t_rx_us
            if t_rx < T:  # yalnızca Δ > L'de olabilir
                self.stats.late += 1
                self.stats.late_us_max = max(self.stats.late_us_max, T - t_rx)
                t_rx = T
            out[p.dst_client].append({"t_tx_us": p.t_tx_us, "t_rx_us": t_rx, "src_client": p.src_client,
                                      "src": p.src, "dst": p.dst, "data_hex": p.data_hex})
            self.stats.delivered += 1
        self.pending = keep
        return out

    def on_ready(self, name: str, body: dict[str, Any]) -> None:
        """Bir istemcinin READY'sini doğrula ve paketlerini yönlendirme kuyruğuna al."""
        if body.get("t_us") != self.until_us:
            raise ProtocolError(f"{name} READY t_us={body.get('t_us')} beklenen {self.until_us}")
        for idx, pk in enumerate(body.get("pkts", [])):
            t_tx = int(pk["t_tx_us"])
            if not (self.t_us <= t_tx < self.until_us):
                raise ProtocolError(f"{name} paket t_tx={t_tx} pencere [{self.t_us},{self.until_us}) dışında")
            try:
                data = bytes.fromhex(pk["data_hex"])
                src, dst = ipv6_endpoints(data)
            except (ValueError, ProtocolError) as e:
                self.stats.drop_malformed += 1
                log.warning("%s bozuk paket düşürüldü: %s", name, e)
                continue
            if dst.is_multicast:
                self.stats.drop_multicast += 1  # ND/MLD bağlantı-yerel; köprü L3 yönlendirir
                continue
            owner = self.route(dst)
            if owner is None:
                self.stats.drop_noroute += 1
                continue
            if owner == name:
                self.stats.drop_loop += 1
                continue
            self.pending.append(_Pending(t_tx + self.link_delay_us, name, idx, t_tx, owner,
                                         str(src), str(dst), pk["data_hex"]))
            self.stats.forwarded += 1

    def advance_window(self) -> None:
        self.t_us = self.until_us
        self.stats.windows += 1
        if self.finished:
            self.stats.drop_end += len(self.pending)


class _Writers:
    """Deterministik iz (JSONL, duvar saati yok) ve pencere başı CSV (duvar saati dahil)."""

    def __init__(self, trace: Path | None, csv: Path | None):
        self.trace = trace.open("w") if trace else None
        self.csv = csv.open("w") if csv else None
        if self.csv:
            self.csv.write("t_us,until_us,wall_ns," + "n_deliver_total\n")

    def window(self, core: LockstepCore, deliveries: dict[str, list[dict[str, Any]]]):
        n = sum(len(v) for v in deliveries.values())
        if self.csv:
            self.csv.write(f"{core.t_us},{core.until_us},{time.monotonic_ns()},{n}\n")
        if self.trace and n:
            for dst_client in sorted(deliveries):
                for d in deliveries[dst_client]:
                    self.trace.write(json.dumps({"to": dst_client, **d}, sort_keys=True) + "\n")

    def close(self):
        for f in (self.trace, self.csv):
            if f:
                f.close()


def run(bind: str, clients: Iterable[str], window_us: int, link_delay_us: int, end_us: int,
        trace: Path | None = None, csv: Path | None = None, recv_timeout_ms: int = 30000,
        hello_timeout_ms: int | None = None) -> dict[str, Any]:
    """ZMQ ROUTER döngüsü. Dönüş: {"ok": bool, "reason": str, "stats": {...}, "t_us": int}."""
    import zmq

    expected = list(clients)
    core = LockstepCore(window_us, link_delay_us, end_us)
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.ROUTER)
    sock.setsockopt(zmq.LINGER, 1000)
    sock.RCVTIMEO = hello_timeout_ms or recv_timeout_ms  # istemci başlangıcı (Cooja derleme) uzun sürebilir
    sock.bind(bind)
    ident: dict[str, bytes] = {}
    out = _Writers(trace, csv)
    log.info("bind=%s clients=%s Δ=%dus L=%dus end=%dus", bind, expected, window_us, link_delay_us, end_us)

    def send(name: str, msg: Msg) -> None:
        sock.send_multipart([ident[name], msg.encode()])

    def recv() -> tuple[bytes, Msg]:
        zid, raw = sock.recv_multipart()
        return zid, Msg.decode(raw)

    reason, ok = "end", True
    try:
        while len(ident) < len(expected):
            zid, m = recv()
            if m.type != HELLO or m.body.get("name") not in expected:
                raise ProtocolError(f"HELLO bekleniyordu: {m}")
            ident[core.register(m.body)] = zid
            log.info("HELLO %s prefixes=%s", m.body["name"], m.body.get("prefixes"))
        names_by_zid = {v: k for k, v in ident.items()}
        sock.RCVTIMEO = recv_timeout_ms

        while not core.finished:
            deliveries = core.deliveries_for_window()
            out.window(core, deliveries)
            for c in core.clients:
                send(c, advance(core.until_us, deliveries[c]))
            waiting = set(core.clients)
            ready_bodies: dict[str, dict[str, Any]] = {}
            while waiting:
                zid, m = recv()
                name = names_by_zid.get(zid, "?")
                if m.type == BYE:
                    raise _ClientBye(name, m.body.get("reason", ""))
                if m.type != READY or name not in waiting:
                    raise ProtocolError(f"{name}: READY bekleniyordu, gelen {m.type}")
                ready_bodies[name] = m.body
                waiting.discard(name)
            for c in sorted(ready_bodies):  # varış sırasından bağımsız işleme
                core.on_ready(c, ready_bodies[c])
            core.advance_window()
    except _ClientBye as e:
        ok, reason = True, f"client_bye:{e.name}:{e.reason}"
    except ProtocolError as e:
        ok, reason = False, f"protocol_error: {e}"
        log.error(reason)
    except zmq.Again:
        ok, reason = False, "timeout"
        log.error("istemci yanıt vermedi (%d ms)", recv_timeout_ms)
    finally:
        for c in ident:
            try:
                send(c, bye(reason))
            except Exception:  # noqa: BLE001 — kapanışta en iyi çaba
                pass
        out.close()
        sock.close()
    result = {"ok": ok, "reason": reason, "t_us": core.t_us, "stats": core.stats.as_dict()}
    log.info("bitti %s", result)
    return result


class _ClientBye(Exception):
    def __init__(self, name: str, reason: str):
        super().__init__(f"{name}: {reason}")
        self.name, self.reason = name, reason


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bind", default="tcp://127.0.0.1:5555")
    ap.add_argument("--clients", nargs="+", default=["cooja", "ns3"])
    ap.add_argument("--window-us", type=int, default=1000, help="pencere Δ (us)")
    ap.add_argument("--link-delay-us", type=int, default=1000, help="bağlantı gecikmesi L (us), Δ <= L önerilir")
    ap.add_argument("--end-us", type=int, default=60_000_000)
    ap.add_argument("--trace", type=Path, help="deterministik teslim izi (JSONL)")
    ap.add_argument("--csv", type=Path, help="pencere başı CSV (duvar saati dahil)")
    ap.add_argument("--recv-timeout-ms", type=int, default=30000)
    ap.add_argument("--hello-timeout-ms", type=int, help="HELLO bekleme zaman aşımı (varsayılan: recv)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    r = run(a.bind, a.clients, a.window_us, a.link_delay_us, a.end_us, a.trace, a.csv, a.recv_timeout_ms,
            a.hello_timeout_ms)
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
