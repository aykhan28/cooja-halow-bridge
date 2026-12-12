"""ZeroMQ lockstep protokolü v2 (bkz. docs/lockstep_design.md §3-§4).

Tüm zamanlar mikrosaniye (int). Mesajlar tek çerçeveli UTF-8 JSON; paket baytları hex.

    HELLO   istemci -> broker  {name, proto:2, prefixes:["fd00::/64", ...]}
    ADVANCE broker -> istemci  {until_us, pkts:[Delivery...]}   pencere [T, until) ; pkts: bu istemciye teslimler
    READY   istemci -> broker  {name, t_us, pkts:[{t_tx_us, data_hex}, ...]}   t_us == until_us olmalı
    BYE     iki yön            {reason}

Delivery = {t_tx_us, t_rx_us, src_client, src, dst, data_hex}; istemci paketi t_rx_us anına planlar
(broker t_rx_us >= pencere başı olduğunu garanti eder).
"""
from __future__ import annotations

import ipaddress
import json
from dataclasses import asdict, dataclass, field
from typing import Any

PROTO_VERSION = 2

HELLO = "HELLO"
READY = "READY"
ADVANCE = "ADVANCE"
BYE = "BYE"

TYPES = {HELLO, READY, ADVANCE, BYE}


class ProtocolError(Exception):
    """Lockstep sözleşmesi ihlali (yanlış sürüm, yanlış t_us, bozuk paket...)."""


@dataclass
class Msg:
    type: str
    body: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> bytes:
        if self.type not in TYPES:
            raise ValueError(f"bilinmeyen mesaj tipi: {self.type}")
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True).encode()

    @classmethod
    def decode(cls, raw: bytes) -> "Msg":
        try:
            d = json.loads(raw.decode())
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ProtocolError(f"JSON çözülemedi: {e}") from e
        if not isinstance(d, dict) or d.get("type") not in TYPES:
            raise ProtocolError(f"bilinmeyen mesaj tipi: {d.get('type') if isinstance(d, dict) else d!r}")
        return cls(d["type"], d.get("body") or {})


def ipv6_endpoints(data: bytes) -> tuple[ipaddress.IPv6Address, ipaddress.IPv6Address]:
    """IPv6 başlığından (src, dst). Sürüm 6 değilse veya 40 bayttan kısaysa ProtocolError."""
    if len(data) < 40 or data[0] >> 4 != 6:
        raise ProtocolError(f"IPv6 paketi değil (len={len(data)}, ilk bayt={data[:1].hex()})")
    return ipaddress.IPv6Address(data[8:24]), ipaddress.IPv6Address(data[24:40])


# ---- mesaj kurucular (istemci uygulamaları ve testler için) ----
def hello(name: str, prefixes: list[str]) -> Msg:
    return Msg(HELLO, {"name": name, "proto": PROTO_VERSION, "prefixes": list(prefixes)})


def ready(name: str, t_us: int, pkts: list[tuple[int, bytes]] = ()) -> Msg:
    return Msg(READY, {"name": name, "t_us": int(t_us),
                       "pkts": [{"t_tx_us": int(t), "data_hex": d.hex()} for t, d in pkts]})


def advance(until_us: int, deliveries: list[dict[str, Any]]) -> Msg:
    return Msg(ADVANCE, {"until_us": int(until_us), "pkts": list(deliveries)})


def bye(reason: str) -> Msg:
    return Msg(BYE, {"reason": reason})
