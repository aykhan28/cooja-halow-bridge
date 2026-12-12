"""ZeroMQ lockstep time-synchronization broker — protocol v2 (docs/lockstep_design.md).

    python3 -m bridge.sync_broker --bind tcp://127.0.0.1:5555 --clients cooja ns3 \
        --window-us 1000 --link-delay-us 1000 --end-us 60000000 \
        --trace logs/run-x/lockstep_trace.jsonl --csv logs/run-x/lockstep.csv \
        [--ctrl-trace logs/run-x/ctrl_trace.jsonl] [--coexistence logs/run-x/coexistence.json]
        [--phase-align logs/run-x/phase_align.json]

Algorithm (half-open windows [T, T+Δ)):
  1. All clients send HELLO{name, proto:2, prefixes}.
  2. The broker sends ADVANCE{until=T+Δ, pkts=deliveries} to each client.
  3. Each client processes events in [T, until) and returns IPv6 packets produced in that window via READY{t_us=until, pkts}.
  4. Each packet is routed to its destination client by longest-prefix match on the destination IPv6 address,
     queued with t_rx = t_tx + L, and delivered in the ADVANCE for the window containing t_rx.
     When Δ <= L, t_rx >= next window start always holds (zero causality error); when Δ > L, a late
     packet is clamped to the window start and counted in late_us.
  5. Delivery order is deterministic: (t_rx_us, sender name, per-sender index) — independent of ZMQ message arrival order.
  6. Cross-layer control (Phase 3B): CTRL records sent by a client during window [T, until) are routed at the
     window boundary in (t_us, sender, index) order and delivered in the next ADVANCE (`ctrl` list) to clients that
     announced caps:["ctrl"]; records addressed to "broker" feed the optional Sub-1 GHz coexistence model
     (bridge/interference.py), which may drop packets on their TSCH hop and emit channel-blacklist feedback.
  7. Closed loop (Phase 3C): broker-addressed records also feed the optional HaLow phase aligner
     (bridge/closed_loop.py), which turns the AP's beacon/RAW layout into `raw_phase` records for the TSCH client;
     TSCH-side reports (tsch_hopping, br_status) close the coexistence loop.

Routing/delivery logic lives in the socketless `LockstepCore` class (unit-tested); `run()` is the ZMQ ROUTER wrapper.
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

if __package__ in (None, ""):  # when run as `python bridge/sync_broker.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from bridge.closed_loop import PhaseAligner, PhaseConfig
    from bridge.interference import CoexistenceConfig, CoexistenceModel
    from bridge.protocol import (BYE, CAP_CTRL, CTRL, CTRL_BROADCAST, CTRL_BROKER, HELLO, PROTO_VERSION, READY,
                                 Msg, ProtocolError, advance, bye, ipv6_endpoints, validate_ctrl_data,
                                 validate_ctrl_kind)
else:
    from .closed_loop import PhaseAligner, PhaseConfig
    from .interference import CoexistenceConfig, CoexistenceModel
    from .protocol import (BYE, CAP_CTRL, CTRL, CTRL_BROADCAST, CTRL_BROKER, HELLO, PROTO_VERSION, READY, Msg,
                           ProtocolError, advance, bye, ipv6_endpoints, validate_ctrl_data, validate_ctrl_kind)

log = logging.getLogger("sync_broker")


@dataclass(order=True)
class _Pending:
    t_rx_us: int
    src_client: str
    src_index: int          # index in sender's READY (deterministic tie-breaker)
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
    drop_end: int = 0  # undelivered at simulation end
    # Phase 3B (reported only when used, so Phase 2 broker results are unchanged)
    drop_interference: int = 0
    ctrl_received: int = 0
    ctrl_delivered: int = 0
    ctrl_to_broker: int = 0
    ctrl_drop_nocap: int = 0

    _OPTIONAL = ("drop_interference", "ctrl_received", "ctrl_delivered", "ctrl_to_broker", "ctrl_drop_nocap")

    def as_dict(self) -> dict[str, int]:
        return {k: v for k, v in self.__dict__.items() if k not in self._OPTIONAL or v}


class LockstepCore:
    """Socketless lockstep state machine: window counter, prefix routing, delayed batched delivery."""

    def __init__(self, window_us: int, link_delay_us: int, end_us: int,
                 coexistence: CoexistenceModel | None = None, aligner: PhaseAligner | None = None):
        if window_us <= 0 or link_delay_us < 0 or end_us <= 0:
            raise ValueError("window_us > 0, link_delay_us >= 0, end_us > 0 required")
        self.window_us = window_us
        self.link_delay_us = link_delay_us
        self.end_us = end_us
        self.t_us = 0  # current window start T
        self.routes: list[tuple[ipaddress.IPv6Network, str]] = []
        self.clients: list[str] = []
        self.pending: list[_Pending] = []
        self.stats = Stats()
        self.caps: dict[str, set[str]] = {}
        self.coexistence = coexistence
        self.aligner = aligner
        self._ctrl_in: list[tuple[int, str, int, str, str, dict[str, Any]]] = []   # (t_us, src, idx, dst, kind, data)
        self._ctrl_idx: dict[str, int] = {}
        self._ctrl_out: dict[str, list[dict[str, Any]]] = {}
        self.events: list[dict[str, Any]] = []   # deterministic CTRL/coexistence event log (drained by run())
        if window_us > link_delay_us:
            log.warning("Δ=%dus > L=%dus: packets may be clamped to window start (late_us); use Δ <= L for exactness",
                        window_us, link_delay_us)

    # ---- registration ----
    def register(self, hello_body: dict[str, Any]) -> str:
        name = hello_body.get("name")
        if hello_body.get("proto") != PROTO_VERSION:
            raise ProtocolError(f"{name}: proto={hello_body.get('proto')} (expected {PROTO_VERSION})")
        if not name or not isinstance(name, str) or name in self.clients or name in (CTRL_BROKER, CTRL_BROADCAST):
            raise ProtocolError(f"invalid or duplicate client name: {name!r}")
        caps = hello_body.get("caps", [])
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            raise ProtocolError(f"{name}: caps must be a list of strings")
        for p in hello_body.get("prefixes", []):
            net = ipaddress.IPv6Network(p, strict=False)
            # nested prefixes are allowed (longest prefix wins); two clients cannot own the same prefix
            for other, owner in self.routes:
                if net == other:
                    raise ProtocolError(f"{name} prefix {net} is already owned by client {owner}")
            self.routes.append((net, name))
        self.routes.sort(key=lambda r: r[0].prefixlen, reverse=True)  # longest prefix first
        self.clients.append(name)
        self.caps[name] = set(caps)
        return name

    def route(self, dst: ipaddress.IPv6Address) -> str | None:
        for net, owner in self.routes:
            if dst in net:
                return owner
        return None

    # ---- window ----
    @property
    def until_us(self) -> int:
        return min(self.t_us + self.window_us, self.end_us)

    @property
    def finished(self) -> bool:
        return self.t_us >= self.end_us

    def deliveries_for_window(self) -> dict[str, list[dict[str, Any]]]:
        """Deliveries for each client in current window [T, until); delivered items are removed from the queue."""
        T, until = self.t_us, self.until_us
        out: dict[str, list[dict[str, Any]]] = {c: [] for c in self.clients}
        keep: list[_Pending] = []
        for p in sorted(self.pending):
            if p.t_rx_us >= until:
                keep.append(p)
                continue
            t_rx = p.t_rx_us
            if t_rx < T:  # can only happen when Δ > L
                self.stats.late += 1
                self.stats.late_us_max = max(self.stats.late_us_max, T - t_rx)
                t_rx = T
            out[p.dst_client].append({"t_tx_us": p.t_tx_us, "t_rx_us": t_rx, "src_client": p.src_client,
                                      "src": p.src, "dst": p.dst, "data_hex": p.data_hex})
            self.stats.delivered += 1
        self.pending = keep
        return out

    # ---- cross-layer control channel ----
    def on_ctrl(self, name: str, body: dict[str, Any]) -> None:
        """Validate a client's CTRL message (sent during window [T, until)) and queue it for the boundary."""
        t = body.get("t_us")
        if isinstance(t, bool) or not isinstance(t, int) or not (self.t_us <= t < self.until_us):
            raise ProtocolError(f"{name} CTRL t_us={t!r} outside window [{self.t_us},{self.until_us})")
        dst = body.get("dst")
        if dst not in (CTRL_BROKER, CTRL_BROADCAST) and dst not in self.clients:
            raise ProtocolError(f"{name} CTRL unknown destination {dst!r}")
        if dst == name:
            raise ProtocolError(f"{name} CTRL addressed to itself")
        kind = validate_ctrl_kind(body.get("kind"))
        data = body.get("data", {})
        validate_ctrl_data(data)
        idx = self._ctrl_idx.get(name, 0)
        self._ctrl_idx[name] = idx + 1
        self._ctrl_in.append((t, name, idx, dst, kind, data))
        self.stats.ctrl_received += 1

    def _queue_ctrl(self, rec: dict[str, Any], recipients: list[str]) -> None:
        for c in recipients:
            if CAP_CTRL in self.caps.get(c, ()):
                self._ctrl_out.setdefault(c, []).append(rec)
            else:
                self.stats.ctrl_drop_nocap += 1

    def route_ctrl(self) -> None:
        """Route this window's CTRL records (deterministic order); call once per window before on_ready()."""
        for t, src, _idx, dst, kind, data in sorted(self._ctrl_in, key=lambda r: r[:3]):
            rec = {"t_us": t, "src_client": src, "dst": dst, "kind": kind, "data": data}
            self.events.append({"event": "ctrl", **rec})
            if dst == CTRL_BROKER:
                self.stats.ctrl_to_broker += 1
                if self.coexistence is not None:
                    self.coexistence.on_ctrl(rec)
                if self.aligner is not None:
                    self.aligner.on_ctrl(rec)
            elif dst == CTRL_BROADCAST:
                self._queue_ctrl(rec, [c for c in self.clients if c != src])
            else:
                self._queue_ctrl(rec, [dst])
        self._ctrl_in.clear()
        self._ctrl_idx.clear()
        if self.coexistence is not None:
            self.coexistence.telemetry_until(self.until_us)

    def ctrl_for_window(self) -> dict[str, list[dict[str, Any]]]:
        """CTRL records to deliver in the current window's ADVANCE (removed from the queue)."""
        out = {c: self._ctrl_out.pop(c, []) for c in self.clients}
        self.stats.ctrl_delivered += sum(len(v) for v in out.values())
        return out

    def _coexistence_drop(self, name: str, owner: str, idx: int, t_tx: int, src, dst, data_hex: str) -> bool:
        m = self.coexistence
        if m is None:
            return False
        tsch = m.cfg.tsch_clients
        key = f"{name}|{t_tx}|{idx}"
        nbytes = len(data_hex) // 2
        for direction, side, t in (("up", name, t_tx), ("down", owner, t_tx + self.link_delay_us)):
            if side in tsch and m.check(direction, t, key, nbytes):
                self.stats.drop_interference += 1
                self.events.append({"event": "coexistence_drop", "direction": direction, "t_us": t,
                                    "src_client": name, "t_tx_us": t_tx, "src": str(src), "dst": str(dst),
                                    "data_hex": data_hex})
                return True
        return False

    def on_ready(self, name: str, body: dict[str, Any]) -> None:
        """Validate a client's READY message and enqueue its packets for routing."""
        if body.get("t_us") != self.until_us:
            raise ProtocolError(f"{name} READY t_us={body.get('t_us')} expected {self.until_us}")
        for idx, pk in enumerate(body.get("pkts", [])):
            t_tx = int(pk["t_tx_us"])
            if not (self.t_us <= t_tx < self.until_us):
                raise ProtocolError(f"{name} packet t_tx={t_tx} outside window [{self.t_us},{self.until_us})")
            try:
                data = bytes.fromhex(pk["data_hex"])
                src, dst = ipv6_endpoints(data)
            except (ValueError, ProtocolError) as e:
                self.stats.drop_malformed += 1
                log.warning("%s dropped malformed packet: %s", name, e)
                continue
            if dst.is_multicast:
                self.stats.drop_multicast += 1  # ND/MLD is link-local; bridge routes at L3
                continue
            owner = self.route(dst)
            if owner is None:
                self.stats.drop_noroute += 1
                continue
            if owner == name:
                self.stats.drop_loop += 1
                continue
            if self._coexistence_drop(name, owner, idx, t_tx, src, dst, pk["data_hex"]):
                continue
            self.pending.append(_Pending(t_tx + self.link_delay_us, name, idx, t_tx, owner,
                                         str(src), str(dst), pk["data_hex"]))
            self.stats.forwarded += 1

    def advance_window(self) -> None:
        if self.coexistence is not None:
            for kind, data in self.coexistence.end_window(self.until_us):
                rec = {"t_us": self.until_us - 1, "src_client": CTRL_BROKER, "dst": ",".join(
                    self.coexistence.cfg.tsch_clients), "kind": kind, "data": data}
                self.events.append({"event": "ctrl", **rec})
                self._queue_ctrl(rec, [c for c in self.coexistence.cfg.tsch_clients if c in self.clients])
        if self.aligner is not None:
            for kind, data in self.aligner.end_window(self.until_us):
                rec = {"t_us": self.until_us - 1, "src_client": CTRL_BROKER, "dst": self.aligner.cfg.client,
                       "kind": kind, "data": data}
                self.events.append({"event": "ctrl", **rec})
                self._queue_ctrl(rec, [self.aligner.cfg.client] if self.aligner.cfg.client in self.clients else [])
        self.t_us = self.until_us
        self.stats.windows += 1
        if self.finished:
            self.stats.drop_end += len(self.pending)


class _Writers:
    """Deterministic trace (JSONL, no wall clock) and per-window CSV (including wall clock)."""

    def __init__(self, trace: Path | None, csv: Path | None, ctrl_trace: Path | None = None):
        self.trace = trace.open("w") if trace else None
        self.csv = csv.open("w") if csv else None
        self.ctrl_trace = ctrl_trace.open("w") if ctrl_trace else None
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

    def events(self, core: LockstepCore) -> None:
        """CTRL routing and coexistence drops (separate file: the delivery trace format is unchanged)."""
        if self.ctrl_trace:
            for e in core.events:
                self.ctrl_trace.write(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n")
        core.events.clear()

    def close(self):
        for f in (self.trace, self.csv, self.ctrl_trace):
            if f:
                f.close()


def run(bind: str, clients: Iterable[str], window_us: int, link_delay_us: int, end_us: int,
        trace: Path | None = None, csv: Path | None = None, recv_timeout_ms: int = 30000,
        hello_timeout_ms: int | None = None, ctrl_trace: Path | None = None,
        coexistence: CoexistenceConfig | None = None, phase: PhaseConfig | None = None) -> dict[str, Any]:
    """ZMQ ROUTER loop. Returns: {"ok": bool, "reason": str, "stats": {...}, "t_us": int[, "coexistence": {...}]}."""
    import zmq

    expected = list(clients)
    model = CoexistenceModel(coexistence) if coexistence is not None and coexistence.enabled else None
    aligner = PhaseAligner(phase) if phase is not None else None
    core = LockstepCore(window_us, link_delay_us, end_us, coexistence=model, aligner=aligner)
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.ROUTER)
    sock.setsockopt(zmq.LINGER, 1000)
    sock.RCVTIMEO = hello_timeout_ms or recv_timeout_ms  # client startup (Cooja build) may take a while
    sock.bind(bind)
    ident: dict[str, bytes] = {}
    out = _Writers(trace, csv, ctrl_trace)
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
                raise ProtocolError(f"expected HELLO: {m}")
            ident[core.register(m.body)] = zid
            log.info("HELLO %s prefixes=%s caps=%s", m.body["name"], m.body.get("prefixes"), m.body.get("caps", []))
        names_by_zid = {v: k for k, v in ident.items()}
        sock.RCVTIMEO = recv_timeout_ms

        while not core.finished:
            deliveries = core.deliveries_for_window()
            ctrl_out = core.ctrl_for_window()
            out.window(core, deliveries)
            for c in core.clients:
                send(c, advance(core.until_us, deliveries[c], ctrl_out[c]))
            waiting = set(core.clients)
            ready_bodies: dict[str, dict[str, Any]] = {}
            while waiting:
                zid, m = recv()
                name = names_by_zid.get(zid, "?")
                if m.type == BYE:
                    raise _ClientBye(name, m.body.get("reason", ""))
                if m.type == CTRL and name in waiting:
                    if m.body.get("name", name) != name:
                        raise ProtocolError(f"{name}: CTRL name mismatch {m.body.get('name')!r}")
                    core.on_ctrl(name, m.body)
                    continue
                if m.type != READY or name not in waiting:
                    raise ProtocolError(f"{name}: expected READY, got {m.type}")
                ready_bodies[name] = m.body
                waiting.discard(name)
            core.route_ctrl()  # telemetry of this window is known before its packets are checked
            for c in sorted(ready_bodies):  # process independently of arrival order
                core.on_ready(c, ready_bodies[c])
            core.advance_window()
            out.events(core)
    except _ClientBye as e:
        ok, reason = True, f"client_bye:{e.name}:{e.reason}"
    except ProtocolError as e:
        ok, reason = False, f"protocol_error: {e}"
        log.error(reason)
    except zmq.Again:
        ok, reason = False, "timeout"
        log.error("client did not respond (%d ms)", recv_timeout_ms)
    finally:
        for c in ident:
            try:
                send(c, bye(reason))
            except Exception:  # noqa: BLE001 — best effort on shutdown
                pass
        out.events(core)
        out.close()
        sock.close()
    result = {"ok": ok, "reason": reason, "t_us": core.t_us, "stats": core.stats.as_dict()}
    if model is not None:
        result["coexistence"] = model.summary()
    if aligner is not None:
        result["phase_align"] = aligner.summary()
    log.info("finished %s", result)
    return result


class _ClientBye(Exception):
    def __init__(self, name: str, reason: str):
        super().__init__(f"{name}: {reason}")
        self.name, self.reason = name, reason


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bind", default="tcp://127.0.0.1:5555")
    ap.add_argument("--clients", nargs="+", default=["cooja", "ns3"])
    ap.add_argument("--window-us", type=int, default=1000, help="window Δ (us)")
    ap.add_argument("--link-delay-us", type=int, default=1000, help="link delay L (us), Δ <= L recommended")
    ap.add_argument("--end-us", type=int, default=60_000_000)
    ap.add_argument("--trace", type=Path, help="deterministic delivery trace (JSONL)")
    ap.add_argument("--csv", type=Path, help="per-window CSV (including wall clock)")
    ap.add_argument("--recv-timeout-ms", type=int, default=30000)
    ap.add_argument("--hello-timeout-ms", type=int, help="HELLO wait timeout (default: recv)")
    ap.add_argument("--ctrl-trace", type=Path, help="CTRL routing / coexistence event log (JSONL)")
    ap.add_argument("--coexistence", type=Path,
                    help="Sub-1 GHz coexistence model configuration (JSON, see bridge/interference.py)")
    ap.add_argument("--phase-align", type=Path,
                    help="HaLow beacon/RAW phase alignment configuration (JSON, see bridge/closed_loop.py)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    coex = CoexistenceConfig.from_dict(json.loads(a.coexistence.read_text())) if a.coexistence else None
    r = run(a.bind, a.clients, a.window_us, a.link_delay_us, a.end_us, a.trace, a.csv, a.recv_timeout_ms,
            a.hello_timeout_ms, a.ctrl_trace, coex,
            PhaseConfig.from_dict(json.loads(a.phase_align.read_text())) if a.phase_align else None)
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
