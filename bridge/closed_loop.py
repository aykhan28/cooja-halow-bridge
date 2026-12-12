"""HaLow beacon / RAW phase alignment for the TSCH side (Phase 3C, docs/cross_layer.md §5).

The ns-3 client reports the HaLow cell layout (`halow_config`: beacon interval, number of STAs, RAW groups, RAW slot
duration) and the AP's beacon transmissions (`beacon_phase`: TBTT and beacon airtime). From them the broker computes,
for every border router, where the RAW slot of the 802.11ah STA that serves it lies inside the beacon interval, and
sends a `raw_phase` CTRL record to the TSCH client. Each target is [br, target_offset_us, slot_start_us, slot_us]
relative to the TBTT; target_offset_us = end of the slot minus guard_us. Contiki times the uplink of its senders so
that a packet reaches the bridge inside the window (cross_layer.sync_window_us) that ends at the target:

  * the STA transmits it inside its own slot (no wait for its next RAW slot), and
  * the AP's reply, which ns-3 buffers for the dozing STA until the STA's next RAW slot, waits as little as
    possible (the later in the slot the uplink arrives, the shorter that wait).

RAW layout (same rules as ns3-side/scratch/halow_lockstep_bridge.cc and the 802.11ah STA MAC): AIDs 1..N are split
into `raw_groups` contiguous groups (the first N mod G groups get one extra STA), group g has min(size, 63) slots of
`raw_slot_us`, groups follow each other after the beacon, and STA `aid` of group g uses slot `aid mod slots_g`.

Determinism: the aligner is a pure function of the CTRL records routed at window boundaries; a new `raw_phase`
record is produced only when its content changes and is delivered in the next ADVANCE, like every CTRL record.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class PhaseConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PhaseConfig:
    targets: tuple[tuple[int, int], ...] = ((1, 1),)  # (border router mote id, serving STA AID)
    client: str = "cooja"                            # TSCH client that receives raw_phase records
    guard_us: int = 4000                             # target arrival this long before the end of the RAW slot
    beacon_airtime_us: int = 1500                    # used until ns-3 reports the measured airtime

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "PhaseConfig":
        d = dict(d or {})
        unknown = sorted(set(d) - {"targets", "client", "guard_us", "beacon_airtime_us"})
        if unknown:
            raise PhaseConfigError(f"unknown phase alignment keys: {unknown}")
        if "targets" in d:
            d["targets"] = tuple((int(a), int(b)) for a, b in d["targets"])
        cfg = cls(**d)
        if not cfg.targets or any(br < 1 or not 1 <= aid <= 2007 for br, aid in cfg.targets):
            raise PhaseConfigError("phase alignment targets must be [[br_mote_id >= 1, sta_aid >= 1], ...]")
        for k in ("guard_us", "beacon_airtime_us"):
            if not isinstance(getattr(cfg, k), int) or getattr(cfg, k) < 0:
                raise PhaseConfigError(f"phase alignment {k} must be an integer >= 0")
        return cfg


def raw_slot_offset(aid: int, num_stas: int, raw_groups: int, raw_slot_us: int) -> tuple[int, int] | None:
    """(slot start after the end of the beacon, slot duration) of STA `aid`, or None if it is in no RAW group."""
    start, rest = 1, 0
    for g in range(raw_groups):
        size = num_stas // raw_groups + (1 if g < num_stas % raw_groups else 0)
        slots = min(size, 63)
        if start <= aid <= start + size - 1:
            return rest + raw_slot_us * (aid % slots), raw_slot_us
        rest += raw_slot_us * slots
        start += size
    return None


@dataclass
class PhaseAligner:
    cfg: PhaseConfig
    beacon_us: int | None = None
    tbtt_us: int | None = None
    airtime_us: int | None = None
    layout: dict[str, int] = field(default_factory=dict)
    _last: dict[str, Any] | None = None
    _version: int = 0
    _consumed: int = 0
    _emitted: list[dict[str, Any]] = field(default_factory=list)

    def on_ctrl(self, record: dict[str, Any]) -> bool:
        kind, data = record.get("kind"), record.get("data") or {}
        if kind == "halow_config":
            self.beacon_us = int(data["beacon_us"])
            self.layout = {k: int(data[k]) for k in ("num_stas", "raw_groups", "raw_slot_us")}
        elif kind == "beacon_phase":
            self.tbtt_us = int(data["tbtt_us"])
            if data.get("airtime_us") is not None:
                self.airtime_us = int(data["airtime_us"])
        else:
            return False
        self._consumed += 1
        return True

    def phase(self) -> dict[str, Any] | None:
        """Current raw_phase data, or None while the layout or the beacon phase is unknown."""
        if self.beacon_us is None or self.tbtt_us is None or not self.layout:
            return None
        air = self.cfg.beacon_airtime_us if self.airtime_us is None else self.airtime_us
        targets = []
        for br, aid in self.cfg.targets:
            slot = raw_slot_offset(aid, self.layout["num_stas"], self.layout["raw_groups"], self.layout["raw_slot_us"])
            if slot is None:
                continue
            start, dur = slot
            lead = self.cfg.guard_us if dur > self.cfg.guard_us else dur // 2
            targets.append([br, (air + start + dur - lead) % self.beacon_us, air + start, dur])
        return {"beacon_us": self.beacon_us, "tbtt_us": self.tbtt_us % self.beacon_us, "airtime_us": air,
                "targets": targets}

    def end_window(self, until_us: int) -> list[tuple[str, dict[str, Any]]]:
        """raw_phase record for the TSCH client when the phase is known and has changed."""
        p = self.phase()
        if p is None or p == self._last:
            return []
        self._last = p
        self._version += 1
        rec = {"version": self._version, "t_us": until_us, **p}
        self._emitted.append(rec)
        return [("raw_phase", rec)]

    def summary(self) -> dict[str, Any]:
        return {"ctrl_consumed": self._consumed, "raw_phase_records": len(self._emitted),
                "last": self._emitted[-1] if self._emitted else None}
