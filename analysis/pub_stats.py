#!/usr/bin/env python3
"""Aggregate the publication matrix (Phase 4B): mean, standard deviation and 95 % confidence interval per condition.

    analysis/pub_stats.py [logs/pub/runs.csv] [--out analysis] [--md docs/benchmark_results.md]

Input: runs.csv of analysis/run_publication_matrix.py (one row per run and experiment tag). Only successful runs
(ok = 1) are aggregated. Output (long format, one row per group and metric):
  analysis/pub_ablation.csv     experiment A, grouped by condition
  analysis/pub_scalability.csv  experiment B, grouped by (condition, n_nodes)
  analysis/pub_traffic.csv      experiment C, grouped by (condition, traffic_interval_s)
  analysis/pub_tests.csv        Welch's t-test of every condition against Baseline in the same group
Columns: group keys, metric, n, mean, sd, ci95_low, ci95_high (Student t interval of the mean over seeds).
With --md FILE, Markdown tables of the key metrics (mean +/- 95 % CI half-width) are written to FILE, for pasting
into docs/benchmark_results.md. No SciPy needed: the t quantiles and the t distribution are computed with the regularized incomplete beta function.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (column in runs.csv, metric name, scale factor) - ratios become percentages
METRICS = [
    ("uplink_pdr", "uplink_pdr_pct", 100), ("echo_pdr", "echo_pdr_pct", 100),
    ("rtt_median_ms", "rtt_median_ms", 1), ("rtt_p95_ms", "rtt_p95_ms", 1), ("rtt_mean_ms", "rtt_mean_ms", 1),
    ("tsch_uplink_median_ms", "tsch_uplink_median_ms", 1), ("halow_uplink_median_ms", "halow_uplink_median_ms", 1),
    ("halow_downlink_median_ms", "halow_downlink_median_ms", 1),
    ("tsch_downlink_median_ms", "tsch_downlink_median_ms", 1),
    ("tsch_uplink_mean_ms", "tsch_uplink_mean_ms", 1), ("halow_uplink_mean_ms", "halow_uplink_mean_ms", 1),
    ("halow_downlink_mean_ms", "halow_downlink_mean_ms", 1), ("tsch_downlink_mean_ms", "tsch_downlink_mean_ms", 1),
    ("drop_interference", "interference_drops", 1), ("loss_tsch_uplink_or_br", "loss_tsch_uplink", 1),
    ("loss_coexistence_tsch_uplink", "loss_interference_uplink", 1), ("loss_halow_uplink", "loss_halow_uplink", 1),
    ("loss_coexistence_tsch_downlink", "loss_interference_downlink", 1),
    ("loss_halow_downlink", "loss_halow_downlink", 1), ("loss_tsch_downlink", "loss_tsch_downlink", 1),
    ("tx_counted", "packets_sent", 1),
    ("radio_duty_cycle_mean", "radio_duty_cycle_pct", 100), ("tx_ratio_mean", "radio_tx_pct", 100),
    ("listen_ratio_mean", "radio_listen_pct", 100), ("radio_energy_mj_mean", "radio_energy_mj", 1),
    ("duty_steady_mean", "radio_duty_cycle_steady_pct", 100), ("tx_steady_mean", "radio_tx_steady_pct", 100),
    ("listen_steady_mean", "radio_listen_steady_pct", 100),
    ("sync_held", "sync_held_packets", 1), ("sync_hold_mean_ms", "sync_hold_mean_ms", 1), ("wall_s", "wall_s", 1),
]
CONDITION_ORDER = ["Baseline", "Blacklisting", "PhaseAlign", "Combined"]
EXPERIMENTS = {"A": ("ablation", ["condition"]), "B": ("scalability", ["condition", "n_nodes"]),
               "C": ("traffic", ["condition", "traffic_interval_s"])}


# --- Student t distribution without SciPy -----------------------------------------------------------------------

def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the regularized incomplete beta function (Numerical Recipes, modified Lentz)."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)), -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
            d = 1.0 + aa * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + aa / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < 1e-12:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_sf2(t: float, df: float) -> float:
    """Two-sided p-value P(|T| > |t|) of Student's t with df degrees of freedom."""
    return betainc(df / 2.0, 0.5, df / (df + t * t))


def t_quantile(p_two_sided: float, df: float) -> float:
    """t such that P(|T| > t) = p_two_sided (bisection)."""
    lo, hi = 0.0, 1000.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_sf2(mid, df) > p_two_sided:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# --- aggregation ------------------------------------------------------------------------------------------------

def describe(vals: list[float]) -> dict:
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "ci95_low": None, "ci95_high": None}
    m = sum(vals) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
    half = t_quantile(0.05, n - 1) * sd / math.sqrt(n) if n > 1 else 0.0
    r = lambda v: round(v, 4)  # noqa: E731
    return {"n": n, "mean": r(m), "sd": r(sd), "ci95_low": r(m - half), "ci95_high": r(m + half)}


def welch(a: list[float], b: list[float]) -> dict:
    if len(a) < 2 or len(b) < 2:
        return {"t": None, "df": None, "p_value": None}
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1) / len(a)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1) / len(b)
    if va + vb == 0:
        return {"t": None, "df": None, "p_value": None if ma == mb else 0.0}
    t = (mb - ma) / math.sqrt(va + vb)
    df = (va + vb) ** 2 / ((va ** 2 / (len(a) - 1) if va else 0) + (vb ** 2 / (len(b) - 1) if vb else 0))
    return {"t": round(t, 3), "df": round(df, 1), "p_value": float(f"{t_sf2(t, df):.3g}")}


def num(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def load(path: Path) -> list[dict]:
    with open(path) as f:
        return [r for r in csv.DictReader(f) if r.get("ok") == "1"]


def group_values(rows: list[dict], exp: str) -> dict[tuple, dict[str, list[float]]]:
    _, keys = EXPERIMENTS[exp]
    out: dict[tuple, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["experiment"] != exp:
            continue
        g = tuple(r[k] for k in keys)
        for col, name, scale in METRICS:
            v = num(r.get(col))
            if v is not None:
                out[g][name].append(v * scale)
    return out


def sort_key(g: tuple) -> tuple:
    c = CONDITION_ORDER.index(g[0]) if g[0] in CONDITION_ORDER else 99
    return tuple(float(x) for x in g[1:]) + (c,)


def aggregate(rows: list[dict], out_dir: Path) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {}
    tests = []
    for exp, (name, keys) in EXPERIMENTS.items():
        groups = group_values(rows, exp)
        if not groups:
            continue
        table = []
        for g in sorted(groups, key=sort_key):
            for _, metric, _ in METRICS:
                vals = groups[g].get(metric, [])
                if vals:
                    table.append({**dict(zip(keys, g)), "metric": metric, **describe(vals)})
            if g[0] != "Baseline":
                base = ("Baseline",) + g[1:]
                for _, metric, _ in METRICS:
                    a, b = groups.get(base, {}).get(metric, []), groups[g].get(metric, [])
                    if a and b:
                        tests.append({"experiment": exp, "condition": g[0],
                                      "context": " ".join(f"{k}={v}" for k, v in zip(keys[1:], g[1:])),
                                      "metric": metric, "baseline_mean": round(sum(a) / len(a), 4),
                                      "condition_mean": round(sum(b) / len(b), 4), **welch(a, b)})
        tables[name] = table
        with open(out_dir / f"pub_{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys + ["metric", "n", "mean", "sd", "ci95_low", "ci95_high"])
            w.writeheader()
            w.writerows(table)
    if tests:
        with open(out_dir / "pub_tests.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(tests[0]))
            w.writeheader()
            w.writerows(tests)
    tables["tests"] = tests
    return tables


MD_METRICS = {
    "ablation": ["uplink_pdr_pct", "echo_pdr_pct", "rtt_median_ms", "rtt_p95_ms", "tsch_uplink_mean_ms",
                 "halow_uplink_mean_ms", "halow_downlink_mean_ms", "tsch_downlink_mean_ms", "interference_drops",
                 "radio_duty_cycle_pct", "radio_duty_cycle_steady_pct", "radio_tx_steady_pct"],
    "scalability": ["packets_sent", "uplink_pdr_pct", "echo_pdr_pct", "rtt_median_ms", "rtt_p95_ms",
                    "tsch_uplink_median_ms", "halow_downlink_median_ms", "interference_drops",
                    "radio_duty_cycle_pct", "radio_duty_cycle_steady_pct", "radio_tx_steady_pct"],
    "traffic": ["packets_sent", "uplink_pdr_pct", "echo_pdr_pct", "rtt_median_ms", "rtt_p95_ms",
                "tsch_uplink_mean_ms", "halow_downlink_mean_ms", "interference_drops", "radio_duty_cycle_pct",
                "radio_duty_cycle_steady_pct", "radio_tx_steady_pct"],
}


def fmt_ci(s: dict) -> str:
    half = (s["ci95_high"] - s["ci95_low"]) / 2
    digits = 2 if abs(s["mean"]) < 10 else 1 if abs(s["mean"]) < 100 else 0
    return f"{s['mean']:.{digits}f} ± {half:.{digits}f}"


def markdown(tables: dict[str, list[dict]]) -> str:
    out = []
    for name, metrics in MD_METRICS.items():
        rows = tables.get(name) or []
        if not rows:
            continue
        keys = [k for k in rows[0] if k not in ("metric", "n", "mean", "sd", "ci95_low", "ci95_high")]
        groups: dict[tuple, dict[str, dict]] = {}
        for r in rows:
            groups.setdefault(tuple(r[k] for k in keys), {})[r["metric"]] = r
        out.append(f"### {name}\n")
        out.append("| " + " | ".join(keys + ["n"] + metrics) + " |")
        out.append("|" + "---|" * (len(keys) + 1 + len(metrics)))
        for g, ms in groups.items():
            n = next(iter(ms.values()))["n"]
            out.append("| " + " | ".join(list(map(str, g)) + [str(n)] +
                                         [fmt_ci(ms[m]) if m in ms else "-" for m in metrics]) + " |")
        out.append("")
    tests = [t for t in tables.get("tests", []) if t["metric"] in ("uplink_pdr_pct", "echo_pdr_pct", "rtt_median_ms",
                                                                     "rtt_p95_ms", "radio_duty_cycle_pct",
                                                                     "radio_duty_cycle_steady_pct")]
    if tests:
        out.append("### Welch's t-test against Baseline\n")
        out.append("| experiment | condition | context | metric | baseline mean | condition mean | t | df | p |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for t in tests:
            out.append(f"| {t['experiment']} | {t['condition']} | {t['context'] or '-'} | {t['metric']} | "
                       f"{t['baseline_mean']} | {t['condition_mean']} | {t['t']} | {t['df']} | {t['p_value']} |")
        out.append("")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs_csv", nargs="?", type=Path, default=ROOT / "logs" / "pub" / "runs.csv")
    ap.add_argument("--out", type=Path, default=ROOT / "analysis")
    ap.add_argument("--md", type=Path, help="write Markdown tables (mean +/- 95 % CI half-width) to this file")
    a = ap.parse_args(argv)
    rows = load(a.runs_csv)
    if not rows:
        print("no successful runs", file=sys.stderr)
        return 1
    tables = aggregate(rows, a.out)
    if a.md:
        a.md.write_text(markdown(tables))
    print({k: len(v) for k, v in tables.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
