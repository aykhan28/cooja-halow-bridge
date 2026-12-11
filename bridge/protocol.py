"""ZeroMQ lockstep senkronizasyon mesajları (bkz. docs/architecture.md §3).

Tüm zamanlar mikrosaniye (int). Mesajlar tek çerçeveli UTF-8 JSON'dur.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

HELLO = "HELLO"      # istemci -> broker: {name}
READY = "READY"      # istemci -> broker: {name, t_us}
ADVANCE = "ADVANCE"  # broker -> istemci: {until_us}
PKT = "PKT"          # istemci -> broker -> karşı istemci: {src, dst, t_us, len, id}
BYE = "BYE"          # her iki yön

TYPES = {HELLO, READY, ADVANCE, PKT, BYE}


@dataclass
class Msg:
    type: str
    body: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> bytes:
        if self.type not in TYPES:
            raise ValueError(f"bilinmeyen mesaj tipi: {self.type}")
        return json.dumps(asdict(self), separators=(",", ":")).encode()

    @classmethod
    def decode(cls, raw: bytes) -> "Msg":
        d = json.loads(raw.decode())
        if d.get("type") not in TYPES:
            raise ValueError(f"bilinmeyen mesaj tipi: {d.get('type')}")
        return cls(d["type"], d.get("body", {}))
