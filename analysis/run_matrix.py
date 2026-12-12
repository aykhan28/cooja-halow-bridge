#!/usr/bin/env python3
"""Experiment matrix runner (Phase 3B/3C): every YAML scenario x every seed, sequentially, into one summary CSV.

    analysis/run_matrix.py configs/default.yaml configs/coexistence.yaml --seeds 1 2 3 \
        [--duration-s 60] [--out logs/matrix-<ts>] [--csv analysis/results_matrix.csv] [--ns3 real|fake]
        [--set section.key=value ...] [--skip-existing] [--port 5600]

For each (config, seed) the runner calls scripts/run_lockstep.sh into <out>/<config-stem>-s<seed>/ (console output
goes to <run_dir>.out, never to the terminal), then analysis/analyze_lockstep.py with --samples, writing
<run_dir>/analysis.json and <run_dir>/samples.json. Every run builds its firmware from its own copy of the Contiki
apps (<run_dir>/firmware, Phase 3C), so runs never share a generated header; they are sequential only to keep
wall-clock measurements comparable. The summary CSV has one row per run; analysis/plot_results.py turns it into
figures. Only short JSON progress lines are printed.

Phase 3C columns: the closed-loop switches of the scenario, mean latencies (the HaLow segments are where RAW phase
alignment acts), the coexistence model's overlapping TSCH frames, the number of hopping-sequence switches the
border router reported, and the mean time senders held packets for phase alignment.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "bin" / "python") if (ROOT / ".venv" / "bin" / "python").exists() else sys.executable

COLUMNS = ["config", "seed", "sim_s", "ok", "wall_s", "nodes", "border_routers", "stas", "ctrl", "coexistence",
           "tx_counted", "uplink_pdr", "echo_pdr", "rtt_median_ms", "rtt_p95_ms",
           "tsch_uplink_median_ms", "halow_uplink_median_ms", "ns3_echo_median_ms", "halow_downlink_median_ms",
           "tsch_downlink_median_ms", "radio_duty_cycle_mean", "radio_energy_mj_mean", "drift_ms",
           "drop_interference", "blacklisted", "ctrl_received", "losses",
           "cooja_ctrl", "tsch_blacklist", "cross_layer_sync", "rtt_mean_ms", "tsch_uplink_mean_ms",
           "halow_uplink_mean_ms", "halow_downlink_mean_ms", "tsch_downlink_mean_ms", "coex_checked",
           "coex_overlap", "hop_switches", "sync_held", "sync_hold_mean_ms", "run_dir"]

SEGMENT_KEYS = {
    "tsch_uplink": "tsch_uplink(app_tx->br_slip)",
    "halow_uplink": "bridge+halow_uplink(br_slip->ap_rx)",
    "ns3_echo": "ns3_echo(ap_rx->ap_tx)",
    "halow_downlink": "halow_downlink+bridge(ap_tx->br_inject)",
    "tsch_downlink": "tsch_downlink(br_inject->app_rx)",
}


def _get(d: dict | None, *path, default=None):
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return default
        d = d[p]
    return d


def summarize(config: Path, seed: int, run_dir: Path, ok: bool, wall_s: float, a: dict | None) -> dict:
    gen = json.loads((run_dir / "generate.json").read_text()) if (run_dir / "generate.json").exists() else {}
    exit_txt = run_dir / "exit.txt"
    if exit_txt.exists():   # wall time measured by run_lockstep.sh (also available for --skip-existing runs)
        for tok in exit_txt.read_text().split():
            if tok.startswith("wall_s="):
                wall_s = float(tok.split("=", 1)[1])
    row = {"config": config.stem, "seed": seed, "sim_s": gen.get("sim_s"), "ok": int(ok), "wall_s": round(wall_s, 1),
           "nodes": gen.get("nodes"), "border_routers": gen.get("border_routers"), "stas": gen.get("stas"),
           "ctrl": int(bool(gen.get("ctrl"))), "coexistence": int(bool(gen.get("coexistence"))),
           "cooja_ctrl": int(bool(gen.get("cooja_ctrl"))), "tsch_blacklist": int(bool(gen.get("tsch_blacklist"))),
           "cross_layer_sync": int(bool(gen.get("cross_layer_sync"))),
           "run_dir": str(run_dir.relative_to(ROOT) if run_dir.is_relative_to(ROOT) else run_dir)}
    if a:
        nodes = _get(a, "energy", "nodes", default={}) or {}
        duty = [v["radio_duty_cycle"] for v in nodes.values() if v.get("radio_duty_cycle") is not None]
        en = [v["radio_energy_mj"] for v in nodes.values() if v.get("radio_energy_mj") is not None]
        row.update({
            "tx_counted": _get(a, "pdr", "tx_counted"), "uplink_pdr": _get(a, "pdr", "uplink_pdr"),
            "echo_pdr": _get(a, "pdr", "echo_pdr"), "rtt_median_ms": _get(a, "rtt_ms", "sim_log", "median"),
            "rtt_p95_ms": _get(a, "rtt_ms", "sim_log", "p95"),
            "radio_duty_cycle_mean": round(sum(duty) / len(duty), 6) if duty else None,
            "radio_energy_mj_mean": round(sum(en) / len(en), 3) if en else None,
            "drift_ms": _get(a, "clock", "drift_ms"),
            "drop_interference": _get(a, "broker", "drop_interference", default=0),
            "ctrl_received": _get(a, "broker", "ctrl_received", default=0),
            "blacklisted": " ".join(map(str, _get(a, "coexistence", "blacklisted", default=[]) or [])),
            "losses": " ".join(f"{k}={len(v)}" for k, v in sorted((a.get("losses") or {}).items()) if v),
        })
        for short, long in SEGMENT_KEYS.items():
            row[f"{short}_median_ms"] = _get(a, "segments_ms", long, "median")
            if short != "ns3_echo":
                row[f"{short}_mean_ms"] = _get(a, "segments_ms", long, "mean")
        row["rtt_mean_ms"] = _get(a, "rtt_ms", "sim_log", "mean")
        per_ch = _get(a, "coexistence", "per_channel", default={}) or {}
        if per_ch:
            row["coex_checked"] = sum(v.get("frames", 0) for v in per_ch.values())
            row["coex_overlap"] = sum(v.get("overlap", 0) for v in per_ch.values())
        applied = _get(a, "coexistence", "applied")
        if applied is not None:
            row["hop_switches"] = sum(1 for e in applied if e.get("version"))
    row.update(sync_holds(run_dir))
    return row


def sync_holds(run_dir: Path) -> dict:
    """Packets held for RAW phase alignment (APP SYNC lines of the Cooja log) and their mean hold time."""
    log = run_dir / "cooja_events.log"
    holds = []
    if log.exists():
        with open(log, errors="replace") as f:
            for line in f:
                if " SYNC seq=" in line and "hold_ms=" in line:
                    holds.append(int(line.rsplit("hold_ms=", 1)[1].split()[0]))
    return {"sync_held": len(holds), "sync_hold_mean_ms": round(sum(holds) / len(holds), 1) if holds else None}


def run_one(config: Path, seed: int, run_dir: Path, args) -> dict:
    env = {**os.environ, "CONFIG": str(config), "SEED": str(seed), "NS3": args.ns3, "PORT": str(args.port)}
    if args.set:
        env["SET"] = " ".join(args.set)
    cmd = [str(ROOT / "scripts" / "run_lockstep.sh")]
    cmd.append(str(args.duration_s) if args.duration_s else "")   # run_lockstep.sh: [sim_s] [run_dir], positional
    cmd.append(str(run_dir))
    t0 = time.monotonic()
    with open(f"{run_dir}.out", "w") as f:
        rc = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT).returncode
    wall = time.monotonic() - t0
    analysis = None
    if (run_dir / "broker.log").exists() and (run_dir / "cooja_events.log").exists():
        with open(run_dir / "analysis.json", "w") as f:
            arc = subprocess.run([PY, str(ROOT / "analysis" / "analyze_lockstep.py"), str(run_dir),
                                  "--samples", str(run_dir / "samples.json")], stdout=f,
                                 stderr=subprocess.DEVNULL).returncode
        if arc == 0:
            analysis = json.loads((run_dir / "analysis.json").read_text())
    return summarize(config, seed, run_dir, rc == 0, wall, analysis)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("configs", nargs="+", type=Path)
    ap.add_argument("--seeds", nargs="+", type=int, default=[1])
    ap.add_argument("--duration-s", type=int, help="override simulation.duration_s")
    ap.add_argument("--out", type=Path, default=ROOT / "logs" / f"matrix-{time.strftime('%Y%m%d-%H%M%S')}")
    ap.add_argument("--csv", type=Path, help="summary CSV (default: <out>/summary.csv)")
    ap.add_argument("--ns3", choices=["real", "fake"], default="real")
    ap.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                    help="extra scenario override applied to every run (no spaces)")
    ap.add_argument("--port", type=int, default=5600)
    ap.add_argument("--skip-existing", action="store_true", help="reuse runs whose analysis.json exists")
    a = ap.parse_args(argv)
    for c in a.configs:
        if not c.exists():
            ap.error(f"config not found: {c}")
    if any(" " in s for s in a.set):
        ap.error("--set values must not contain spaces")
    a.out.mkdir(parents=True, exist_ok=True)
    out_csv = a.csv or a.out / "summary.csv"
    rows = []
    for config in a.configs:
        for seed in a.seeds:
            run_dir = (a.out / f"{config.stem}-s{seed}").resolve()
            if a.skip_existing and (run_dir / "analysis.json").exists():
                an = json.loads((run_dir / "analysis.json").read_text())
                row = summarize(config.resolve(), seed, run_dir, True, 0.0, an)
            else:
                row = run_one(config.resolve(), seed, run_dir, a)
            rows.append(row)
            print(json.dumps({k: row.get(k) for k in ("config", "seed", "ok", "wall_s", "echo_pdr", "rtt_median_ms",
                                                      "drop_interference")}), flush=True)
            with open(out_csv, "w", newline="") as f:   # rewritten after every run: partial matrices survive
                w = csv.DictWriter(f, fieldnames=COLUMNS)
                w.writeheader()
                w.writerows(rows)
    print(json.dumps({"csv": str(out_csv), "runs": len(rows), "ok": sum(r["ok"] for r in rows)}))
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
