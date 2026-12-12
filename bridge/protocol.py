"""ZeroMQ lockstep protocol v2 (see docs/lockstep_design.md §3-§4).

All timestamps are in microseconds (int). Messages are single-frame UTF-8 JSON; packet bytes are hex-encoded.

    HELLO   client -> broker   {name, proto:2, prefixes:["fd00::/64", ...]}
    ADVANCE broker -> client   {until_us, pkts:[Delivery...]}   window [T, until) ; pkts: deliveries for this client
    READY   client -> broker   {name, t_us, pkts:[{t_tx_us, data_hex}, ...]}   t_us == until_us required
    BYE     bidirectional      {reason}

Delivery = {t_tx_us, t_rx_us, src_client, src, dst, data_hex}; the client schedules the packet at t_rx_us
(the broker guarantees t_rx_us >= window start).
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
    """Lockstep contract violation (wrong version, wrong t_us, malformed packet...)."""


@dataclass
class Msg:
    type: str
    body: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> bytes:
        if self.type not in TYPES:
            raise ValueError(f"unknown message type: {self.type}")
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True).encode()

    @classmethod
    def decode(cls, raw: bytes) -> "Msg":
        try:
            d = json.loads(raw.decode())
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ProtocolError(f"failed to decode JSON: {e}") from e
        if not isinstance(d, dict) or d.get("type") not in TYPES:
            raise ProtocolError(f"unknown message type: {d.get('type') if isinstance(d, dict) else d!r}")
        return cls(d["type"], d.get("body") or {})


def ipv6_endpoints(data: bytes) -> tuple[ipaddress.IPv6Address, ipaddress.IPv6Address]:
    """Return (src, dst) from IPv6 header. Raises ProtocolError if version != 6 or shorter than 40 bytes."""
    if len(data) < 40 or data[0] >> 4 != 6:
        raise ProtocolError(f"not an IPv6 packet (len={len(data)}, first byte={data[:1].hex()})")
    return ipaddress.IPv6Address(data[8:24]), ipaddress.IPv6Address(data[24:40])


# ---- message builders (for client implementations and tests) ----
def hello(name: str, prefixes: list[str]) -> Msg:
    return Msg(HELLO, {"name": name, "proto": PROTO_VERSION, "prefixes": list(prefixes)})


def ready(name: str, t_us: int, pkts: list[tuple[int, bytes]] = ()) -> Msg:
    return Msg(READY, {"name": name, "t_us": int(t_us),
                       "pkts": [{"t_tx_us": int(t), "data_hex": d.hex()} for t, d in pkts]})


def advance(until_us: int, deliveries: list[dict[str, Any]]) -> Msg:
    return Msg(ADVANCE, {"until_us": int(until_us), "pkts": list(deliveries)})


def bye(reason: str) -> Msg:
    return Msg(BYE, {"reason": reason})
