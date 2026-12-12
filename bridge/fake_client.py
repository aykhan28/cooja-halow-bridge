"""Sahte lockstep istemcisi (Faz 2.2a): broker'ı gerçek simülatörler olmadan uçtan uca sınamak için.

Ayrık olaylı mini simülatör: kendi olay kuyruğu, yarı açık pencere [T, until) işleme, IPv6/UDP paket üretimi.
İki davranış:
  source  her `period_us`'de (seed'li jitter ile) `peer`'e seq numaralı UDP gönderir; echo'ları kaydeder
          (Cooja tarafının TSCH göndericilerini taklit eder)
  echo    gelen her paketi `proc_us` sonra src/dst değiştirerek geri yollar (ns-3 AP echo'sunu taklit eder)

    python3 -m bridge.fake_client --name cooja --role source --prefix fd00::/64 --addr fd00::202:2:2:2 \
        --peer fd01::1 --connect tcp://127.0.0.1:5555
"""
from __future__ import annotations

import argparse
import heapq
import ipaddress
import json
import random
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from bridge.protocol import ADVANCE, BYE, Msg, ProtocolError, hello, ready
else:
    from .protocol import ADVANCE, BYE, Msg, ProtocolError, hello, ready

UDP_SPORT, UDP_DPORT = 8765, 9000


# Contiki tsch-udp-sender telemetri biçimi (big-endian, 24 bayt): magic node len seq tx_us asn
TELEMETRY = struct.Struct("!4sHHIQI")


def _csum16(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def build_udp6(src: str, dst: str, sport: int, dport: int, payload: bytes) -> bytes:
    """IPv6 + UDP, geçerli UDP checksum ile (IPv6'da zorunlu; ns-3 ChecksumEnabled=true ile doğrular)."""
    s6, d6 = ipaddress.IPv6Address(src).packed, ipaddress.IPv6Address(dst).packed
    ulen = 8 + len(payload)
    pseudo = s6 + d6 + struct.pack("!I3xB", ulen, 17)
    ck = _csum16(pseudo + struct.pack("!HHHH", sport, dport, ulen, 0) + payload) or 0xFFFF
    udp = struct.pack("!HHHH", sport, dport, ulen, ck) + payload
    hdr = struct.pack("!IHBB", 6 << 28, len(udp), 17, 64)
    return hdr + s6 + d6 + udp


def udp6_checksum_ok(data: bytes) -> bool:
    ulen = struct.unpack("!H", data[44:46])[0]
    pseudo = data[8:24] + data[24:40] + struct.pack("!I3xB", ulen, 17)
    return _csum16(pseudo + data[40:40 + ulen]) == 0


def parse_udp6(data: bytes) -> tuple[str, str, int, int, bytes]:
    src = str(ipaddress.IPv6Address(data[8:24]))
    dst = str(ipaddress.IPv6Address(data[24:40]))
    sport, dport, ulen, _ = struct.unpack("!HHHH", data[40:48])
    return src, dst, sport, dport, data[48:40 + ulen]


@dataclass
class FakeSim:
    name: str
    role: str                    # "source" | "echo"
    prefixes: list[str]
    addr: str
    peer: str = ""
    period_us: int = 5000
    start_us: int = 1000
    jitter_us: int = 0
    proc_us: int = 100
    seed: int = 1
    node: int = 2
    t_us: int = 0
    events: list = field(default_factory=list)   # heap: (t, seq, kind, data)
    log: list = field(default_factory=list)      # deterministik olay günlüğü
    _seq: int = 0
    _tx_seq: int = 0

    def __post_init__(self):
        self.rng = random.Random(self.seed)
        if self.role == "source":
            self._schedule(self.start_us + self._jitter(), "send", b"")

    def _jitter(self) -> int:
        return self.rng.randint(0, self.jitter_us) if self.jitter_us else 0

    def _schedule(self, t: int, kind: str, data: bytes) -> None:
        self._seq += 1
        heapq.heappush(self.events, (t, self._seq, kind, data))

    # ---- lockstep adımı ----
    def step(self, until_us: int, deliveries: list[dict]) -> list[tuple[int, bytes]]:
        """[t_us, until_us) penceresini işle; bu pencerede gönderilen (t_tx, paket) listesini döndür."""
        for d in deliveries:
            t_rx = int(d["t_rx_us"])
            if not (self.t_us <= t_rx < until_us):
                raise ProtocolError(f"{self.name}: teslim t_rx={t_rx} pencere [{self.t_us},{until_us}) dışında")
            self._schedule(t_rx, "rx", bytes.fromhex(d["data_hex"]))
        out: list[tuple[int, bytes]] = []
        while self.events and self.events[0][0] < until_us:
            t, _, kind, data = heapq.heappop(self.events)
            if kind == "send":
                self._tx_seq += 1
                payload = TELEMETRY.pack(b"HLW1", self.node, TELEMETRY.size, self._tx_seq, t, 0)
                out.append((t, build_udp6(self.addr, self.peer, UDP_SPORT, UDP_DPORT, payload)))
                self.log.append(("tx", t, self._tx_seq))
                self._schedule(t + self.period_us + self._jitter(), "send", b"")
            elif kind == "rx":
                src, dst, sport, dport, payload = parse_udp6(data)
                _, _, _, seq, t0, _ = TELEMETRY.unpack(payload[:TELEMETRY.size])
                if self.role == "echo":
                    self.log.append(("rx", t, seq, src))
                    self._schedule(t + self.proc_us, "echo",
                                   build_udp6(dst, src, dport, sport, payload))
                else:
                    self.log.append(("echo", t, seq, t - t0))
            elif kind == "echo":
                out.append((t, data))
                self.log.append(("echo_tx", t))
        self.t_us = until_us
        return out

    # ---- ZMQ döngüsü ----
    def run(self, connect: str, recv_timeout_ms: int = 10000) -> str:
        import zmq

        s = zmq.Context.instance().socket(zmq.DEALER)
        s.setsockopt(zmq.LINGER, 0)
        s.RCVTIMEO = recv_timeout_ms
        s.connect(connect)
        try:
            s.send(hello(self.name, self.prefixes).encode())
            while True:
                m = Msg.decode(s.recv())
                if m.type == BYE:
                    return m.body.get("reason", "")
                if m.type != ADVANCE:
                    raise ProtocolError(f"{self.name}: beklenmeyen {m.type}")
                until = int(m.body["until_us"])
                pkts = self.step(until, m.body.get("pkts", []))
                s.send(ready(self.name, until, pkts).encode())
        finally:
            s.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--name", required=True)
    ap.add_argument("--role", choices=["source", "echo"], required=True)
    ap.add_argument("--prefix", action="append", required=True)
    ap.add_argument("--addr", required=True)
    ap.add_argument("--peer", default="")
    ap.add_argument("--period-us", type=int, default=5000)
    ap.add_argument("--jitter-us", type=int, default=0)
    ap.add_argument("--proc-us", type=int, default=100)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--start-us", type=int, default=1000, help="ilk gönderim zamanı")
    ap.add_argument("--log", type=Path, help="deterministik olay günlüğü (JSONL)")
    ap.add_argument("--connect", default="tcp://127.0.0.1:5555")
    ap.add_argument("--recv-timeout-ms", type=int, default=10000)
    a = ap.parse_args(argv)
    sim = FakeSim(a.name, a.role, a.prefix, a.addr, a.peer, a.period_us, start_us=a.start_us,
                  jitter_us=a.jitter_us, proc_us=a.proc_us, seed=a.seed)
    reason = sim.run(a.connect, a.recv_timeout_ms)
    if a.log:
        a.log.write_text("".join(json.dumps(e) + "\n" for e in sim.log))
    print(json.dumps({"name": a.name, "bye": reason, "events": len(sim.log)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
