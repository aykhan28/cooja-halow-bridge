#!/usr/bin/env python3
"""Phase 2.5: lockstep window (Delta) sweep with multiple seeds.

Runs scripts/run_lockstep.sh (broker + Cooja + ns-3) for every (Delta, seed) pair with L = Delta,
analyzes each run with analysis/analyze_lockstep.py and writes a per-run CSV plus a Markdown summary.

    .venv/bin/python analysis/sweep_delta.py --deltas 0.5 1 2 5 --seeds 1 2 3 --sim-s 60

Speed-up is reported twice:
  total   virtual_s / wall time of the whole run (Gradle + JVM start-up, firmware check, ns-3 set-up, loop)
  loop    virtual_s / wall time of the lockstep loop only (first to last lockstep.csv row, wall_ns column)

Note: L = Delta changes the modelled serial-line/bridge delay, so RTT grows by about 2 * (L - 1 ms)
relative to the Delta = 1 ms baseline; the sweep therefore measures cost *and* model sensitivity.
"""
from __future__ import annotations

import argparse
import csv
import os
import statistics as st
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "analysis"))
from analyze_lockstep import RE_COOJA, analyze, kv, pct  # noqa: E402

FIELDS = ["delta_ms", "link_ms", "seed", "sim_s", "ok", "wall_total_s", "wall_loop_s", "speedup_total",
          "speedup_loop", "windows", "tx_counted", "uplink_at_ap", "uplink_pdr", "echo_rx", "echo_pdr",
          "rtt_median_ms", "rtt_p95_ms", "drift_ms", "max_abs_injection_offset_us", "late", "losses", "run_dir"]


def rtt_samples(run: Path) -> list[float]:
    """End-to-end RTTs (virtual ms) from application TX / echo RX lines in the Cooja event log."""
    tx, out = {}, []
    for line in (run / "cooja_events.log").read_text().splitlines():
        m = RE_COOJA.match(line)
        if not m:
            continue
        t, node, msg = int(m[1]), int(m[2]), m[3]
        if "] TX seq=" in msg:
            tx[(node, int(kv(msg)["seq"]))] = t
        elif "] RX echo seq=" in msg:
            k = (node, int(kv(msg)["seq"]))
            if k in tx:
                out.append((t - tx[k]) / 1000)
    return out


def loop_wall_s(run: Path) -> float | None:
    rows = (run / "lockstep.csv").read_text().splitlines()[1:]
    if len(rows) < 2:
        return None
    return (int(rows[-1].split(",")[2]) - int(rows[0].split(",")[2])) / 1e9


def run_one(delta_us: int, seed: int, sim_s: int, run_dir: Path, port: int, reuse: bool) -> float | None:
    wall_file = run_dir / "wall_total_s.txt"
    if reuse and wall_file.exists() and (run_dir / "exit.txt").exists():
        return float(wall_file.read_text())
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, DELTA_US=str(delta_us), LINK_US=str(delta_us), SEED=str(seed), PORT=str(port))
    t0 = time.monotonic()
    with open(str(run_dir) + ".out", "w") as log:
        rc = subprocess.run([str(ROOT / "scripts/run_lockstep.sh"), str(sim_s), str(run_dir)], env=env,
                            stdout=log, stderr=subprocess.STDOUT).returncode
    wall = time.monotonic() - t0
    if rc != 0:
        print(f"  run failed rc={rc}: {run_dir}", file=sys.stderr)
        return None
    wall_file.write_text(f"{wall:.3f}\n")
    return wall


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--deltas", type=float, nargs="+", default=[0.5, 1.0, 2.0, 5.0], help="window sizes in ms")
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--sim-s", type=int, default=60)
    ap.add_argument("--out-root", type=Path, default=ROOT / "logs/sweep")
    ap.add_argument("--csv", type=Path, default=ROOT / "analysis/results_delta_sweep.csv")
    ap.add_argument("--md", type=Path, default=ROOT / "analysis/results_delta_sweep.md")
    ap.add_argument("--port", type=int, default=5590)
    ap.add_argument("--reuse", action="store_true", help="skip runs that already completed")
    a = ap.parse_args()

    rows, pooled = [], {}
    for d_ms in a.deltas:
        d_us = round(d_ms * 1000)
        for seed in a.seeds:
            run_dir = (a.out_root / f"d{d_us}us-s{seed}").resolve()
            print(f"delta={d_ms} ms seed={seed} -> {run_dir}", flush=True)
            wall = run_one(d_us, seed, a.sim_s, run_dir, a.port, a.reuse)
            row = dict.fromkeys(FIELDS, "")
            row.update(delta_ms=d_ms, link_ms=d_ms, seed=seed, sim_s=a.sim_s, run_dir=str(run_dir.relative_to(ROOT)),
                       ok=wall is not None)
            if wall is not None:
                r = analyze(run_dir)
                rtts = rtt_samples(run_dir)
                pooled.setdefault(d_ms, {"rtt": [], "runs": []})
                pooled[d_ms]["rtt"] += rtts
                loop = loop_wall_s(run_dir)
                p, c = r["pdr"], r["clock"]
                row.update(
                    wall_total_s=round(wall, 2), wall_loop_s=round(loop, 2) if loop else "",
                    speedup_total=round(a.sim_s / wall, 3), speedup_loop=round(a.sim_s / loop, 3) if loop else "",
                    windows=c["windows"]["broker"], tx_counted=p["tx_counted"], uplink_at_ap=p["uplink_at_ap"],
                    uplink_pdr=p["uplink_pdr"], echo_rx=p["echo_rx"], echo_pdr=p["echo_pdr"],
                    rtt_median_ms=round(st.median(rtts), 3) if rtts else "",
                    rtt_p95_ms=round(pct(rtts, 95), 3) if rtts else "",
                    drift_ms=c["drift_ms"], max_abs_injection_offset_us=c["max_abs_injection_offset_us"],
                    late=r["broker"].get("late"),
                    losses=";".join(f"{k}={len(v)}" for k, v in sorted(r["losses"].items())))
                pooled[d_ms]["runs"].append(row)
            rows.append(row)
            print("  " + ", ".join(f"{k}={row[k]}" for k in ("ok", "wall_total_s", "speedup_loop", "uplink_pdr",
                                                              "echo_pdr", "rtt_median_ms", "drift_ms")), flush=True)

    a.csv.parent.mkdir(parents=True, exist_ok=True)
    with a.csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)

    lines = [f"# Delta sweep ({a.sim_s} s virtual, L = Delta, seeds {', '.join(map(str, a.seeds))})", "",
             "| Delta = L (ms) | Runs OK | Windows | Speed-up total (x) | Speed-up loop (x) | Uplink PDR | Echo PDR "
             "| RTT median (ms) | RTT p95 (ms) | Clock drift (ms) | Late deliveries |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for d_ms in a.deltas:
        runs = pooled.get(d_ms, {"runs": [], "rtt": []})
        rs, rtt = runs["runs"], runs["rtt"]
        if not rs:
            lines.append(f"| {d_ms:g} | 0/{len(a.seeds)} | | | | | | | | | |")
            continue
        tx = sum(r["tx_counted"] for r in rs)
        drift = {r["drift_ms"] for r in rs}
        lines.append(
            f"| {d_ms:g} | {len(rs)}/{len(a.seeds)} | {rs[0]['windows']} "
            f"| {st.mean(r['speedup_total'] for r in rs):.2f} | {st.mean(r['speedup_loop'] for r in rs):.2f} "
            f"| {sum(r['uplink_at_ap'] for r in rs)}/{tx} ({sum(r['uplink_at_ap'] for r in rs) / tx:.1%}) "
            f"| {sum(r['echo_rx'] for r in rs)}/{tx} ({sum(r['echo_rx'] for r in rs) / tx:.1%}) "
            f"| {st.median(rtt):.1f} | {pct(rtt, 95):.1f} "
            f"| {drift.pop() if len(drift) == 1 else sorted(map(str, drift))} | {sum(r['late'] or 0 for r in rs)} |")
    lines += ["", "PDR and RTT are pooled over seeds; speed-ups are seed means. Per-run values: "
              f"`{a.csv.relative_to(ROOT)}`.", ""]
    a.md.write_text("\n".join(lines))
    print("\n".join(lines))
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
