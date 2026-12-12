#!/usr/bin/env python3
"""Publication matrix (Phase 4B): multi-seed ablation, node scalability and traffic-load sweep, run in parallel.

    analysis/run_publication_matrix.py [--experiments A B C] [--workers 4] [--out logs/pub]
        [--duration-s 120] [--port 5700] [--keep-raw] [--dry-run]

Experiments (each run: 120 s of virtual time, real ns-3 802.11ah, closed loop in Cooja):
  A  ablation     closed_loop_{baseline,blacklist,sync,combined}.yaml          seeds 1..10
  B  scalability  scale_{10,25,50}_{baseline,combined}.yaml                     seeds 1..5
  C  traffic      closed_loop_{baseline,combined}.yaml x traffic_interval_s in {2,5,10,20}, seeds 1..5
                  (interval 2 s is the configs' own value: those runs are shared with experiment A)

Every run builds its firmware in its own <run_dir>/firmware (Phase 3C), so runs are independent and are executed by a
pool of --workers threads, each owning one broker TCP port. A run is driven by analysis/run_matrix.run_one (same
summary columns as analysis/run_matrix.py) plus per-run Energest radio columns (TX / listen ratio, border router vs.
TSCH senders). After a successful run only the compact artefacts are kept (analysis.json, samples.json,
generate.json, params.txt, exit.txt, ns3_stats.json, scenario.json, sync_holds.json and energest.log, the APP
ENERGEST lines of the Cooja log); firmware, Cooja/ns-3 logs, traces and pcaps are deleted unless --keep-raw is given. Failed runs keep
everything for debugging. Runs whose analysis.json already exists are reused, so the matrix can be resumed.

Output: <out>/runs.csv (one row per run, rewritten after every run). analysis/pub_stats.py aggregates it into
analysis/pub_*.csv and analysis/plot_publication.py draws docs/figures/pub_*.{pdf,png}. Only short JSON progress
lines are printed.
"""
from __future__ import annotations

import argparse
import csv
import json
import queue
import shutil
import sys
import threading
import time
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_matrix  # noqa: E402

ROOT = run_matrix.ROOT
CONFIGS = ROOT / "configs"

ABLATION = {"Baseline": "closed_loop_baseline", "Blacklisting": "closed_loop_blacklist",
            "PhaseAlign": "closed_loop_sync", "Combined": "closed_loop_combined"}
SCALE_N = (10, 25, 50)
INTERVALS_S = (2, 5, 10, 20)
BASE_INTERVAL_S = 2           # traffic_interval_s of the closed_loop_*.yaml configs
KEEP = {"analysis.json", "samples.json", "generate.json", "params.txt", "exit.txt", "ns3_stats.json",
        "scenario.json", "energest.log", "sync_holds.json", "coexistence.json", "phase_align.json"}

# loss classes of analysis/analyze_lockstep.py (where along the round trip a counted packet was lost)
LOSS_CLASSES = ["tsch_uplink_or_br", "coexistence_tsch_uplink", "halow_uplink", "ns3_echo",
                "coexistence_tsch_downlink", "halow_downlink", "tsch_downlink"]
EXTRA_COLUMNS = ["experiment", "condition", "n_nodes", "traffic_interval_s", "tx_ratio_mean", "listen_ratio_mean",
                 "duty_sender_mean", "tx_ratio_sender_mean", "listen_ratio_sender_mean",
                 "duty_steady_mean", "tx_steady_mean", "listen_steady_mean"] + \
                [f"loss_{c}" for c in LOSS_CLASSES]
COLUMNS = EXTRA_COLUMNS + [c for c in run_matrix.COLUMNS if c not in EXTRA_COLUMNS]


def jobs_for(experiments: list[str], seeds_a: int, seeds_bc: int) -> list[dict]:
    """Job list; a job is shared between experiments when it is the same (config, overrides, seed) run."""
    jobs: dict[str, dict] = {}

    def add(exp: str, cond: str, config: str, seed: int, n: int | None, interval: float, sets: list[str]):
        rid = f"{config}-s{seed}" + "".join("-" + s.split(".", 1)[1].replace("=", "") for s in sets)
        j = jobs.setdefault(rid, {"rid": rid, "config": CONFIGS / f"{config}.yaml", "seed": seed, "set": sets,
                                  "tags": []})
        j["tags"].append({"experiment": exp, "condition": cond, "n_nodes": n, "traffic_interval_s": interval})

    if "A" in experiments:
        for cond, cfg in ABLATION.items():
            for s in range(1, seeds_a + 1):
                add("A", cond, cfg, s, 6, BASE_INTERVAL_S, [])
    if "B" in experiments:
        for n in SCALE_N:
            for cond in ("Baseline", "Combined"):
                for s in range(1, seeds_bc + 1):
                    add("B", cond, f"scale_{n}_{cond.lower()}", s, n, 10, [])
    if "C" in experiments:
        for iv in INTERVALS_S:
            for cond in ("Baseline", "Combined"):
                for s in range(1, seeds_bc + 1):
                    sets = [] if iv == BASE_INTERVAL_S else [f"tsch_network.traffic_interval_s={iv}"]
                    add("C", cond, ABLATION[cond], s, 6, iv, sets)
    return list(jobs.values())


def energy_columns(a: dict | None, run_dir: Path) -> dict:
    """Energest radio breakdown: mean TX / listen ratio over all motes that report Energest (the TSCH senders; the
    border routers print no APP ENERGEST lines, so the sender columns equal the all-mote columns today)."""
    nodes = ((a or {}).get("energy") or {}).get("nodes") or {}
    try:
        scen = json.loads((run_dir / "scenario.json").read_text())
        brs = {str(m["id"]) for m in scen.get("motes", []) if m.get("role") == "br"}
    except (OSError, KeyError, ValueError, TypeError):
        brs = {"1"}

    def mean(keys, field):
        vals = [nodes[k][field] for k in keys if nodes[k].get(field) is not None]
        return round(sum(vals) / len(vals), 6) if vals else None

    allk = list(nodes)
    snd = [k for k in allk if k not in brs]
    return {"tx_ratio_mean": mean(allk, "tx_ratio"), "listen_ratio_mean": mean(allk, "listen_ratio"),
            "duty_sender_mean": mean(snd, "radio_duty_cycle"),
            "tx_ratio_sender_mean": mean(snd, "tx_ratio"), "listen_ratio_sender_mean": mean(snd, "listen_ratio")}


STEADY_WINDOW_MS = 60_000


def steady_energest(run_dir: Path) -> dict:
    """Radio duty cycle in the last STEADY_WINDOW_MS of the run (difference of the cumulative APP ENERGEST counters).
    The whole-run ratio includes the association phase, in which a node keeps its radio on while it scans for
    enhanced beacons; this window shows the duty cycle of the associated network alone."""
    path = run_dir / "energest.log" if (run_dir / "energest.log").exists() else run_dir / "cooja_events.log"
    per: dict[str, list[dict]] = {}
    if path.exists():
        with open(path, errors="replace") as f:
            for line in f:
                if "] ENERGEST t_ms=" not in line:
                    continue
                node = line.split(" id=", 1)[1].split()[0]
                kv = dict(tok.split("=", 1) for tok in line.split("] ENERGEST ", 1)[1].split() if "=" in tok)
                per.setdefault(node, []).append({k: int(kv[k]) for k in ("t_ms", "tx", "listen", "total")})
    ratios = {"duty": [], "tx": [], "listen": []}
    for samples in per.values():
        samples.sort(key=lambda x: x["t_ms"])
        end = samples[-1]
        start = next((x for x in samples if x["t_ms"] >= end["t_ms"] - STEADY_WINDOW_MS), None)
        if start is None or end["total"] <= start["total"]:
            continue
        dt = end["total"] - start["total"]
        tx, li = (end["tx"] - start["tx"]) / dt, (end["listen"] - start["listen"]) / dt
        ratios["duty"].append(tx + li)
        ratios["tx"].append(tx)
        ratios["listen"].append(li)
    return {f"{k}_steady_mean": round(sum(v) / len(v), 6) if v else None for k, v in ratios.items()}


def loss_columns(a: dict | None) -> dict:
    losses = (a or {}).get("losses") or {}
    return {f"loss_{c}": len(losses.get(c) or []) if a else None for c in LOSS_CLASSES}


def compact(run_dir: Path) -> None:
    """Keep the summary artefacts and the Energest lines, delete the large raw outputs of a successful run."""
    log = run_dir / "cooja_events.log"
    if log.exists():
        (run_dir / "sync_holds.json").write_text(json.dumps(run_matrix.sync_holds(run_dir)))
        with open(log, errors="replace") as f, open(run_dir / "energest.log", "w") as out:
            out.writelines(line for line in f if "ENERGEST" in line)
    for p in run_dir.iterdir():
        if p.name in KEEP:
            continue
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    out_file = Path(f"{run_dir}.out")
    if out_file.exists():
        out_file.unlink()


def execute(job: dict, out: Path, ports: "queue.Queue[int]", a: Namespace) -> list[dict]:
    run_dir = (out / job["rid"]).resolve()
    if (run_dir / "analysis.json").exists():
        an = json.loads((run_dir / "analysis.json").read_text())
        row = run_matrix.summarize(job["config"], job["seed"], run_dir, True, 0.0, an)
        if (run_dir / "sync_holds.json").exists():   # compacted run: the Cooja log is gone
            row.update(json.loads((run_dir / "sync_holds.json").read_text()))
    else:
        port = ports.get()
        try:
            args = Namespace(ns3="real", port=port, set=job["set"], duration_s=a.duration_s)
            run_dir.mkdir(parents=True, exist_ok=True)
            row = run_matrix.run_one(job["config"], job["seed"], run_dir, args)
        finally:
            ports.put(port)
        an = json.loads((run_dir / "analysis.json").read_text()) if row["ok"] and (run_dir / "analysis.json").exists() else None
        if an is None:
            row["ok"] = 0
        elif not a.keep_raw:
            compact(run_dir)
    row.update(energy_columns(an, run_dir))
    row.update(loss_columns(an))
    row.update(steady_energest(run_dir))
    rows = []
    for tag in job["tags"]:
        r = dict(row)
        r.update(tag)
        rows.append(r)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--experiments", nargs="+", default=["A", "B", "C"], choices=["A", "B", "C"])
    ap.add_argument("--seeds-a", type=int, default=10)
    ap.add_argument("--seeds-bc", type=int, default=5)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--duration-s", type=int, default=120)
    ap.add_argument("--out", type=Path, default=ROOT / "logs" / "pub")
    ap.add_argument("--port", type=int, default=5700, help="first broker port; worker k uses port + k")
    ap.add_argument("--keep-raw", action="store_true", help="do not delete raw logs/traces of successful runs")
    ap.add_argument("--dry-run", action="store_true", help="print the job list and exit")
    a = ap.parse_args(argv)
    jobs = jobs_for(a.experiments, a.seeds_a, a.seeds_bc)
    # largest topologies first: the long runs start early and the pool drains evenly
    jobs.sort(key=lambda j: -max(t["n_nodes"] or 0 for t in j["tags"]))
    if a.dry_run:
        for j in jobs:
            print(json.dumps({"rid": j["rid"], "tags": [t["experiment"] + ":" + t["condition"] for t in j["tags"]]}))
        print(json.dumps({"jobs": len(jobs)}))
        return 0
    a.out.mkdir(parents=True, exist_ok=True)
    out_csv = a.out / "runs.csv"
    ports: queue.Queue[int] = queue.Queue()
    for k in range(a.workers):
        ports.put(a.port + k)
    rows: list[dict] = []
    lock = threading.Lock()
    t_start = time.monotonic()
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        futs = {pool.submit(execute, j, a.out, ports, a): j for j in jobs}
        for fut in as_completed(futs):
            j = futs[fut]
            try:
                new = fut.result()
            except Exception as e:   # noqa: BLE001 - keep the matrix going, report the failed run
                print(json.dumps({"rid": j["rid"], "error": str(e)[:200]}), flush=True)
                continue
            with lock:
                rows.extend(new)
                rows.sort(key=lambda r: (r["experiment"], r["condition"], r["n_nodes"] or 0,
                                         float(r["traffic_interval_s"]), r["seed"]))
                with open(out_csv, "w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(rows)
                done = len({r["run_dir"] for r in rows})
                r = new[0]
                print(json.dumps({"done": f"{done}/{len(jobs)}", "rid": j["rid"], "ok": r["ok"], "wall_s": r["wall_s"],
                                  "echo_pdr": r.get("echo_pdr"), "rtt_p95_ms": r.get("rtt_p95_ms"),
                                  "elapsed_min": round((time.monotonic() - t_start) / 60, 1)}), flush=True)
    ok = sum(1 for r in {r["run_dir"]: r for r in rows}.values() if r["ok"])
    print(json.dumps({"csv": str(out_csv), "runs": len(jobs), "ok": ok}))
    return 0 if ok == len(jobs) else 1


if __name__ == "__main__":
    sys.exit(main())
