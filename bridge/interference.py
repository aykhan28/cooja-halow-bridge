"""Sub-1 GHz cross-technology interference model between Wi-Fi HaLow and TSCH (Phase 3B, docs/cross_layer.md).

The model runs inside the sync broker. Every packet that crosses the bridge also crosses exactly one TSCH hop on
the Cooja side: an uplink packet was received by the border router over TSCH just before it entered the bridge,
and a downlink packet is transmitted by the border router over TSCH right after it leaves the bridge. For that
hop the model

  1. maps the packet to a TSCH timeslot (ASN = t // timeslot) and a physical channel through the hopping
     sequence (channel offset 0, as in the minimal schedule), excluding blacklisted channels;
  2. checks whether that channel's band overlaps the HaLow channel (|f_tsch - f_halow| < (bw_tsch + bw_halow)/2)
     and whether HaLow is transmitting during the TSCH frame [slot start + TxOffset, + frame duration);
  3. drops the packet with probability per_overlap (overlap) or per_base (no overlap).

HaLow activity comes from
  * telemetry: `halow_tx` CTRL records from the ns-3 client listing the real AP/STA PHY TX intervals
    (halow_activity: ns3), or the airtime of each bridged packet estimated from its length (halow_activity: model);
  * a predicted beacon schedule (beacon interval, airtime, phase; overridable at run time by `halow_config` and
    `beacon_phase` CTRL records), used beyond the telemetry horizon in ns3 mode and everywhere in model mode;
  * optional background load from other HaLow BSSs: one burst of background_load x beacon interval per beacon
    interval at a seed-derived offset.

In blacklist mode, a channel whose overlap count reaches blacklist_threshold is removed from the hopping sequence
at the next window boundary, and a `channel_blacklist` CTRL record is sent to the TSCH client(s).

Closed loop (Phase 3C, closed_loop: true): the TSCH side reports what it actually runs. `tsch_hopping` records from
the Cooja border router carry the live hopping sequence (IEEE 802.15.4 radio channels, mapped back to model channels
through tsch_radio_channels) and the TSCH network time; `br_status` records refresh the network time. The model then
takes the channel of a hop from the sequence in force at that time and the ASN from the reported network time,
instead of from its own blacklist decisions and t // timeslot. Blacklist decisions are still made here, but they only
take effect once the border router has applied them.

Determinism: every random draw is a hash of (seed, packet identity), so results do not depend on processing
order, wall clock or Python hash randomization; state changes (blacklist) are committed only at window boundaries.
This is a bridge-level abstraction of the border router's TSCH hop, not a replacement for Cooja's radio medium.
"""
from __future__ import annotations

import bisect
import hashlib
from dataclasses import dataclass, field, fields
from typing import Any

MODES = ("per", "blacklist")
ACTIVITY = ("ns3", "model")


class CoexistenceConfigError(ValueError):
    pass


@dataclass(frozen=True)
class CoexistenceConfig:
    enabled: bool = False
    mode: str = "per"                         # per | blacklist
    seed: int = 1
    tsch_clients: tuple[str, ...] = ("cooja",)
    # TSCH (IEEE 802.15.4g SUN, 915 MHz band, 200 kHz channel spacing)
    tsch_ch0_mhz: float = 902.2
    tsch_channel_spacing_mhz: float = 0.2
    tsch_channel_bw_mhz: float = 0.2
    tsch_hopping_sequence: tuple[int, ...] = tuple(range(0, 64, 4))
    tsch_timeslot_us: int = 10_000
    tsch_tx_offset_us: int = 2_120
    tsch_frame_us: int = 4_256
    # HaLow (802.11ah)
    halow_center_mhz: float = 906.5
    halow_bw_mhz: float = 1.0
    halow_activity: str = "ns3"               # ns3 (CTRL telemetry) | model (packet airtime)
    beacon_interval_us: int = 102_400
    beacon_airtime_us: int = 1_500
    beacon_phase_us: int = 0
    background_load: float = 0.0              # fraction of each beacon interval busy with other HaLow BSSs
    data_rate_kbps: int = 300
    preamble_us: int = 560
    # loss / feedback
    per_overlap: float = 0.9
    per_base: float = 0.0
    blacklist_threshold: int = 3
    # Phase 3C closed loop: follow the hopping sequence / network time reported by the TSCH border router
    closed_loop: bool = False
    tsch_radio_channels: tuple[int, ...] = ()   # radio channel of each tsch_hopping_sequence entry (same order)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "CoexistenceConfig":
        d = dict(d or {})
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(d) - known)
        if unknown:
            raise CoexistenceConfigError(f"unknown coexistence keys: {unknown}")
        for k in ("tsch_clients", "tsch_hopping_sequence", "tsch_radio_channels"):
            if k in d:
                d[k] = tuple(d[k])
        cfg = cls(**d)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        def chk(cond: bool, msg: str) -> None:
            if not cond:
                raise CoexistenceConfigError(msg)

        chk(self.mode in MODES, f"coexistence.mode must be one of {MODES}")
        chk(self.halow_activity in ACTIVITY, f"coexistence.halow_activity must be one of {ACTIVITY}")
        chk(len(self.tsch_hopping_sequence) > 0 and all(isinstance(c, int) and c >= 0
                                                        for c in self.tsch_hopping_sequence),
            "coexistence.tsch_hopping_sequence must be a non-empty list of channel indices >= 0")
        for k in ("tsch_timeslot_us", "tsch_frame_us", "beacon_interval_us", "data_rate_kbps"):
            chk(isinstance(getattr(self, k), int) and getattr(self, k) > 0, f"coexistence.{k} must be an integer > 0")
        for k in ("tsch_tx_offset_us", "beacon_airtime_us", "beacon_phase_us", "preamble_us", "seed"):
            chk(isinstance(getattr(self, k), int) and getattr(self, k) >= 0, f"coexistence.{k} must be an integer >= 0")
        chk(self.tsch_tx_offset_us + self.tsch_frame_us <= self.tsch_timeslot_us,
            "coexistence: tsch_tx_offset_us + tsch_frame_us must fit in tsch_timeslot_us")
        chk(self.beacon_airtime_us <= self.beacon_interval_us, "coexistence: beacon_airtime_us > beacon_interval_us")
        for k in ("per_overlap", "per_base", "background_load"):
            chk(0.0 <= float(getattr(self, k)) <= 1.0, f"coexistence.{k} must be in [0, 1]")
        chk(self.tsch_channel_spacing_mhz > 0 and self.tsch_channel_bw_mhz > 0 and self.halow_bw_mhz > 0,
            "coexistence: channel spacing and bandwidths must be > 0")
        chk(isinstance(self.blacklist_threshold, int) and self.blacklist_threshold >= 1,
            "coexistence.blacklist_threshold must be an integer >= 1")
        chk(len(self.tsch_clients) > 0, "coexistence.tsch_clients must not be empty")
        chk(isinstance(self.closed_loop, bool), "coexistence.closed_loop must be true or false")
        if self.tsch_radio_channels:
            chk(len(self.tsch_radio_channels) == len(self.tsch_hopping_sequence)
                and all(isinstance(c, int) and 0 <= c <= 255 for c in self.tsch_radio_channels)
                and len(set(self.tsch_radio_channels)) == len(self.tsch_radio_channels)
                and len(set(self.tsch_hopping_sequence)) == len(self.tsch_hopping_sequence),
                "coexistence.tsch_radio_channels must map each (distinct) tsch_hopping_sequence entry to a distinct "
                "radio channel 0..255")
        chk(not self.closed_loop or bool(self.tsch_radio_channels),
            "coexistence.closed_loop needs tsch_radio_channels")

    def to_radio(self, channels) -> list[int]:
        m = dict(zip(self.tsch_hopping_sequence, self.tsch_radio_channels))
        return [m[c] for c in channels if c in m]

    def from_radio(self, radio) -> list[int]:
        m = dict(zip(self.tsch_radio_channels, self.tsch_hopping_sequence))
        return [m[int(c)] for c in radio if int(c) in m]

    def channel_mhz(self, ch: int) -> float:
        return self.tsch_ch0_mhz + ch * self.tsch_channel_spacing_mhz

    def overlapping_channels(self) -> list[int]:
        half = (self.tsch_channel_bw_mhz + self.halow_bw_mhz) / 2
        return sorted({c for c in self.tsch_hopping_sequence
                       if abs(self.channel_mhz(c) - self.halow_center_mhz) < half - 1e-9})


def uniform(seed: int, key: str) -> float:
    """Deterministic U[0,1) from (seed, key): independent of call order and of PYTHONHASHSEED."""
    h = hashlib.sha256(f"{seed}|{key}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


@dataclass
class _ChannelStats:
    frames: int = 0
    overlap: int = 0
    dropped: int = 0


@dataclass
class CoexistenceModel:
    cfg: CoexistenceConfig
    blacklisted: set[int] = field(default_factory=set)
    _busy: list[tuple[int, int]] = field(default_factory=list)   # sorted (start, end) HaLow TX intervals
    _max_dur: int = 0
    _horizon_us: int = 0           # telemetry covers [0, horizon) in ns3 mode
    _overlap_count: dict[int, int] = field(default_factory=dict)
    _pending_blacklist: set[int] = field(default_factory=set)
    _stats: dict[int, _ChannelStats] = field(default_factory=dict)
    _checked: int = 0
    _dropped: int = 0
    _ctrl_consumed: int = 0
    _telemetry_intervals: int = 0
    _telemetry_seen: bool = False
    _events: list[dict[str, Any]] = field(default_factory=list)
    # closed loop: [(t_from_us, model channels)] reported by the TSCH side, and (t_us, net_us) of the latest report
    _reported: list[tuple[int, list[int]]] = field(default_factory=list)
    _net_ref: tuple[int, int] | None = None
    _net_br: int | None = None
    _tsch_reports: int = 0
    _applied: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.beacon_interval_us = self.cfg.beacon_interval_us
        self.beacon_phase_us = self.cfg.beacon_phase_us
        self.overlapping = set(self.cfg.overlapping_channels())

    # ---- HaLow activity ----
    def add_busy(self, start_us: int, dur_us: int) -> None:
        if dur_us <= 0:
            return
        bisect.insort(self._busy, (int(start_us), int(start_us) + int(dur_us)))
        self._max_dur = max(self._max_dur, int(dur_us))

    def airtime_us(self, nbytes: int) -> int:
        return self.cfg.preamble_us + -(-nbytes * 8 * 1000 // self.cfg.data_rate_kbps)

    def _beacons(self, a: int, b: int):
        bi, ph, air = self.beacon_interval_us, self.beacon_phase_us, self.cfg.beacon_airtime_us
        k = max(0, (a - ph - air) // bi)
        while True:
            s = ph + k * bi
            if s >= b:
                return
            if s + air > a:
                yield s, s + air
            k += 1

    def _background(self, a: int, b: int):
        load = float(self.cfg.background_load)
        if load <= 0:
            return
        bi, ph = self.beacon_interval_us, self.beacon_phase_us
        burst = int(round(load * bi))
        k = max(0, (a - ph) // bi - 1)
        while ph + k * bi < b:
            off = int(uniform(self.cfg.seed, f"bg|{k}") * (bi - burst + 1))
            s = ph + k * bi + off
            if s < b and s + burst > a:
                yield s, s + burst
            k += 1

    def busy(self, a: int, b: int) -> bool:
        """True if HaLow transmits at any time in [a, b)."""
        lo = bisect.bisect_left(self._busy, (a - self._max_dur, a - self._max_dur))
        for s, e in self._busy[lo:]:
            if s >= b:
                break
            if e > a:
                return True
        pa = a if self.cfg.halow_activity == "model" else max(a, self._horizon_us)
        if pa < b and any(True for _ in self._beacons(pa, b)):
            return True
        return any(True for _ in self._background(a, b))

    # ---- TSCH mapping ----
    def decided_sequence(self) -> list[int]:
        """Hopping sequence after the model's own blacklist decisions."""
        seq = [c for c in self.cfg.tsch_hopping_sequence if c not in self.blacklisted]
        return seq or list(self.cfg.tsch_hopping_sequence)

    def hopping_sequence(self, t_us: int | None = None) -> list[int]:
        """Sequence in force at t_us: the TSCH-reported one in closed loop, the decided one otherwise."""
        if not self.cfg.closed_loop:
            return self.decided_sequence()
        seq = list(self.cfg.tsch_hopping_sequence)
        for t_from, s in self._reported:
            if t_us is not None and t_from > t_us:
                break
            seq = s
        return seq

    def tsch_frame(self, t_us: int, direction: str) -> tuple[int, int, int]:
        """(asn, frame_start_us, frame_end_us) of the border router's TSCH hop adjacent to bridge time t_us."""
        ts, off, fr = self.cfg.tsch_timeslot_us, self.cfg.tsch_tx_offset_us, self.cfg.tsch_frame_us
        # TSCH network time = bridge time + shift (closed loop: from the border router's reports, else 0)
        shift = self._net_ref[1] - self._net_ref[0] if self.cfg.closed_loop and self._net_ref else 0
        t = t_us + shift
        if direction == "down":   # BR forwards in the first slot starting at or after t_us
            asn = -(-t // ts)
        else:                     # the frame was received completely before t_us
            asn = max(0, (t - off - fr) // ts)
        start = asn * ts + off - shift
        return asn, start, start + fr

    # ---- per packet ----
    def check(self, direction: str, t_us: int, key: str, nbytes: int = 0) -> bool:
        """Return True if the packet is lost on its TSCH hop. direction: "up" (TSCH -> bridge) | "down"."""
        asn, fs, fe = self.tsch_frame(t_us, direction)
        seq = self.hopping_sequence(t_us)
        ch = seq[asn % len(seq)]
        overlap = ch in self.overlapping and self.busy(fs, fe)
        per = float(self.cfg.per_overlap if overlap else self.cfg.per_base)
        drop = per > 0 and uniform(self.cfg.seed, f"pkt|{direction}|{key}") < per
        st = self._stats.setdefault(ch, _ChannelStats())
        st.frames += 1
        self._checked += 1
        if overlap:
            st.overlap += 1
            n = self._overlap_count[ch] = self._overlap_count.get(ch, 0) + 1
            if self.cfg.mode == "blacklist" and n >= self.cfg.blacklist_threshold and ch not in self.blacklisted:
                self._pending_blacklist.add(ch)
        if drop:
            st.dropped += 1
            self._dropped += 1
        if self.cfg.halow_activity == "model" and nbytes:
            # the packet itself occupies HaLow after (uplink) or before (downlink) its TSCH hop
            air = self.airtime_us(nbytes)
            self.add_busy(t_us if direction == "up" else t_us - air - 1, air)
        return drop

    # ---- control channel ----
    def on_ctrl(self, record: dict[str, Any]) -> bool:
        """Consume a broker-addressed CTRL record. Returns True if the kind is understood."""
        kind, data = record.get("kind"), record.get("data") or {}
        if kind in ("halow_tx", "halow_config"):
            self._telemetry_seen = True
        if kind == "halow_tx":
            for iv in data.get("intervals", []):
                self.add_busy(int(iv[0]), int(iv[1]))
                self._telemetry_intervals += 1
        elif kind == "beacon_phase":
            self.beacon_phase_us = int(data["tbtt_us"]) % self.beacon_interval_us
        elif kind == "halow_config":
            if int(data.get("beacon_us", 0)) > 0:
                self.beacon_interval_us = int(data["beacon_us"])
        elif kind in ("tsch_hopping", "br_status"):
            self._on_tsch_report(record, data)
        else:
            return False
        self._ctrl_consumed += 1
        return True

    def _on_tsch_report(self, record: dict[str, Any], data: dict[str, Any]) -> None:
        """Live TSCH state from a border router (closed loop). Only the first reporting BR sets the time base."""
        self._tsch_reports += 1
        if not self.cfg.closed_loop:
            return
        br = int(data.get("br", 0))
        if self._net_br is None:
            self._net_br = br
        if br != self._net_br:
            return
        t = int(record.get("t_us", 0))
        if data.get("net_us") is not None:
            self._net_ref = (t, int(data["net_us"]))
        if record.get("kind") == "tsch_hopping" and data.get("sequence"):
            seq = self.cfg.from_radio(data["sequence"])
            if seq and (not self._reported or self._reported[-1][1] != seq):
                self._reported.append((t, seq))
                self._applied.append({"t_us": t, "sequence": seq, "version": data.get("version")})

    def telemetry_until(self, until_us: int) -> None:
        """All HaLow TX intervals starting before until_us have been reported (called after the window's CTRL)."""
        if self._telemetry_seen and self.cfg.halow_activity == "ns3":
            self._horizon_us = until_us

    def end_window(self, until_us: int) -> list[tuple[str, dict[str, Any]]]:
        """Commit state at the window boundary; returns [(kind, data)] CTRL records for the TSCH clients."""
        # forget intervals that can no longer matter (oldest TSCH frame checked is ~one timeslot back)
        keep_from = until_us - 4 * self.cfg.tsch_timeslot_us - self._max_dur
        if self._busy and self._busy[0][0] < keep_from:
            self._busy = self._busy[bisect.bisect_left(self._busy, (keep_from, keep_from)):]
        out: list[tuple[str, dict[str, Any]]] = []
        if self._pending_blacklist:
            new = sorted(self._pending_blacklist)
            self.blacklisted |= self._pending_blacklist
            self._pending_blacklist.clear()
            self._events.append({"t_us": until_us, "blacklisted": new})
            rec: dict[str, Any] = {"t_us": until_us, "channels": new, "hopping_sequence": self.decided_sequence()}
            if self.cfg.tsch_radio_channels:
                rec["radio_channels"] = self.cfg.to_radio(new)
                rec["radio_hopping_sequence"] = self.cfg.to_radio(self.decided_sequence())
            out.append(("channel_blacklist", rec))
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "mode": self.cfg.mode, "halow_activity": self.cfg.halow_activity,
            "overlapping_channels": sorted(self.overlapping), "checked": self._checked, "dropped": self._dropped,
            "ctrl_consumed": self._ctrl_consumed, "telemetry_intervals": self._telemetry_intervals,
            "blacklisted": sorted(self.blacklisted), "blacklist_events": list(self._events),
            "per_channel": {str(c): vars(s) for c, s in sorted(self._stats.items())},
            **({"closed_loop": True, "tsch_reports": self._tsch_reports, "applied": list(self._applied)}
               if self.cfg.closed_loop else {}),
        }
