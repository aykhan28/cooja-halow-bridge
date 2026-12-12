#!/usr/bin/env python3
"""Publication-quality figures from an experiment matrix (Phase 3B/3C).

    analysis/plot_results.py analysis/results_matrix.csv [--out docs/figures] [--configs default coexistence ...]
        [--labels default="Baseline" coexistence="Coexistence (PER)" ...] [--formats pdf png]
        [--prefix closed_loop_] [--compare BASE:VARIANT[=TITLE] ... | --ablation CONFIG ...]

Reads the summary CSV written by analysis/run_matrix.py and, for every successful run listed in it,
<run_dir>/samples.json (per-packet latencies) and <run_dir>/analysis.json (per-node PDR and Energest). Samples of
all seeds of a scenario are pooled. Writes three figures, each as PDF (vector) and PNG (300 dpi), plus the plotted
numbers as CSV (the figures' table view):

  fig_segment_latency   mean per-segment latency of echoed packets: TSCH uplink, HaLow uplink (incl. bridge),
                        HaLow downlink (incl. bridge), TSCH downlink; the segments sum to the mean RTT minus the
                        AP echo time (0 ms in the lockstep model)
  fig_rtt_cdf           empirical CDF of the end-to-end RTT
  fig_node_energy_pdr   per-node radio duty cycle and echo PDR (mean over seeds, whiskers = min..max)

With --compare (Phase 3C), one more figure contrasts feature-off and feature-on scenarios pairwise:

  fig_closed_loop       for every BASE:VARIANT pair, the mean over seeds (bar) and every seed (dot) of echo PDR,
                        packets dropped by the coexistence model, mean HaLow latency (uplink + downlink segments,
                        bridge included) and mean end-to-end RTT; one panel per metric, each with its own axis

With --ablation (Phase 4A), fig_closed_loop instead shows the same four metrics for every listed scenario side by
side (one bar per scenario, fixed categorical colors in the order given), e.g. baseline, each feature alone and the
features combined.

--prefix is prepended to every output file name, so several matrices can share one figure directory.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import textwrap
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent

# Categorical slots 1-4 of the validated reference palette (fixed order, adjacent CVD dE >= 11.8 in light mode).
# Slots 2-4 are below 3:1 contrast on white, so every figure also carries direct labels or a table (CSV).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "h"]
LINESTYLES = ["-", (0, (5, 1.5)), (0, (1, 1.2)), (0, (6, 1.5, 1, 1.5)), (0, (3, 1)), "-", (0, (5, 1.5)), (0, (1, 1.2))]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e3e3e3"
SEGMENTS = [("tsch_uplink", "TSCH uplink"), ("halow_uplink", "HaLow uplink"),
            ("halow_downlink", "HaLow downlink"), ("tsch_downlink", "TSCH downlink")]


def style() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 8, "axes.titlesize": 9, "axes.labelsize": 8,
        "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "legend.fontsize": 7.5,
        "text.color": TEXT, "axes.labelcolor": TEXT, "axes.edgecolor": TEXT2, "xtick.color": TEXT2,
        "ytick.color": TEXT2, "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
        "xtick.major.width": 0.6, "ytick.major.width": 0.6, "axes.grid": True, "grid.color": GRID,
        "grid.linewidth": 0.6, "axes.axisbelow": True, "legend.frameon": False, "pdf.fonttype": 42,
        "ps.fonttype": 42, "savefig.bbox": "tight", "savefig.pad_inches": 0.03,
    })


def load(csv_path: Path, configs: list[str] | None) -> dict[str, list[dict]]:
    """{config: [{"row": csv row, "samples": [...], "analysis": {...}}, ...]} in CSV (or --configs) order."""
    runs: dict[str, list[dict]] = defaultdict(list)
    with open(csv_path) as f:
        for row in csv.DictReader(f):
            if row.get("ok") != "1" or (configs and row["config"] not in configs):
                continue
            rd = Path(row["run_dir"])
            rd = rd if rd.is_absolute() else ROOT / rd
            if not (rd / "samples.json").exists() or not (rd / "analysis.json").exists():
                print(f"warning: {rd} lacks samples.json/analysis.json, skipped", file=sys.stderr)
                continue
            runs[row["config"]].append({"row": row, "samples": json.loads((rd / "samples.json").read_text())["packets"],
                                        "analysis": json.loads((rd / "analysis.json").read_text())})
    order = configs or list(runs)
    return {c: runs[c] for c in order if runs.get(c)}


PREFIX = ""   # output file name prefix (--prefix)


def save(fig, out: Path, name: str, formats: list[str]) -> list[str]:
    paths = []
    for fmt in formats:
        p = out / f"{PREFIX}{name}.{fmt}"
        fig.savefig(p, dpi=300 if fmt == "png" else None)
        paths.append(str(p))
    plt.close(fig)
    return paths


def write_table(out: Path, name: str, header: list[str], rows: list[list]) -> str:
    p = out / f"{PREFIX}{name}.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return str(p)


# ------------------------------------------------------------------------------------------------ figure 1
def fig_segments(runs, labels, out, formats):
    table, means = [], {}
    for c, rs in runs.items():
        pk = [p for r in rs for p in r["samples"] if p["rtt_ms"] is not None
              and all(p[s] is not None for s, _ in SEGMENTS)]
        if not pk:
            continue
        m = {s: sum(p[s] for p in pk) / len(pk) for s, _ in SEGMENTS}
        m["rtt"] = sum(p["rtt_ms"] for p in pk) / len(pk)
        means[c] = (m, len(pk))
        table.append([c, len(pk)] + [round(m[s], 3) for s, _ in SEGMENTS] + [round(m["rtt"], 3)])
    if not means:
        return []
    cs = list(means)
    fig, ax = plt.subplots(figsize=(6.8, 0.55 * len(cs) + 1.2))
    xmax = max(m["rtt"] for m, _ in means.values())
    for i, c in enumerate(cs):
        m, n = means[c]
        left = 0.0
        for j, (s, _) in enumerate(SEGMENTS):
            w = m[s]
            ax.barh(i, w, left=left, height=0.56, color=SERIES[j], edgecolor="white", linewidth=1.0)
            if w > 0.05 * xmax:   # direct value label inside blocks that are wide enough
                ax.text(left + w / 2, i, f"{w:.0f}", ha="center", va="center", fontsize=7,
                        color="white" if j == 0 else TEXT)
            left += w
        ax.text(left + 0.01 * xmax, i, f"{m['rtt']:.0f} ms  (n={n})", va="center", fontsize=7, color=TEXT2)
    ax.set_yticks(range(len(cs)), [labels.get(c, c) for c in cs])
    ax.invert_yaxis()
    ax.set_xlim(0, xmax * 1.22)
    ax.set_xlabel("Mean latency per segment (ms)")
    ax.grid(axis="y", visible=False)
    ax.tick_params(axis="y", length=0)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=SERIES[j]) for j in range(len(SEGMENTS))],
              [n for _, n in SEGMENTS], ncol=4, loc="lower left", bbox_to_anchor=(0, 1.01), handlelength=1.0,
              columnspacing=1.2, borderaxespad=0)
    files = save(fig, out, "fig_segment_latency", formats)
    files.append(write_table(out, "fig_segment_latency", ["config", "n_packets"] + [s for s, _ in SEGMENTS]
                             + ["rtt_mean_ms"], table))
    return files


# ------------------------------------------------------------------------------------------------ figure 2
def fig_cdf(runs, labels, out, formats):
    fig, ax = plt.subplots(figsize=(3.4, 2.6))
    table = []
    for i, (c, rs) in enumerate(runs.items()):
        x = sorted(p["rtt_ms"] for r in rs for p in r["samples"] if p["rtt_ms"] is not None)
        if not x:
            continue
        y = [(k + 1) / len(x) for k in range(len(x))]
        ax.step([x[0]] + x, [0] + y, where="post", color=SERIES[i % len(SERIES)], linewidth=1.6,
                linestyle=LINESTYLES[i % len(LINESTYLES)], label=f"{labels.get(c, c)} (n={len(x)})")
        med = x[(len(x) - 1) // 2]
        p95 = x[min(len(x) - 1, int(0.95 * len(x)))]
        table.append([c, len(x), round(med, 3), round(p95, 3), round(x[-1], 3)])
    if not table:
        plt.close(fig)
        return []
    ax.set_xscale("log")
    ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
    ax.set_xlabel("End-to-end RTT (ms, log scale)")
    ax.set_ylabel("Empirical CDF")
    ax.set_ylim(0, 1.02)
    ax.grid(axis="x", which="minor", color=GRID, linewidth=0.3)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.02), borderaxespad=0, handlelength=2.4)
    files = save(fig, out, "fig_rtt_cdf", formats)
    files.append(write_table(out, "fig_rtt_cdf", ["config", "n", "median_ms", "p95_ms", "max_ms"], table))
    return files


# ------------------------------------------------------------------------------------------------ figure 3
def fig_nodes(runs, labels, out, formats):
    per = {}   # config -> node -> {"duty": [...], "pdr": [...]}
    for c, rs in runs.items():
        d = defaultdict(lambda: {"duty": [], "pdr": []})
        for r in rs:
            a = r["analysis"]
            for n, e in ((a.get("energy") or {}).get("nodes") or {}).items():
                if e.get("radio_duty_cycle") is not None:
                    d[int(n)]["duty"].append(100 * e["radio_duty_cycle"])
            for n, p in (a.get("pdr") or {}).get("per_node", {}).items():
                if p.get("tx"):
                    d[int(n)]["pdr"].append(100 * p["echo_rx"] / p["tx"])
        if d:
            per[c] = dict(sorted(d.items()))
    if not per:
        return []
    # one column of panels per scenario (mote IDs are scenario-specific), widths proportional to node count
    widths = [max(len(d), 2) for d in per.values()]
    fig, axes = plt.subplots(2, len(per), figsize=(min(1.2 + 0.42 * sum(widths), 10), 3.8), sharey="row",
                             gridspec_kw={"width_ratios": widths, "wspace": 0.08}, squeeze=False)
    table = []
    for i, (c, d) in enumerate(per.items()):
        col, mk = SERIES[i % len(SERIES)], MARKERS[i % len(MARKERS)]
        nodes = sorted(d)
        for row, key in enumerate(("duty", "pdr")):
            ax = axes[row][i]
            xs, ys, lo, hi = [], [], [], []
            for n in nodes:
                v = d[n][key]
                if not v:
                    continue
                mean = sum(v) / len(v)
                xs.append(n)
                ys.append(mean)
                lo.append(mean - min(v))
                hi.append(max(v) - mean)
            ax.errorbar(xs, ys, yerr=[lo, hi], fmt=mk, color=col, markersize=4.5, markeredgecolor="white",
                        markeredgewidth=0.6, elinewidth=1.0, capsize=0)
            ax.set_xticks(nodes)
            ax.set_xlim(nodes[0] - 0.6, nodes[-1] + 0.6)
            ax.grid(axis="x", visible=False)
            if i:
                ax.tick_params(axis="y", length=0)
        axes[0][i].set_title(textwrap.fill(labels.get(c, c), max(12, 7 * len(nodes))), fontsize=7.5, color=TEXT,
                             loc="left")
        axes[0][i].tick_params(axis="x", labelbottom=False)
        for n, v in d.items():
            duty = sum(v["duty"]) / len(v["duty"]) if v["duty"] else None
            pdr = sum(v["pdr"]) / len(v["pdr"]) if v["pdr"] else None
            table.append([c, n, len(v["duty"]), None if duty is None else round(duty, 3),
                          None if pdr is None else round(pdr, 2)])
    axes[0][0].set_ylabel("Radio duty cycle (%)")
    axes[0][0].set_ylim(bottom=0)
    axes[1][0].set_ylabel("Echo PDR (%)")
    axes[1][0].set_ylim(-3, 105)
    fig.supxlabel("TSCH node (Cooja mote ID); marker = mean over seeds, whisker = min-max", fontsize=8, y=-0.02)
    files = save(fig, out, "fig_node_energy_pdr", formats)
    files.append(write_table(out, "fig_node_energy_pdr", ["config", "node", "runs", "radio_duty_cycle_pct_mean",
                                                          "echo_pdr_pct_mean"], table))
    return files


# ------------------------------------------------------------------------------------------------ figure 4
COMPARE_METRICS = [
    ("echo_pdr", "Echo PDR (%)", lambda r: 100 * float(r["echo_pdr"])),
    ("drop_interference", "Coexistence drops per run", lambda r: float(r["drop_interference"] or 0)),
    ("halow_mean", "HaLow latency, mean (ms)",
     lambda r: float(r["halow_uplink_mean_ms"]) + float(r["halow_downlink_mean_ms"])),
    ("rtt_mean", "End-to-end RTT, mean (ms)", lambda r: float(r["rtt_mean_ms"])),
]


def _metric(row, fn):
    try:
        return fn(row)
    except (KeyError, TypeError, ValueError):
        return None


def fig_compare(runs, pairs, labels, out, formats):
    """Small multiples: one row per BASE:VARIANT pair, one column per metric (shared y within a column).
    Bars = mean over seeds (off = categorical slot 1, on = slot 2), dots = individual seeds."""
    pairs = [(b, v, t) for b, v, t in pairs if runs.get(b) and runs.get(v)]
    if not pairs:
        return []
    cols = (SERIES[0], SERIES[1])
    fig, axes = plt.subplots(len(pairs), len(COMPARE_METRICS), figsize=(7.2, 1.55 * len(pairs) + 0.7),
                             sharey="col", squeeze=False)
    table = []
    for k, (key, title, fn) in enumerate(COMPARE_METRICS):
        top = 0.0
        for i, (base, var, ptitle) in enumerate(pairs):
            ax = axes[i][k]
            for j, cfg in enumerate((base, var)):
                vals = [v for v in (_metric(r["row"], fn) for r in runs[cfg]) if v is not None]
                if not vals:
                    continue
                mean = sum(vals) / len(vals)
                top = max(top, max(vals), mean)
                ax.bar(j, mean, width=0.62, color=cols[j], edgecolor="white", linewidth=1.0)
                ax.scatter([j + 0.2] * len(vals), vals, s=8, color=TEXT2, zorder=3, linewidths=0)
                ax.annotate(f"{mean:.0f}" if mean >= 10 else f"{mean:.1f}", (j - 0.06, max(vals + [mean])),
                            xytext=(0, 2), textcoords="offset points", ha="center", va="bottom", fontsize=6.5,
                            color=TEXT)
                table.append([key, ptitle, "on" if j else "off", cfg, len(vals), round(mean, 3),
                              round(min(vals), 3), round(max(vals), 3)])
            ax.set_xticks([0, 1], ["off", "on"])
            ax.set_xlim(-0.6, 1.6)
            ax.grid(axis="x", visible=False)
            ax.tick_params(axis="x", length=0)
            if k == 0:
                ax.set_ylabel(ptitle, fontsize=7.5, color=TEXT)
            if i == 0:
                ax.set_title(title, fontsize=7.5, loc="left", color=TEXT)
        axes[0][k].set_ylim(0, top * 1.18 if top > 0 else 1)
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=c) for c in cols], ["Feature off (baseline)", "Feature on"],
               ncol=2, loc="upper left", bbox_to_anchor=(0.01, 1.0), handlelength=1.0, frameon=False)
    fig.text(0.99, 0.0, "bar = mean over seeds, dot = one seed", ha="right", va="bottom", fontsize=6.5,
             color=TEXT2)
    fig.tight_layout(rect=(0, 0.03, 1, 0.94), w_pad=1.0, h_pad=0.8)
    files = save(fig, out, "fig_closed_loop", formats)
    files.append(write_table(out, "fig_closed_loop", ["metric", "pair", "feature", "config", "runs", "mean", "min",
                                                     "max"], table))
    return files


def fig_ablation(runs, conds, labels, out, formats):
    """One panel per metric, one bar per scenario (mean over seeds) with every seed as a dot."""
    conds = [c for c in conds if runs.get(c)]
    if not conds:
        return []
    fig, axes = plt.subplots(1, len(COMPARE_METRICS), figsize=(7.2, 2.5), squeeze=False)
    table = []
    for k, (key, title, fn) in enumerate(COMPARE_METRICS):
        ax = axes[0][k]
        top = 0.0
        for j, cfg in enumerate(conds):
            vals = [v for v in (_metric(r["row"], fn) for r in runs[cfg]) if v is not None]
            if not vals:
                continue
            mean = sum(vals) / len(vals)
            top = max(top, max(vals), mean)
            ax.bar(j, mean, width=0.72, color=SERIES[j % len(SERIES)], edgecolor="white", linewidth=1.0)
            ax.scatter([j] * len(vals), vals, s=7, color=TEXT2, zorder=3, linewidths=0)
            ax.annotate(f"{mean:.0f}" if mean >= 10 else f"{mean:.1f}", (j, max(vals + [mean])), xytext=(0, 2),
                        textcoords="offset points", ha="center", va="bottom", fontsize=6.5, color=TEXT)
            table.append([key, cfg, labels.get(cfg, cfg), len(vals), round(mean, 3), round(min(vals), 3),
                          round(max(vals), 3)])
        ax.set_xticks(range(len(conds)), [f"({chr(ord('a') + j - 1)})" if j else "base" for j in range(len(conds))])
        ax.set_xlim(-0.6, len(conds) - 0.4)
        ax.set_ylim(0, top * 1.18 if top > 0 else 1)
        ax.grid(axis="x", visible=False)
        ax.tick_params(axis="x", length=0)
        ax.set_title(title, fontsize=7.5, loc="left", color=TEXT)
    names = [(f"({chr(ord('a') + j - 1)}) " if j else "") + labels.get(c, c) for j, c in enumerate(conds)]
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=SERIES[j % len(SERIES)]) for j in range(len(conds))], names,
               ncol=len(conds), loc="upper left", bbox_to_anchor=(0.01, 1.0), handlelength=1.0, frameon=False)
    fig.text(0.99, 0.0, "bar = mean over seeds, dot = one seed", ha="right", va="bottom", fontsize=6.5,
             color=TEXT2)
    fig.tight_layout(rect=(0, 0.04, 1, 0.9), w_pad=1.0)
    files = save(fig, out, "fig_closed_loop", formats)
    files.append(write_table(out, "fig_closed_loop", ["metric", "config", "label", "runs", "mean", "min", "max"],
                             table))
    return files


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", type=Path, help="summary CSV from analysis/run_matrix.py")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "figures")
    ap.add_argument("--configs", nargs="+", help="scenarios to plot, in this order (default: CSV order)")
    ap.add_argument("--labels", nargs="+", default=[], metavar="CONFIG=LABEL", help="display names")
    ap.add_argument("--formats", nargs="+", default=["pdf", "png"])
    ap.add_argument("--prefix", default="", help="prefix for every output file name")
    ap.add_argument("--compare", nargs="+", default=[], metavar="BASE:VARIANT[=TITLE]",
                    help="feature-off:feature-on scenario pairs for fig_closed_loop")
    ap.add_argument("--ablation", nargs="+", default=[], metavar="CONFIG",
                    help="scenarios side by side in fig_closed_loop (first = baseline); replaces --compare")
    a = ap.parse_args(argv)
    if a.compare and a.ablation:
        ap.error("--compare and --ablation are mutually exclusive")
    global PREFIX
    PREFIX = a.prefix
    labels = dict(x.split("=", 1) for x in a.labels)
    pairs = []
    for item in a.compare:
        spec, _, title = item.partition("=")
        base, sep, var = spec.partition(":")
        if not sep:
            ap.error(f"--compare expects BASE:VARIANT[=TITLE], got {item!r}")
        pairs.append((base, var, title or var))
    style()
    configs = a.configs
    if configs and pairs:
        configs = list(dict.fromkeys(configs + [c for b, v, _ in pairs for c in (b, v)]))
    if configs and a.ablation:
        configs = list(dict.fromkeys(configs + a.ablation))
    runs = load(a.csv, configs)
    if not runs:
        print(json.dumps({"error": "no successful runs with samples in CSV"}))
        return 1
    a.out.mkdir(parents=True, exist_ok=True)
    files = fig_segments(runs, labels, a.out, a.formats) + fig_cdf(runs, labels, a.out, a.formats) \
        + fig_nodes(runs, labels, a.out, a.formats)
    if pairs:
        files += fig_compare(runs, pairs, labels, a.out, a.formats)
    if a.ablation:
        files += fig_ablation(runs, a.ablation, labels, a.out, a.formats)
    print(json.dumps({"configs": {c: len(r) for c, r in runs.items()}, "files": files}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
