"""ZeroMQ lockstep protocol v2 (see docs/lockstep_design.md §3-§4).

All timestamps are in microseconds (int). Messages are single-frame UTF-8 JSON; packet bytes are hex-encoded.

    HELLO   client -> broker   {name, proto:2, prefixes:["fd00::/64", ...], caps?:["ctrl"]}
    ADVANCE broker -> client   {until_us, pkts:[Delivery...], ctrl?:[CtrlRecord...]}   window [T, until)
    CTRL    client -> broker   {name, t_us, dst, kind, data}   zero or more per window, sent before READY
    READY   client -> broker   {name, t_us, pkts:[{t_tx_us, data_hex}, ...]}   t_us == until_us required
    BYE     bidirectional      {reason}

Delivery = {t_tx_us, t_rx_us, src_client, src, dst, data_hex}; the client schedules the packet at t_rx_us
(the broker guarantees t_rx_us >= window start).

Cross-layer control channel (Phase 3B, docs/cross_layer.md):
  * A CTRL message carries one control record produced in the sender's current window [T, until):
    T <= t_us < until. `dst` is a client name, "*" (every other ctrl-capable client) or "broker" (consumed by
    the broker itself, e.g. HaLow TX telemetry for the coexistence model). `kind` is a short identifier
    (e.g. "halow_tx", "beacon_phase", "traffic_period", "channel_blacklist"); `data` is a JSON object whose
    leaves are integers, strings, booleans or null — never floats, because the C++ and Java clients parse
    integers only.
  * Records are routed at the window boundary in a deterministic order (t_us, sender name, per-sender index)
    and delivered in the NEXT ADVANCE, in its `ctrl` list, as CtrlRecord = {t_us, src_client, dst, kind, data}.
  * Only clients that announced caps:["ctrl"] in HELLO ever receive a `ctrl` key; legacy clients see
    byte-identical ADVANCE messages, so the published Phase 2 determinism digests are unchanged.
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

PROTO_VERSION = 2

HELLO = "HELLO"
READY = "READY"
ADVANCE = "ADVANCE"
BYE = "BYE"
CTRL = "CTRL"

TYPES = {HELLO, READY, ADVANCE, BYE, CTRL}

CAP_CTRL = "ctrl"          # HELLO capability: the client accepts ADVANCE.ctrl records
CTRL_BROKER = "broker"     # CTRL destination consumed by the broker itself
CTRL_BROADCAST = "*"       # CTRL destination: every other ctrl-capable client
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CTRL_MAX_DEPTH = 4
CTRL_MAX_ITEMS = 4096      # list/object entries per CTRL record (all levels)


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


def validate_ctrl_data(data: Any) -> None:
    """Raise ProtocolError unless `data` is a JSON object of integers/strings/booleans/null (nested <= 4 levels)."""
    if not isinstance(data, dict):
        raise ProtocolError(f"CTRL data must be an object, got {type(data).__name__}")
    budget = [CTRL_MAX_ITEMS]

    def walk(v: Any, depth: int) -> None:
        if depth > CTRL_MAX_DEPTH:
            raise ProtocolError("CTRL data nested too deeply")
        if isinstance(v, float):
            raise ProtocolError("CTRL data must not contain floats (integer-only clients)")
        if isinstance(v, (dict, list)):
            budget[0] -= len(v)
            if budget[0] < 0:
                raise ProtocolError(f"CTRL data has more than {CTRL_MAX_ITEMS} entries")
            for k, x in (v.items() if isinstance(v, dict) else enumerate(v)):
                if isinstance(v, dict) and not isinstance(k, str):
                    raise ProtocolError("CTRL object keys must be strings")
                walk(x, depth + 1)
        elif v is not None and not isinstance(v, (int, str)):  # bool is an int
            raise ProtocolError(f"CTRL data value of unsupported type {type(v).__name__}")

    walk(data, 1)


def validate_ctrl_kind(kind: Any) -> str:
    if not isinstance(kind, str) or not _KIND_RE.match(kind):
        raise ProtocolError(f"CTRL kind must match {_KIND_RE.pattern}, got {kind!r}")
    return kind


# ---- message builders (for client implementations and tests) ----
def hello(name: str, prefixes: list[str], caps: list[str] = ()) -> Msg:
    body = {"name": name, "proto": PROTO_VERSION, "prefixes": list(prefixes)}
    if caps:
        body["caps"] = list(caps)
    return Msg(HELLO, body)


def ctrl(name: str, t_us: int, dst: str, kind: str, data: dict[str, Any] | None = None) -> Msg:
    data = dict(data or {})
    validate_ctrl_kind(kind)
    validate_ctrl_data(data)
    return Msg(CTRL, {"name": name, "t_us": int(t_us), "dst": dst, "kind": kind, "data": data})


def ready(name: str, t_us: int, pkts: list[tuple[int, bytes]] = ()) -> Msg:
    return Msg(READY, {"name": name, "t_us": int(t_us),
                       "pkts": [{"t_tx_us": int(t), "data_hex": d.hex()} for t, d in pkts]})


def advance(until_us: int, deliveries: list[dict[str, Any]], ctrl_records: list[dict[str, Any]] = ()) -> Msg:
    body: dict[str, Any] = {"until_us": int(until_us), "pkts": list(deliveries)}
    if ctrl_records:  # omitted when empty: legacy clients keep receiving byte-identical ADVANCE messages
        body["ctrl"] = list(ctrl_records)
    return Msg(ADVANCE, body)


def bye(reason: str) -> Msg:
    return Msg(BYE, {"reason": reason})
