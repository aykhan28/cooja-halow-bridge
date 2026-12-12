#!/usr/bin/env python3
"""Phase 1B MVP run analysis: PDR, RTT, segment delays, clock drift.

    .venv/bin/python analysis/analyze_mvp.py [--run-dir logs/run-YYYYMMDD-HHMMSS] [--pretty]

Inputs (run directory, default: latest logs/run-*):
  cooja/COOJA.testlog   "COOJA t_us=<sim us> [wall_ms=<host ms>] id=<n> ... APP TX seq=.. / APP RX echo seq=.. rtt_ms=.."
  ns3.log               "NS3 t=<sim s> wall_us=<host us> EVENT k=v ..."
  mvp.pcap              host tun0 + tap-ns3 (pcapng), read with tshark
  ns3-ap-1-0.pcap       802.11ah AP PHY pcap (over-the-air evidence)

Clock drift:
  * Cooja: if wall_ms is present on log lines, measured DIRECTLY: offset(t) = (sim - sim0) - (wall - wall0).
    Continuous slope (regression) and stalls (steps between consecutive lines where wall advances without sim
    advancing, > --stall-ms) are reported separately. Without wall_ms (older runs), packet TX sim time is
    compared against tun0 arrival time; this method also includes TSCH delay (method=pcap_proxy).
  * ns-3: offset = (wall_us - wall_us0) - (sim_t - sim_t0); ~0 expected for RealtimeSimulatorImpl.
All offsets are relative to the first sample (starting at 0); absolute start difference is not reported separately.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAGIC = b"HLW1"
ECHO_PORT = "9000"

RE_COOJA = re.compile(r"COOJA t_us=(\d+)(?: wall_ms=(\d+))? id=(\d+) (.*)$")
RE_TX = re.compile(r"APP\s*\]\s*TX seq=(\d+) dst=(\S+) t_ms=(\d+) asn=(\d+)")
RE_RX = re.compile(r"APP\s*\]\s*RX echo seq=(\d+) from=(\S+) rtt_ms=(\d+)")
RE_NS3 = re.compile(r"^NS3 t=([0-9.]+) wall_us=(\d+) (\S+)(.*)$")


# ----------------------------------------------------------------------------- helpers
def percentile(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p / 100.0
    f, c = math.floor(k), math.ceil(k)
    return float(s[f]) if f == c else s[f] * (c - k) + s[c] * (k - f)


def stats(vals, nd=2):
    if not vals:
        return None
    return {"n": len(vals), "min": round(min(vals), nd), "avg": round(sum(vals) / len(vals), nd),
            "p95": round(percentile(vals, 95), nd), "max": round(max(vals), nd)}


def slope(xs, ys):
    """Least-squares slope (dy/dx)."""
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else None


def decode_payload(hex_str):
    """24-byte telemetry (big-endian): magic node len seq tx_us asn -> (node, seq)."""
    if not hex_str:
        return None
    raw = bytes.fromhex(hex_str.replace(":", ""))
    if len(raw) < 12 or raw[:4] != MAGIC:
        return None
    return int.from_bytes(raw[4:6], "big"), int.from_bytes(raw[8:12], "big")


def tshark_fields(pcap, fields, display_filter=None):
    cmd = ["tshark", "-r", str(pcap), "-T", "fields", "-E", "separator=\t", "-E", "occurrence=f"]
    if display_filter:
        cmd += ["-Y", display_filter]
    for f in fields:
        cmd += ["-e", f]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        parts = line.split("\t")
        parts += [""] * (len(fields) - len(parts))
        yield dict(zip(fields, parts))


# ----------------------------------------------------------------------------- parsers
def parse_cooja(path):
    tx, rx = {}, defaultdict(list)
    clock = []  # (sim_us, wall_ms) — lines that include wall_ms
    for line in path.open(encoding="utf-8", errors="replace"):
        m = RE_COOJA.search(line)
        if not m:
            continue
        sim_us, wall_ms, node, rest = int(m[1]), m[2], int(m[3]), m[4]
        if wall_ms:
            clock.append((sim_us, int(wall_ms)))
        if (t := RE_TX.search(rest)):
            tx[(node, int(t[1]))] = {"sim_us": sim_us, "wall_ms": int(wall_ms) if wall_ms else None}
        elif (r := RE_RX.search(rest)):
            rx[(node, int(r[1]))].append({"sim_us": sim_us, "rtt_ms": int(r[3])})
    return tx, rx, clock


def parse_ns3(path):
    ev = defaultdict(list)
    clock = []
    for line in path.open(encoding="utf-8", errors="replace"):
        m = RE_NS3.match(line.strip())
        if not m:
            continue
        sim_t, wall_us, name = float(m[1]), int(m[2]), m[3]
        kv = dict(re.findall(r"(\w+)=(\S+)", m[4]))
        clock.append((sim_t, wall_us))
        ev[name].append({"sim_t": sim_t, "wall_us": wall_us, **kv})
    return ev, clock


def parse_host_pcap(pcap):
    """(node, seq) -> {"tun0_up": t, "tap-ns3_up": t, "tap-ns3_dn": t, "tun0_dn": t} (first seen)."""
    pkts = defaultdict(dict)
    fields = ["frame.time_epoch", "frame.interface_name", "udp.srcport", "udp.dstport", "data.data"]
    for r in tshark_fields(pcap, fields, f"udp.port == {ECHO_PORT}"):
        key = decode_payload(r["data.data"])
        if not key:
            continue
        d = "up" if r["udp.dstport"] == ECHO_PORT else "dn"
        pkts[key].setdefault(f"{r['frame.interface_name']}_{d}", float(r["frame.time_epoch"]))
    return pkts


def parse_halow_pcap(pcap):
    """802.11ah PHY pcap: unique and retried UDP frames, by direction."""
    out = {"up": set(), "dn": set(), "up_frames": 0, "dn_frames": 0, "retries": 0}
    fields = ["wlan.fc.retry", "udp.srcport", "udp.dstport", "data.data"]
    for r in tshark_fields(pcap, fields, f"udp.port == {ECHO_PORT}"):
        key = decode_payload(r["data.data"])
        d = "up" if r["udp.dstport"] == ECHO_PORT else "dn"
        out[f"{d}_frames"] += 1
        out["retries"] += r["wlan.fc.retry"] in ("1", "True")
        if key:
            out[d].add(key)
    return out


# ----------------------------------------------------------------------------- clock drift
def cooja_drift_direct(clock, stall_ms):
    """offset = (sim - sim0) - (wall - wall0), ms. Negative: Cooja lags behind wall clock."""
    sim0, wall0 = clock[0]
    xs, ys, stalls = [], [], []
    prev = None
    for sim_us, wall_ms in clock:
        xs.append((wall_ms - wall0) / 1000.0)
        ys.append((sim_us - sim0) / 1000.0 - (wall_ms - wall0))
        if prev:
            lag = (wall_ms - prev[1]) - (sim_us - prev[0]) / 1000.0
            if lag > stall_ms:
                stalls.append({"at_wall_s": round(xs[-1], 2), "lag_ms": round(lag, 1)})
        prev = (sim_us, wall_ms)
    stall_total = sum(s["lag_ms"] for s in stalls)
    span = xs[-1] - xs[0] if len(xs) > 1 else 0
    return {
        "method": "direct_wall_ms",
        "samples": len(xs),
        "span_s": round(span, 2),
        "final_offset_ms": round(ys[-1], 1),
        "slope_ms_per_s": round(slope(xs, ys), 3) if span else None,
        # continuous drift remaining after removing stalls
        "slope_excl_stalls_ms_per_s": round((ys[-1] + stall_total) / span, 3) if span else None,
        "stalls": stalls,
        "stall_total_ms": round(stall_total, 1),
    }


def cooja_drift_pcap_proxy(tx, host):
    pts = sorted((v["sim_us"], host[k]["tun0_up"]) for k, v in tx.items() if "tun0_up" in host.get(k, {}))
    if len(pts) < 2:
        return None
    sim0, h0 = pts[0]
    xs = [h - h0 for _, h in pts]
    ys = [(s - sim0) / 1000.0 - (h - h0) * 1000.0 for s, h in pts]
    return {"method": "pcap_proxy (includes TSCH delay)", "samples": len(xs),
            "span_s": round(xs[-1], 2), "final_offset_ms": round(ys[-1], 1),
            "slope_ms_per_s": round(slope(xs, ys), 3)}


def ns3_drift(clock):
    sim0, wall0 = clock[0]
    xs = [s - sim0 for s, _ in clock]
    ys = [(w - wall0) / 1000.0 - (s - sim0) * 1000.0 for s, w in clock]
    return {"samples": len(xs), "span_s": round(xs[-1], 2), "max_abs_offset_ms": round(max(map(abs, ys)), 3),
            "slope_ms_per_s": round(slope(xs, ys), 4) if len(xs) > 1 else None}


# ----------------------------------------------------------------------------- main flow
def latest_run():
    runs = sorted(p for p in (ROOT / "logs").glob("run-2*") if p.is_dir())
    if not runs:
        sys.exit("no logs/run-* found")
    return runs[-1]


def analyze(run, stall_ms):
    tx, rx, cclock = parse_cooja(run / "cooja" / "COOJA.testlog")
    ev, nclock = parse_ns3(run / "ns3.log")
    host = parse_host_pcap(run / "mvp.pcap")
    air = parse_halow_pcap(run / "ns3-ap-1-0.pcap")

    ap_rx = {(int(e["node"]), int(e["seq"])) for e in ev["ECHO_RX"]}
    ap_tx = {(int(e["node"]), int(e["seq"])) for e in ev["ECHO_TX"]}
    echo = {k for k in rx if k in tx}
    sent = set(tx)

    per_node = []
    for n in sorted({k[0] for k in sent}):
        ks = {k for k in sent if k[0] == n}
        per_node.append({"node": n, "sent": len(ks), "ap_rx": len(ks & ap_rx), "echo_rx": len(ks & echo),
                         "dup_echo": sum(len(rx[k]) - 1 for k in ks & echo)})

    # loss location: last point where the packet was observed
    hops_up = ["tun0_up", "tap-ns3_up"]
    losses = defaultdict(list)
    for k in sorted(sent):
        h = host.get(k, {})
        if k in echo:
            continue
        if "tun0_up" not in h:
            losses["tsch_uplink_or_br"].append(k)
        elif "tap-ns3_up" not in h:
            losses["host_forward_up"].append(k)
        elif k not in ap_rx:
            losses["halow_uplink" if k not in air["up"] else "ns3_ip_stack"].append(k)
        elif k not in ap_tx:
            losses["ns3_echo"].append(k)
        elif "tap-ns3_dn" not in h:
            losses["halow_downlink"].append(k)
        elif "tun0_dn" not in h:
            losses["host_forward_dn"].append(k)
        else:
            losses["tsch_downlink"].append(k)

    rtt = [rx[k][0]["rtt_ms"] for k in sorted(echo)]
    fwd = [(host[k]["tap-ns3_up"] - host[k]["tun0_up"]) * 1e3 for k in sent
           if all(x in host.get(k, {}) for x in hops_up)]
    halow = [(host[k]["tap-ns3_dn"] - host[k]["tap-ns3_up"]) * 1e3 for k in sent
             if all(x in host.get(k, {}) for x in ("tap-ns3_up", "tap-ns3_dn"))]

    cooja_wall = [c for c in cclock]
    drift_cooja = (cooja_drift_direct(cooja_wall, stall_ms) if len(cooja_wall) > 1
                   else cooja_drift_pcap_proxy(tx, host))
    start = ev["START"][0] if ev["START"] else {}
    assoc = ev["STA_ASSOC"][0] if ev["STA_ASSOC"] else {}

    n_sent, n_ap, n_echo = len(sent), len(sent & ap_rx), len(echo)
    halow_crossed = len(sent & air["up"])
    return {
        "run": str(run.relative_to(ROOT)),
        "verdict": (f"{halow_crossed}/{n_sent} TSCH UDP packets reached AP over 802.11ah RAW "
                    f"(AP ECHO_RX {n_ap}); {n_echo}/{n_sent} echoes returned to node"),
        "per_node": per_node,
        "totals": {"sent": n_sent, "ap_rx": n_ap, "echo_rx": n_echo,
                   "uplink_pdr": round(n_ap / n_sent, 4) if n_sent else None,
                   "e2e_pdr": round(n_echo / n_sent, 4) if n_sent else None},
        "rtt_ms": stats(rtt),
        "segment_delay_ms": {"host_fwd_tun0_to_tap": stats(fwd, 3), "halow_rtt_tap_to_tap": stats(halow)},
        "halow_air": {"unique_uplink": len(air["up"]), "unique_downlink": len(air["dn"]),
                      "uplink_frames": air["up_frames"], "downlink_frames": air["dn_frames"],
                      "retry_frames": air["retries"], "sta_assoc_s": float(assoc["sim_t"]) if assoc else None,
                      "bw": start.get("bw"), "raw_slot_us": int(start["raw_slot_us"]) if "raw_slot_us" in start else None},
        "losses": {k: [list(x) for x in v] for k, v in losses.items()},
        "clock_drift": {"cooja_vs_host": drift_cooja, "ns3_vs_host": ns3_drift(nclock) if nclock else None},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-dir", type=Path, help="default: latest logs/run-*")
    ap.add_argument("--stall-ms", type=float, default=200.0, help="stall threshold (ms)")
    ap.add_argument("--pretty", action="store_true")
    a = ap.parse_args(argv)
    run = (a.run_dir if a.run_dir else latest_run()).resolve()
    print(json.dumps(analyze(run, a.stall_ms), ensure_ascii=False, indent=2 if a.pretty else None))


if __name__ == "__main__":
    main()
