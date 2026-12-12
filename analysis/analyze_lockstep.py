#!/usr/bin/env python3
"""Lockstep run analysis (output of scripts/run_lockstep.sh): PDR, RTT, clock drift, energy, HaLow MAC stats.

    analysis/analyze_lockstep.py <run_dir> [--compare <run_dir2>] [--pretty] [--samples <file.json>]

Inputs (all virtual-timestamped; wall clock appears only in lockstep.csv):
  cooja_events.log      COOJA t_us=.. id=.. <mote log>  /  BRIDGE t_us=.. TX|INJECT|PREFIX_REPLY|SUMMARY ..
  ns3.log               NS3 t=<s> INJECT|CAPTURE|ECHO_RX|ECHO_TX|STA_ASSOC|SUMMARY ..
  lockstep_trace.jsonl  broker delivery trace {to, t_tx_us, t_rx_us, src, dst, data_hex, ...}
  lockstep.csv          per-window: t_us, until_us, wall_ns, n_deliver_total
  broker.log            last line: broker result JSON
  scenario.json         (Phase 3A) resolved scenario: mote roles/clusters and the energy model
  ns3_stats.json        (Phase 3A) per-STA MAC/PHY statistics from halow_lockstep_bridge
  ctrl_trace.jsonl      (Phase 3B) broker CTRL routing and coexistence drop events

Output: single JSON — PDR (uplink/echo), end-to-end RTT distribution, segment delays, loss classification,
clock drift (difference between scheduled t_rx and actual injection time; window boundary equality), determinism digests,
per-cluster PDR, per-node Energest energy and radio duty cycle (last cumulative APP ENERGEST line of each node), and the
ghost-STA MAC/PHY statistics (TX/RX packets, retries, sleep time). Phase 3B adds the coexistence model summary,
CTRL record counts, losses attributed to Sub-1 GHz interference on the border router's TSCH hop, and
--samples: per-packet RTT and segment latencies (JSON) for analysis/plot_results.py.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

RE_COOJA = re.compile(r"^COOJA t_us=(\d+) id=(\d+) (.*)$")
RE_BRIDGE = re.compile(r"^BRIDGE t_us=(\d+) (\w+)(.*)$")
RE_NS3 = re.compile(r"^NS3 t=(\d+)\.(\d{6}) (\w+)(.*)$")
RE_KV = re.compile(r"(\w+)=(\"[^\"]*\"|\S+)")
TAIL_US = 3_000_000  # transmissions this close to run end count as "incomplete", not lost
DEFAULT_ENERGY_MODEL = {"voltage_v": 3.0,
                        "current_ma": {"tx": 17.4, "listen": 18.8, "cpu": 1.8, "lpm": 0.0545, "deep_lpm": 0.0001}}


def kv(s: str) -> dict[str, str]:
    return {k: v.strip('"') for k, v in RE_KV.findall(s)}


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(p / 100 * len(xs)) - 1))]


def dist(xs: list[float]) -> dict | None:
    if not xs:
        return None
    return {"n": len(xs), "min": round(min(xs), 3), "median": round(st.median(xs), 3), "mean": round(st.mean(xs), 3),
            "p95": round(pct(xs, 95), 3), "max": round(max(xs), 3)}


def norm6(a: str) -> str:
    return str(ipaddress.IPv6Address(a))


def telemetry(data_hex: str) -> tuple[int, int] | None:
    b = bytes.fromhex(data_hex)
    if len(b) >= 60 and b[6] == 17 and b[48:52] == b"HLW1":
        return int.from_bytes(b[52:54], "big"), int.from_bytes(b[56:60], "big")
    return None


def sha(path: Path, drop=None) -> str | None:
    if not path.exists():
        return None
    lines = path.read_text().splitlines(keepends=True)
    if drop:
        lines = [l for l in lines if not drop(l)]
    return hashlib.sha256("".join(lines).encode()).hexdigest()[:16]


def digests(run: Path) -> dict[str, str | None]:
    """Digests for determinism comparison; fields containing run-specific paths or wall clock are excluded."""
    csv = run / "lockstep.csv"
    csv_virtual = None
    if csv.exists():
        rows = [l.split(",") for l in csv.read_text().splitlines()]
        csv_virtual = hashlib.sha256("\n".join(f"{r[0]},{r[1]},{r[3]}" for r in rows).encode()).hexdigest()[:16]
    return {
        "lockstep_trace.jsonl": sha(run / "lockstep_trace.jsonl"),
        "cooja_events.log": sha(run / "cooja_events.log"),
        "ns3.log(-START)": sha(run / "ns3.log", drop=lambda l: " START " in l),
        "lockstep.csv(-wall_ns)": csv_virtual,
        **({"ctrl_trace.jsonl": sha(run / "ctrl_trace.jsonl")} if (run / "ctrl_trace.jsonl").exists() else {}),
    }


def energy(energest: dict[int, dict[str, str]], model: dict) -> dict:
    """Per-node energy from cumulative Energest ticks. Cooja native motes model radio states (TRANSMIT/LISTEN) but not
    MCU low-power modes (LPM stays 0, CPU equals the total time), so radio energy is reported separately."""
    v, cur = float(model["voltage_v"]), model["current_ma"]
    nodes = {}
    for n, d in sorted(energest.items()):
        sec = int(d["second"])
        t = {k: int(d[k]) / sec for k in ("cpu", "lpm", "deep_lpm", "tx", "listen", "total")}
        if t["total"] <= 0:
            continue
        radio_mj = v * (cur["tx"] * t["tx"] + cur["listen"] * t["listen"])
        mcu_mj = v * (cur["cpu"] * t["cpu"] + cur["lpm"] * t["lpm"] + cur["deep_lpm"] * t["deep_lpm"])
        nodes[n] = {"t_s": round(t["total"], 3), "tx_s": round(t["tx"], 4), "listen_s": round(t["listen"], 4),
                    "radio_duty_cycle": round((t["tx"] + t["listen"]) / t["total"], 5),
                    "tx_ratio": round(t["tx"] / t["total"], 5), "listen_ratio": round(t["listen"] / t["total"], 5),
                    "radio_energy_mj": round(radio_mj, 3), "mcu_energy_mj": round(mcu_mj, 3),
                    "avg_radio_current_ma": round(radio_mj / v / t["total"], 4)}
    dc = [x["radio_duty_cycle"] for x in nodes.values()]
    mcu_modeled = any(int(d["lpm"]) + int(d["deep_lpm"]) > 0 for d in energest.values())
    return {"model": model, "mcu_low_power_modeled": mcu_modeled, "nodes": nodes,
            "radio_duty_cycle": dist(dc), "radio_energy_mj": dist([x["radio_energy_mj"] for x in nodes.values()])}


def analyze(run: Path) -> dict:
    params = kv((run / "params.txt").read_text()) if (run / "params.txt").exists() else {}
    scen = json.loads((run / "scenario.json").read_text()) if (run / "scenario.json").exists() else None
    cluster_of = {m["id"]: m["cluster"] for m in scen["derived"]["motes"]} if scen else {}
    link_us = int(params.get("link_us", 1000))
    sim_end_us = int(params.get("sim_s", 60)) * 1_000_000

    # ---- Cooja
    app_tx, app_rx, app_rtt_ms = {}, {}, {}
    energest, tsch_state = {}, {}
    br_tx, br_inj = {}, {}
    inj_by_key_cooja = defaultdict(list)  # (t_us, src, dst) -> actual injection
    bridge_summary = {}
    for line in (run / "cooja_events.log").read_text().splitlines():
        if m := RE_COOJA.match(line):
            t, node, msg = int(m[1]), int(m[2]), m[3]
            if "] TX seq=" in msg:
                app_tx[(node, int(kv(msg)["seq"]))] = t
            elif "] RX echo seq=" in msg:
                d = kv(msg)
                app_rx[(node, int(d["seq"]))] = t
                app_rtt_ms[(node, int(d["seq"]))] = int(d["rtt_ms"])
            elif "] ENERGEST t_ms=" in msg:
                energest[node] = kv(msg.split("] ", 1)[1])
            elif "] TSCH t_ms=" in msg:
                tsch_state[node] = {k: int(v) for k, v in kv(msg.split("] ", 1)[1]).items()}
        elif m := RE_BRIDGE.match(line):
            t, ev, d = int(m[1]), m[2], kv(m[3])
            if ev == "SUMMARY":
                bridge_summary = {"t_us": t, **d}
                continue
            if ev not in ("TX", "INJECT"):
                continue
            key = (int(d["node"]), int(d["seq"])) if "node" in d else None
            if ev == "TX" and key:
                br_tx[key] = t
            if ev == "INJECT":
                inj_by_key_cooja[(norm6(d["src"]), norm6(d["dst"]))].append(t)
                if key:
                    br_inj[key] = t

    # ---- ns-3
    ns_inject_t, ap_rx, ap_tx = [], {}, {}
    ns3_summary, assoc_us = {}, None
    for line in (run / "ns3.log").read_text().splitlines():
        m = RE_NS3.match(line)
        if not m:
            continue
        t = int(m[1]) * 1_000_000 + int(m[2])
        ev, d = m[3], kv(m[4])
        if ev == "INJECT":
            ns_inject_t.append(t)
        elif ev == "ECHO_RX":
            ap_rx[(int(d["node"]), int(d["seq"]))] = t
        elif ev == "ECHO_TX":
            ap_tx[(int(d["node"]), int(d["seq"]))] = t
        elif ev == "STA_ASSOC" and assoc_us is None:
            assoc_us = t
        elif ev == "SUMMARY":
            ns3_summary = {"t_us": t, **d}

    # ---- broker trace: scheduled t_rx values
    trace = [json.loads(l) for l in (run / "lockstep_trace.jsonl").read_text().splitlines() if l.strip()]
    to_ns3 = sorted(d["t_rx_us"] for d in trace if d["to"] == "ns3")
    to_cooja = [d for d in trace if d["to"] == "cooja"]
    link_ok = all(d["t_rx_us"] - d["t_tx_us"] == link_us for d in trace)

    # clock drift: actual injection time at destination - broker's scheduled t_rx
    off_ns3 = [a - b for a, b in zip(sorted(ns_inject_t), to_ns3)] if len(ns_inject_t) == len(to_ns3) else None
    off_cooja = []
    pool = {k: sorted(v) for k, v in inj_by_key_cooja.items()}
    for d in sorted(to_cooja, key=lambda x: x["t_rx_us"]):
        lst = pool.get((norm6(d["src"]), norm6(d["dst"])), [])
        off_cooja.append(lst.pop(0) - d["t_rx_us"] if lst else None)
    offsets = [o for o in (off_ns3 or []) + off_cooja if o is not None]
    windows_b = None
    broker = {}
    bl = (run / "broker.log").read_text().strip().splitlines()
    if bl:
        try:
            broker = json.loads(bl[-1])
            windows_b = broker["stats"]["windows"]
        except (json.JSONDecodeError, KeyError):
            broker = {"raw_last_line": bl[-1][:200]}
    clock = {
        "max_abs_injection_offset_us": max((abs(o) for o in offsets), default=None),
        "injections_checked": len(offsets),
        "unmatched_injections": (0 if off_ns3 is not None else abs(len(ns_inject_t) - len(to_ns3)))
                                + sum(o is None for o in off_cooja),
        "end_time_us": {"broker": broker.get("t_us"), "cooja": int(bridge_summary.get("t_us", -1)),
                        "ns3": ns3_summary.get("t_us")},
        "windows": {"broker": windows_b, "cooja": int(bridge_summary.get("windows", -1)),
                    "ns3": int(ns3_summary.get("windows", -1))},
        "ns3_now_mismatch": int(ns3_summary.get("now_mismatch", -1)),
        "t_rx_equals_t_tx_plus_L": link_ok,
    }
    clock["drift_ms"] = (0.0 if clock["max_abs_injection_offset_us"] == 0 and clock["unmatched_injections"] == 0
                         and clock["ns3_now_mismatch"] == 0
                         and len({v for v in clock["end_time_us"].values()}) == 1
                         and len({v for v in clock["windows"].values()}) == 1
                         else None)

    # ---- Phase 3B: CTRL records and coexistence drops (broker event log)
    coex_drop = {"up": set(), "down": set()}
    ctrl_kinds: dict[str, int] = defaultdict(int)
    if (run / "ctrl_trace.jsonl").exists():
        for l in (run / "ctrl_trace.jsonl").read_text().splitlines():
            e = json.loads(l)
            if e.get("event") == "ctrl":
                ctrl_kinds[f"{e['src_client']}->{e['dst']}:{e['kind']}"] += 1
            elif e.get("event") == "coexistence_drop" and (k := telemetry(e["data_hex"])):
                coex_drop[e["direction"]].add(k)

    # ---- PDR / loss classification
    loss = defaultdict(list)
    complete = []
    for key, t0 in sorted(app_tx.items()):
        if key in app_rx:
            complete.append(key)
            continue
        if t0 > sim_end_us - TAIL_US:
            loss["tail_incomplete"].append(key)
        elif key not in br_tx:
            loss["tsch_uplink_or_br"].append(key)
        elif key not in ap_rx:
            loss["coexistence_tsch_uplink" if key in coex_drop["up"] else "halow_uplink"].append(key)
        elif key not in ap_tx:
            loss["ns3_echo"].append(key)
        elif key not in br_inj:
            loss["coexistence_tsch_downlink" if key in coex_drop["down"] else "halow_downlink"].append(key)
        else:
            loss["tsch_downlink"].append(key)
    counted = [k for k, t in app_tx.items() if t <= sim_end_us - TAIL_US]
    per_node = {}
    for n in sorted({k[0] for k in app_tx}):
        ks = [k for k in counted if k[0] == n]
        per_node[n] = {"tx": len(ks), "uplink_at_ap": sum(k in ap_rx for k in ks), "echo_rx": sum(k in app_rx for k in ks)}
        per_node[n]["echo_pdr"] = round(per_node[n]["echo_rx"] / len(ks), 4) if ks else None

    per_cluster = {}
    for c in sorted(set(cluster_of.values())):
        ks = [k for k in counted if cluster_of.get(k[0]) == c]
        per_cluster[c] = {"tx": len(ks), "uplink_at_ap": sum(k in ap_rx for k in ks),
                          "echo_rx": sum(k in app_rx for k in ks)}
    stas = json.loads((run / "ns3_stats.json").read_text()) if (run / "ns3_stats.json").exists() else None

    def seg(a, b):
        return dist([(b[k] - a[k]) / 1000 for k in a if k in b])

    rtt_sim = [(app_rx[k] - app_tx[k]) / 1000 for k in complete]

    def ms(a, b, k):
        return round((b[k] - a[k]) / 1000, 3) if k in a and k in b else None

    samples = [{"node": n, "seq": q, "cluster": cluster_of.get(n), "rtt_ms": ms(app_tx, app_rx, (n, q)),
                "tsch_uplink": ms(app_tx, br_tx, (n, q)), "halow_uplink": ms(br_tx, ap_rx, (n, q)),
                "ns3_echo": ms(ap_rx, ap_tx, (n, q)), "halow_downlink": ms(ap_tx, br_inj, (n, q)),
                "tsch_downlink": ms(br_inj, app_rx, (n, q))} for n, q in sorted(app_tx)]
    return {
        "run_dir": str(run),
        "params": params,
        "exit": (run / "exit.txt").read_text().strip() if (run / "exit.txt").exists() else None,
        "pdr": {
            "tx_counted": len(counted),
            "tail_excluded": len(loss["tail_incomplete"]),
            "uplink_at_ap": sum(k in ap_rx for k in counted),
            "uplink_pdr": round(sum(k in ap_rx for k in counted) / len(counted), 4) if counted else None,
            "echo_rx": sum(k in app_rx for k in counted),
            "echo_pdr": round(sum(k in app_rx for k in counted) / len(counted), 4) if counted else None,
            "per_node": per_node,
            "per_cluster": per_cluster,
        },
        "rtt_ms": {"sim_log": dist(rtt_sim), "app_reported": dist([app_rtt_ms[k] for k in complete])},
        "segments_ms": {
            "tsch_uplink(app_tx->br_slip)": seg(app_tx, br_tx),
            "bridge+halow_uplink(br_slip->ap_rx)": seg(br_tx, ap_rx),
            "ns3_echo(ap_rx->ap_tx)": seg(ap_rx, ap_tx),
            "halow_downlink+bridge(ap_tx->br_inject)": seg(ap_tx, br_inj),
            "tsch_downlink(br_inject->app_rx)": seg(br_inj, app_rx),
        },
        "losses": {k: [f"{n}:{s}" for n, s in v] for k, v in loss.items() if k != "tail_incomplete"},
        "clock": clock,
        "ns3": {"assoc_us": assoc_us, **{k: ns3_summary.get(k) for k in
                ("delivered", "injected", "captured", "sent", "sta_tx_drop", "ignored_rx")}},
        "bridge": {k: bridge_summary.get(k) for k in ("sent", "injected", "prefix_replies", "text_frames",
                                                       "deferred", "slip_overflow")},
        "broker": broker.get("stats", broker),
        "energy": energy(energest, (scen or {}).get("config", {}).get("energy_model", DEFAULT_ENERGY_MODEL)),
        "tsch_last": {n: tsch_state[n] for n in sorted(tsch_state)},
        "halow_stas": stas,
        "coexistence": broker.get("coexistence"),
        "ctrl_records": dict(sorted(ctrl_kinds.items())),
        "digests": digests(run),
        "_samples": samples,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--compare", type=Path, help="determinism: second run directory")
    ap.add_argument("--pretty", action="store_true")
    ap.add_argument("--samples", type=Path, help="write per-packet RTT/segment latencies (JSON) to this file")
    a = ap.parse_args()
    out = analyze(a.run_dir)
    samples = out.pop("_samples")
    if a.samples:
        a.samples.write_text(json.dumps({"run_dir": str(a.run_dir), "packets": samples}) + "\n")
    if a.compare:
        other = digests(a.compare)
        out["determinism"] = {"compared_with": str(a.compare),
                              "identical": {k: v is not None and v == other.get(k) for k, v in out["digests"].items()},
                              "other_digests": other}
        out["determinism"]["all_identical"] = all(out["determinism"]["identical"].values())
    print(json.dumps(out, indent=2 if a.pretty else None, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
