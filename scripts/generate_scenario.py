#!/usr/bin/env python3
"""Render a YAML scenario into everything a lockstep run needs (Phase 3A).

    scripts/generate_scenario.py <config.yaml> --out <run_dir> [--broker tcp://127.0.0.1:5590]
        [--duration-s S] [--seed N] [--delta-us US] [--link-us US] [--set section.key=value ...]

Writes into <run_dir>:
  sim.csc         Cooja simulation (border routers + TSCH senders, positions, LockstepBridgePlugin config)
  ns3.args        halow_lockstep_bridge arguments, one per line
  broker.args     bridge.sync_broker arguments, one per line
  scenario.env    shell variables for scripts/run_lockstep.sh (SIM_S, SEED, DELTA_US, LINK_US, ...)
  scenario.json   fully resolved configuration plus derived topology (motes, clusters, hops, prefixes, STAs)
  coexistence.json  Sub-1 GHz coexistence model configuration for the broker (only when coexistence.enabled)

and contiki-side/apps/scenario-conf.h (Contiki compile-time values), rewritten only when its content changes so
that unchanged scenarios do not trigger a firmware rebuild. One checkout therefore builds one Contiki configuration
at a time: do not run scenarios with different compile-time values in parallel.

Mote numbering: border routers are motes 1..B, TSCH senders are motes B+1..B+N. Sender i belongs to cluster
(i * B) // N (contiguous blocks). Clusters are separated by more than the interference range, so each one is an
independent TSCH network with its own RPL root and IPv6 prefix (BR 1: fd00::/64, BR k: fd00:0:0:<k-1>::/64).
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import random
import sys
from collections import deque
from pathlib import Path
from xml.sax.saxutils import escape

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge.interference import CoexistenceConfig, CoexistenceConfigError  # noqa: E402
SCENARIO_CONF_H = ROOT / "contiki-side" / "apps" / "scenario-conf.h"
APPS = ROOT / "contiki-side" / "apps"

DEFAULTS = {
    "simulation": {"duration_s": 60, "delta_ms": 1.0, "link_delay_ms": 1.0, "seed": 1, "ns3_rng_run": 1},
    "tsch_network": {
        "num_nodes": 3, "num_border_routers": 1, "topology": "star", "positions": None,
        "tx_range_m": 50.0, "interference_range_m": 100.0, "star_radius_m": 30.0, "grid_spacing_m": 30.0,
        "disk_radius_m": 80.0, "topology_seed": None, "slotframe_length": 3, "traffic_interval_s": 5,
        "payload_bytes": 24, "telemetry_interval_s": 10,
    },
    "halow_network": {
        "num_stas": 1, "channel_mhz": 1, "beacon_interval_ms": 102.4, "dtim_period": 1, "raw_groups": 1,
        "raw_slot_duration_ms": "auto", "distance_m": 50.0,
    },
    "energy_model": {"voltage_v": 3.0,
                     "current_ma": {"tx": 17.4, "listen": 18.8, "cpu": 1.8, "lpm": 0.0545, "deep_lpm": 0.0001}},
    # Phase 3B: cross-layer CTRL channel (ns-3 HaLow TX telemetry + broker CTRL event log)
    "cross_layer": {"enabled": False},
    # Phase 3B: Sub-1 GHz HaLow/TSCH coexistence model (bridge/interference.py). The HaLow bandwidth and beacon
    # interval come from halow_network; seed null = simulation.seed.
    "coexistence": {
        "enabled": False, "mode": "per", "seed": None, "halow_activity": "ns3",
        "tsch_ch0_mhz": 902.2, "tsch_channel_spacing_mhz": 0.2, "tsch_channel_bw_mhz": 0.2,
        "tsch_hopping_sequence": list(range(0, 64, 4)), "tsch_timeslot_us": 10000, "tsch_tx_offset_us": 2120,
        "tsch_frame_us": 4256, "halow_center_mhz": 906.5, "beacon_airtime_us": 1500, "beacon_phase_us": 0,
        "background_load": 0.0, "data_rate_kbps": 300, "preamble_us": 560, "per_overlap": 0.9, "per_base": 0.0,
        "blacklist_threshold": 3,
    },
}

HALOW_PREFIX = "fd01::/64"
HALOW_AP = "fd01::1"

MOTE_INTERFACES = """\
      <moteinterface>org.contikios.cooja.interfaces.Position</moteinterface>
      <moteinterface>org.contikios.cooja.interfaces.Battery</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiVib</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiMoteID</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiRS232</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiBeeper</moteinterface>
      <moteinterface>org.contikios.cooja.interfaces.IPAddress</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiRadio</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiButton</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiPIR</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiClock</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiLED</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiCFS</moteinterface>
      <moteinterface>org.contikios.cooja.contikimote.interfaces.ContikiEEPROM</moteinterface>
      <moteinterface>org.contikios.cooja.interfaces.Mote2MoteRelations</moteinterface>
      <moteinterface>org.contikios.cooja.interfaces.MoteAttributes</moteinterface>
"""


class ConfigError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------- configuration
def merge(base: dict, over: dict, path: str = "") -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k not in base:
            raise ConfigError(f"unknown key: {path}{k}")
        out[k] = merge(base[k], v, f"{path}{k}.") if isinstance(base[k], dict) and isinstance(v, dict) else v
    return out


def apply_set(cfg: dict, item: str) -> None:
    key, sep, raw = item.partition("=")
    parts = key.split(".")
    if not sep or len(parts) != 2 or parts[0] not in cfg or parts[1] not in cfg[parts[0]]:
        raise ConfigError(f"--set expects section.key=value with a known key: {item}")
    cfg[parts[0]][parts[1]] = yaml.safe_load(raw)


def us(ms: float, what: str) -> int:
    v = round(float(ms) * 1000)
    if abs(v - float(ms) * 1000) > 1e-6:
        raise ConfigError(f"{what} must be a whole number of microseconds: {ms} ms")
    return v


def check_int(v, lo: int, hi: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ConfigError(f"{what} must be an integer in [{lo}, {hi}], got {v!r}")
    return v


def validate(cfg: dict) -> dict:
    s, t, h = cfg["simulation"], cfg["tsch_network"], cfg["halow_network"]
    d = {
        "sim_s": check_int(s["duration_s"], 1, 86400, "simulation.duration_s"),
        "delta_us": us(s["delta_ms"], "simulation.delta_ms"),
        "link_us": us(s["link_delay_ms"], "simulation.link_delay_ms"),
        "seed": check_int(s["seed"], 0, 2**31 - 1, "simulation.seed"),
        "ns3_rng_run": check_int(s["ns3_rng_run"], 1, 2**31 - 1, "simulation.ns3_rng_run"),
    }
    if not 0 < d["delta_us"] <= d["link_us"]:
        raise ConfigError("need 0 < delta_ms <= link_delay_ms (conservative lockstep causality)")
    check_int(t["num_nodes"], 1, 200, "tsch_network.num_nodes")
    check_int(t["num_border_routers"], 1, 8, "tsch_network.num_border_routers")
    if t["num_nodes"] < t["num_border_routers"]:
        raise ConfigError("tsch_network.num_nodes must be >= num_border_routers (every cluster needs a node)")
    if t["topology"] not in ("star", "grid", "random_disk", "manual"):
        raise ConfigError(f"tsch_network.topology must be star|grid|random_disk|manual, got {t['topology']!r}")
    check_int(t["slotframe_length"], 1, 1000, "tsch_network.slotframe_length")
    check_int(t["payload_bytes"], 24, 512, "tsch_network.payload_bytes")
    d["send_interval_ms"] = check_int(round(float(t["traffic_interval_s"]) * 1000), 100, 3_600_000,
                                      "tsch_network.traffic_interval_s (ms)")
    d["telemetry_interval_ms"] = check_int(round(float(t["telemetry_interval_s"]) * 1000), 100, 3_600_000,
                                           "tsch_network.telemetry_interval_s (ms)")
    if not 0 < float(t["tx_range_m"]) <= float(t["interference_range_m"]):
        raise ConfigError("need 0 < tx_range_m <= interference_range_m")
    n_sta = check_int(h["num_stas"], 1, 63, "halow_network.num_stas")
    if h["channel_mhz"] not in (1, 2):
        raise ConfigError("halow_network.channel_mhz must be 1 or 2")
    d["beacon_us"] = us(h["beacon_interval_ms"], "halow_network.beacon_interval_ms")
    check_int(h["dtim_period"], 1, 255, "halow_network.dtim_period")
    check_int(h["raw_groups"], 1, min(n_sta, 8), "halow_network.raw_groups (<= num_stas, <= 8)")
    rs = h["raw_slot_duration_ms"]
    d["raw_slot_us"] = 0 if rs == "auto" else us(rs, "halow_network.raw_slot_duration_ms")
    if d["raw_slot_us"] and d["raw_slot_us"] < 620:
        raise ConfigError("halow_network.raw_slot_duration_ms must be 'auto' or >= 0.62")
    co = cfg["coexistence"]
    for sec in ("cross_layer", "coexistence"):
        if not isinstance(cfg[sec]["enabled"], bool):
            raise ConfigError(f"{sec}.enabled must be true or false")
    d["coexistence"] = None
    if co["enabled"]:
        model = {k: v for k, v in co.items()}
        model["seed"] = d["seed"] if co["seed"] is None else co["seed"]
        model.update(halow_bw_mhz=float(h["channel_mhz"]), beacon_interval_us=d["beacon_us"], tsch_clients=["cooja"])
        try:
            CoexistenceConfig.from_dict(model)
        except (CoexistenceConfigError, TypeError) as e:
            raise ConfigError(str(e)) from e
        d["coexistence"] = model
    # ns-3 telemetry is needed when the coexistence model takes HaLow activity from ns-3
    d["ctrl"] = bool(cfg["cross_layer"]["enabled"] or (co["enabled"] and co["halow_activity"] == "ns3"))
    return d


# ---------------------------------------------------------------------------------------------- topology
def cluster_sizes(n: int, b: int) -> list[int]:
    return [sum(1 for i in range(n) if (i * b) // n == c) for c in range(b)]


def star(n: int, r: float) -> list[tuple[float, float]]:
    return [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def grid(n: int, s: float) -> list[tuple[float, float]]:
    """BR on the cell closest to the centre of a k x k grid, nodes on the remaining cells in row-major order."""
    k = math.ceil(math.sqrt(n + 1))
    rows = math.ceil((n + 1) / k)
    cells = [(c, r) for r in range(rows) for c in range(k)]
    cx, cy = (k - 1) / 2, (rows - 1) / 2
    br = min(cells, key=lambda p: ((p[0] - cx) ** 2 + (p[1] - cy) ** 2, p[1], p[0]))
    return [((c - br[0]) * s, (r - br[1]) * s) for c, r in cells if (c, r) != br][:n]


def hops(br: tuple[float, float], nodes: list[tuple[float, float]], rng_m: float) -> list[int | None]:
    pts = [br] + nodes
    dist = [None] * len(pts)
    dist[0] = 0
    q = deque([0])
    while q:
        i = q.popleft()
        for j, p in enumerate(pts):
            if dist[j] is None and math.dist(pts[i], p) <= rng_m:
                dist[j] = dist[i] + 1
                q.append(j)
    return dist[1:]


def random_disk(n: int, radius: float, rng_m: float, rng: random.Random) -> list[tuple[float, float]]:
    for _ in range(10000):
        pts = []
        for _ in range(n):
            r, a = radius * math.sqrt(rng.random()), 2 * math.pi * rng.random()
            pts.append((round(r * math.cos(a), 2), round(r * math.sin(a), 2)))
        if all(h is not None for h in hops((0.0, 0.0), pts, rng_m)):
            return pts
    raise ConfigError("random_disk: no connected placement found in 10000 draws; reduce disk_radius_m")


def build_topology(cfg: dict, seed: int) -> list[dict]:
    """Clusters with local coordinates (BR at its origin) shifted along x so that clusters cannot hear each other."""
    t = cfg["tsch_network"]
    n, b = t["num_nodes"], t["num_border_routers"]
    sizes = cluster_sizes(n, b)
    rng_m, intf = float(t["tx_range_m"]), float(t["interference_range_m"])
    clusters = []
    if t["topology"] == "manual":
        pos = t["positions"] or {}
        brs, nodes = pos.get("border_routers") or [], pos.get("nodes") or []
        if len(brs) != b or len(nodes) != n:
            raise ConfigError(f"manual topology needs {b} border_routers and {n} nodes positions")
        start = 0
        for c in range(b):
            clusters.append({"br": tuple(map(float, brs[c])), "nodes": [tuple(map(float, p)) for p in
                                                                         nodes[start:start + sizes[c]]],
                             "absolute": True})
            start += sizes[c]
    else:
        topo_seed = t["topology_seed"] if t["topology_seed"] is not None else seed
        for c in range(b):
            if t["topology"] == "star":
                local = star(sizes[c], float(t["star_radius_m"]))
            elif t["topology"] == "grid":
                local = grid(sizes[c], float(t["grid_spacing_m"]))
            else:
                local = random_disk(sizes[c], float(t["disk_radius_m"]), rng_m, random.Random(f"{topo_seed}:{c}"))
            clusters.append({"br": (0.0, 0.0), "nodes": local, "absolute": False})
        x = 0.0
        for c, cl in enumerate(clusters):
            xs = [0.0] + [p[0] for p in cl["nodes"]]
            shift = x - min(xs) if c else 0.0
            cl["br"] = (round(cl["br"][0] + shift, 2), cl["br"][1])
            cl["nodes"] = [(round(p[0] + shift, 2), round(p[1], 2)) for p in cl["nodes"]]
            x = max(xs) + shift + intf + 10.0
    for c, cl in enumerate(clusters):
        cl["hops"] = hops(cl["br"], cl["nodes"], rng_m)
        if any(h is None for h in cl["hops"]):
            raise ConfigError(f"cluster {c + 1}: some nodes cannot reach their border router within tx_range_m")
    for i, a in enumerate(clusters):
        for c2 in clusters[i + 1:]:
            d = min(math.dist(p, q) for p in [a["br"]] + a["nodes"] for q in [c2["br"]] + c2["nodes"])
            if d <= intf:
                raise ConfigError(f"clusters are {d:.1f} m apart, within interference_range_m; move them apart")
    return clusters


def prefix_for_br(k: int) -> str:
    return "fd00::/64" if k == 1 else f"fd00:0:0:{k - 1:x}::/64"


# ---------------------------------------------------------------------------------------------- rendering
def mote_xml(mote_id: int, x: float, y: float) -> str:
    return f"""      <mote>
        <interface_config>
          org.contikios.cooja.interfaces.Position
          <pos x="{x:.1f}" y="{y:.1f}" />
        </interface_config>
        <interface_config>
          org.contikios.cooja.contikimote.interfaces.ContikiMoteID
          <id>{mote_id}</id>
        </interface_config>
      </mote>
"""


def render_csc(name: str, cfg: dict, d: dict, motes: list[dict], broker: str, events_log: Path,
               recv_timeout_ms: int) -> str:
    t = cfg["tsch_network"]
    brs = [m for m in motes if m["role"] == "br"]
    nodes = [m for m in motes if m["role"] == "node"]
    br_xml = "".join(mote_xml(m["id"], m["x"], m["y"]) for m in brs)
    node_xml = "".join(mote_xml(m["id"], m["x"], m["y"]) for m in nodes)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by scripts/generate_scenario.py from {escape(name)}: {len(brs)} border router(s), {len(nodes)} TSCH
     sender(s), topology {escape(str(t["topology"]))}. The border router serial lines are bridged to the lockstep
     broker by LockstepBridgePlugin (virtual time, no speed limit). -->
<simconf version="2023090101">
  <simulation>
    <title>{escape(name)}</title>
    <randomseed>{d["seed"]}</randomseed>
    <motedelay_us>1000000</motedelay_us>
    <radiomedium>
      org.contikios.cooja.radiomediums.UDGM
      <transmitting_range>{float(t["tx_range_m"]):.1f}</transmitting_range>
      <interference_range>{float(t["interference_range_m"]):.1f}</interference_range>
      <success_ratio_tx>1.0</success_ratio_tx>
      <success_ratio_rx>1.0</success_ratio_rx>
    </radiomedium>
    <events>
      <logoutput>40000</logoutput>
    </events>
    <motetype>
      org.contikios.cooja.contikimote.ContikiMoteType
      <description>TSCH RPL border router</description>
      <source>{APPS}/border-router/border-router.c</source>
      <commands>$(MAKE) -j$(CPUS) border-router.cooja TARGET=cooja</commands>
{MOTE_INTERFACES}{br_xml}    </motetype>
    <motetype>
      org.contikios.cooja.contikimote.ContikiMoteType
      <description>TSCH UDP sender</description>
      <source>{APPS}/tsch-udp-sender/tsch-udp-sender.c</source>
      <commands>$(MAKE) -j$(CPUS) tsch-udp-sender.cooja TARGET=cooja</commands>
{MOTE_INTERFACES}{node_xml}    </motetype>
  </simulation>
  <plugin>
    halowbridge.LockstepBridgePlugin
    <plugin_config>
      <broker>{escape(broker)}</broker>
      <name>cooja</name>
      <prefix>{",".join(m["prefix"] for m in brs)}</prefix>
      <br_mote_id>{",".join(str(m["id"]) for m in brs)}</br_mote_id>
      <events_log>{escape(str(events_log))}</events_log>
      <recv_timeout_ms>{recv_timeout_ms}</recv_timeout_ms>
    </plugin_config>
  </plugin>
</simconf>
"""


def render_conf_h(cfg: dict, d: dict) -> str:
    t = cfg["tsch_network"]
    return ("/* Generated by scripts/generate_scenario.py: Contiki compile-time scenario values. Do not edit. */\n"
            "#ifndef SCENARIO_CONF_H_\n#define SCENARIO_CONF_H_\n"
            f"#define TSCH_SCHEDULE_CONF_DEFAULT_LENGTH {t['slotframe_length']}\n"
            f"#define APP_SEND_INTERVAL_MS {d['send_interval_ms']}\n"
            f"#define APP_PAYLOAD_LEN {t['payload_bytes']}\n"
            f"#define APP_TELEMETRY_INTERVAL_MS {d['telemetry_interval_ms']}\n"
            "#endif\n")


def generate(config: Path, out: Path, broker: str, overrides: list[str], recv_timeout_ms: int = 600000,
             conf_h: Path = SCENARIO_CONF_H) -> dict:
    raw = yaml.safe_load(config.read_text()) or {}
    cfg = merge(DEFAULTS, raw)
    for item in overrides:
        apply_set(cfg, item)
    d = validate(cfg)
    t, h = cfg["tsch_network"], cfg["halow_network"]
    b, n_sta = t["num_border_routers"], h["num_stas"]

    clusters = build_topology(cfg, d["seed"])
    motes, next_id = [], b + 1
    for c, cl in enumerate(clusters):
        k = c + 1
        motes.append({"id": k, "role": "br", "cluster": k, "x": cl["br"][0], "y": cl["br"][1], "hops": 0,
                      "prefix": prefix_for_br(k), "sta": (k - 1) % n_sta + 1})
    for c, cl in enumerate(clusters):
        for p, hp in zip(cl["nodes"], cl["hops"]):
            motes.append({"id": next_id, "role": "node", "cluster": c + 1, "x": p[0], "y": p[1], "hops": hp})
            next_id += 1
    brs = [m for m in motes if m["role"] == "br"]
    subnets = ",".join(f"{m['prefix']}@{m['sta']}" for m in brs)

    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    (out / "sim.csc").write_text(render_csc(config.stem, cfg, d, motes, broker, out / "cooja_events.log",
                                            recv_timeout_ms))
    ns3_args = [f"--broker={broker}", "--name=ns3", f"--prefix={HALOW_PREFIX}", f"--apAddr={HALOW_AP}",
                f"--recvTimeoutMs={recv_timeout_ms}", f"--tracePrefix={out / 'ns3'}", f"--statsJson={out / 'ns3_stats.json'}",
                f"--numStas={n_sta}", f"--channelWidth={h['channel_mhz']}", f"--beaconUs={d['beacon_us']}",
                f"--dtimPeriod={h['dtim_period']}", f"--rawGroups={h['raw_groups']}", f"--rawSlotUs={d['raw_slot_us']}",
                f"--distance={float(h['distance_m'])}", f"--subnets={subnets}", f"--RngRun={d['ns3_rng_run']}"]
    if d["ctrl"]:
        ns3_args.append("--ctrl=1")
    (out / "ns3.args").write_text("\n".join(ns3_args) + "\n")
    broker_args = ["--bind", broker, "--clients", "cooja", "ns3", "--window-us", str(d["delta_us"]),
                   "--link-delay-us", str(d["link_us"]), "--end-us", str(d["sim_s"] * 1_000_000),
                   "--trace", str(out / "lockstep_trace.jsonl"), "--csv", str(out / "lockstep.csv"),
                   "--hello-timeout-ms", str(recv_timeout_ms), "--recv-timeout-ms", "120000"]
    if d["ctrl"] or d["coexistence"]:
        broker_args += ["--ctrl-trace", str(out / "ctrl_trace.jsonl")]
    if d["coexistence"]:
        (out / "coexistence.json").write_text(json.dumps(d["coexistence"], indent=2) + "\n")
        broker_args += ["--coexistence", str(out / "coexistence.json")]
    (out / "broker.args").write_text("\n".join(broker_args) + "\n")
    (out / "scenario.env").write_text(
        f"SIM_S={d['sim_s']}\nSEED={d['seed']}\nDELTA_US={d['delta_us']}\nLINK_US={d['link_us']}\n"
        f"NS3_RNG_RUN={d['ns3_rng_run']}\nNUM_BRS={b}\nNUM_NODES={t['num_nodes']}\nNUM_STAS={n_sta}\n"
        f"CTRL_ENABLED={int(d['ctrl'])}\nCOEXISTENCE_ENABLED={int(bool(d['coexistence']))}\n")
    resolved = {"config_file": str(config), "config": cfg, "derived": {**d, "subnets": subnets,
                                                                       "halow_prefix": HALOW_PREFIX, "motes": motes}}
    (out / "scenario.json").write_text(json.dumps(resolved, indent=2) + "\n")

    conf_text = render_conf_h(cfg, d)
    changed = not conf_h.exists() or conf_h.read_text() != conf_text
    if changed:
        conf_h.write_text(conf_text)
    return {"run_dir": str(out), "motes": len(motes), "border_routers": b, "nodes": t["num_nodes"],
            "stas": n_sta, "subnets": subnets, "max_hops": max(m["hops"] for m in motes),
            "ctrl": d["ctrl"], "coexistence": bool(d["coexistence"]),
            "contiki_conf_changed": changed, **{k: d[k] for k in ("sim_s", "delta_us", "link_us", "seed")}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config", type=Path)
    ap.add_argument("--out", type=Path, required=True, help="run directory")
    ap.add_argument("--broker", default="tcp://127.0.0.1:5590")
    ap.add_argument("--recv-timeout-ms", type=int, default=600000)
    ap.add_argument("--duration-s", type=int, help="override simulation.duration_s")
    ap.add_argument("--seed", type=int, help="override simulation.seed")
    ap.add_argument("--delta-us", type=int, help="override simulation.delta_ms (in microseconds)")
    ap.add_argument("--link-us", type=int, help="override simulation.link_delay_ms (in microseconds)")
    ap.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE")
    a = ap.parse_args()
    sets = list(a.set)
    if a.duration_s is not None:
        sets.append(f"simulation.duration_s={a.duration_s}")
    if a.seed is not None:
        sets.append(f"simulation.seed={a.seed}")
    if a.delta_us is not None:
        sets.append(f"simulation.delta_ms={a.delta_us / 1000}")
    if a.link_us is not None:
        sets.append(f"simulation.link_delay_ms={a.link_us / 1000}")
    try:
        print(json.dumps(generate(a.config, a.out, a.broker, sets, a.recv_timeout_ms)))
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
