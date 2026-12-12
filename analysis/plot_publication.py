#!/usr/bin/env python3
"""Publication figures of the Phase 4B matrix: docs/figures/pub_*.{pdf,png}.

    analysis/plot_publication.py [logs/pub/runs.csv] [--out docs/figures] [--formats pdf png]

Input: runs.csv of analysis/run_publication_matrix.py (per-seed points) and the aggregated tables of
analysis/pub_stats.py (analysis/pub_*.csv: mean and 95 % confidence interval). Figures:
  pub_fig1_ablation     10-seed ablation: uplink / echo PDR with 95 % CI and seed points, mean per-segment latency
                        decomposition, end-to-end RTT (median, p95)
  pub_fig2_scalability  N = 10, 25, 50 TSCH nodes, Baseline vs. Combined: PDR and p95 RTT
  pub_fig3_traffic      traffic interval 2-20 s, Baseline vs. Combined: packet loss, RTT, TSCH uplink queueing and
                        HaLow downlink latency
  pub_fig4_energest     Contiki-NG Energest radio duty cycle split into TX and listen time, per ablation condition,
                        per network size and per traffic interval
Error bars are 95 % Student t confidence intervals of the mean over seeds. Colors: categorical slots of the
validated reference palette used by analysis/plot_results.py, in fixed order (Baseline is always slot 1).
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plot_results as pr  # noqa: E402  (style, palette)
import pub_stats  # noqa: E402

plt = pr.plt
ROOT = pr.ROOT
SERIES, TEXT, TEXT2 = pr.SERIES, pr.TEXT, pr.TEXT2
COND_COLOR = {"Baseline": SERIES[0], "Blacklisting": SERIES[1], "PhaseAlign": SERIES[2], "Combined": SERIES[6]}
COND_LABEL = {"Baseline": "Baseline", "Blacklisting": "(a) Blacklisting", "PhaseAlign": "(b) RAW phase alignment",
              "Combined": "(c) Combined"}
SHORT = {"Baseline": "Base.", "Blacklisting": "(a)", "PhaseAlign": "(b)", "Combined": "(c)"}
COND_MARK = {"Baseline": "o", "Blacklisting": "s", "PhaseAlign": "^", "Combined": "D"}
SEGS = [("tsch_uplink_mean_ms", "TSCH uplink"), ("halow_uplink_mean_ms", "HaLow uplink"),
        ("halow_downlink_mean_ms", "HaLow downlink"), ("tsch_downlink_mean_ms", "TSCH downlink")]
SEG_COLORS = [SERIES[0], SERIES[1], SERIES[2], SERIES[3]]
ENERGY_TX, ENERGY_LISTEN = SERIES[7], SERIES[0]


def canon(v) -> str:
    """Canonical text of a numeric group key ("2", "2.0" and 2 are the same traffic interval)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f.is_integer() else str(f)


def load_stats(path: Path, keys: list[str]) -> dict[tuple, dict[str, dict]]:
    out: dict[tuple, dict[str, dict]] = defaultdict(dict)
    if not path.exists():
        return out
    with open(path) as f:
        for r in csv.DictReader(f):
            g = tuple(r[k] if k == "condition" else canon(r[k]) for k in keys)
            out[g][r["metric"]] = {k: float(r[k]) for k in ("mean", "sd", "ci95_low", "ci95_high", "n")}
    return out


def points(rows: list[dict], exp: str, col: str, scale: float = 1.0, **match) -> list[float]:
    out = []
    for r in rows:
        if r["experiment"] == exp and all(str(r[k]) == str(v) for k, v in match.items()):
            v = pub_stats.num(r.get(col))
            if v is not None:
                out.append(v * scale)
    return out


def err(s: dict) -> tuple[float, float]:
    return s["mean"] - s["ci95_low"], s["ci95_high"] - s["mean"]


def panel_title(ax, text: str) -> None:
    ax.set_title(text, fontsize=8, loc="left", color=TEXT)


def bars_with_ci(ax, conds, stats, rows, metric, col, scale, fmt="{:.1f}"):
    for j, c in enumerate(conds):
        s = stats.get((c,), {}).get(metric)
        if not s:
            continue
        ax.bar(j, s["mean"], width=0.66, color=COND_COLOR[c], edgecolor="white", linewidth=1.0)
        ax.errorbar(j, s["mean"], yerr=[[err(s)[0]], [err(s)[1]]], fmt="none", ecolor=TEXT, elinewidth=0.9,
                    capsize=3, capthick=0.9, zorder=4)
        pts = points(rows, "A", col, scale, condition=c)
        ax.scatter([j + 0.24] * len(pts), pts, s=7, color=TEXT2, zorder=3, linewidths=0)
        ax.annotate(fmt.format(s["mean"]), (j, s["ci95_high"]), xytext=(0, 2), textcoords="offset points",
                    ha="center", va="bottom", fontsize=6.5, color=TEXT)
    ax.set_xticks(range(len(conds)))
    ax.set_xticklabels([SHORT[c] for c in conds], fontsize=7)
    ax.grid(axis="x", visible=False)


def fig1(rows, out, formats) -> list[str]:
    st = load_stats(ROOT / "analysis" / "pub_ablation.csv", ["condition"])
    conds = [c for c in pub_stats.CONDITION_ORDER if (c,) in st]
    if not conds:
        return []
    n = int(st[(conds[0],)]["echo_pdr_pct"]["n"])
    fig, axes = plt.subplots(1, 4, figsize=(11.0, 2.9), gridspec_kw={"width_ratios": [1, 1, 1.4, 1.1]})
    bars_with_ci(axes[0], conds, st, rows, "uplink_pdr_pct", "uplink_pdr", 100)
    panel_title(axes[0], "(i) Uplink PDR (%)")
    bars_with_ci(axes[1], conds, st, rows, "echo_pdr_pct", "echo_pdr", 100)
    panel_title(axes[1], "(ii) Echo (round-trip) PDR (%)")
    for ax in axes[:2]:
        lo = min(st[(c,)][m]["ci95_low"] for c in conds for m in ("uplink_pdr_pct", "echo_pdr_pct"))
        ax.set_ylim(max(0, lo - 12), 104)
    # (iii) mean latency decomposition (stacked horizontal bars, segments of delivered packets)
    ax = axes[2]
    for i, c in enumerate(conds):
        left = 0.0
        for j, (m, _) in enumerate(SEGS):
            s = st[(c,)].get(m)
            if not s:
                continue
            ax.barh(i, s["mean"], left=left, height=0.58, color=SEG_COLORS[j], edgecolor="white", linewidth=1.0)
            left += s["mean"]
        ax.text(left + 6, i, f"{left:.0f} ms", va="center", fontsize=6.5, color=TEXT2)
    ax.set_yticks(range(len(conds)))
    ax.set_yticklabels([SHORT[c] for c in conds], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("mean segment latency (ms)")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, ax.get_xlim()[1] * 1.12)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=c) for c in SEG_COLORS], [s[1] for s in SEGS], fontsize=6.3,
              loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=4, handlelength=1.0, columnspacing=0.8)
    panel_title(ax, "(iii) Per-segment latency decomposition")
    # (iv) RTT median and p95 with CI
    ax = axes[3]
    w = 0.36
    for j, c in enumerate(conds):
        for k, (m, alpha) in enumerate((("rtt_median_ms", 1.0), ("rtt_p95_ms", 0.45))):
            s = st[(c,)].get(m)
            if not s:
                continue
            x = j + (k - 0.5) * w
            ax.bar(x, s["mean"], width=w * 0.92, color=COND_COLOR[c], alpha=alpha, edgecolor="white", linewidth=0.8)
            ax.errorbar(x, s["mean"], yerr=[[err(s)[0]], [err(s)[1]]], fmt="none", ecolor=TEXT, elinewidth=0.8,
                        capsize=2.2, capthick=0.8, zorder=4)
    ax.set_xticks(range(len(conds)))
    ax.set_xticklabels([SHORT[c] for c in conds], fontsize=7)
    ax.set_ylabel("RTT (ms)")
    ax.grid(axis="x", visible=False)
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=TEXT2), plt.Rectangle((0, 0), 1, 1, color=TEXT2, alpha=0.45)],
              ["median (solid)", "p95 (light)"], fontsize=6.3, loc="upper center", bbox_to_anchor=(0.5, -0.12),
              ncol=2, handlelength=1.0)
    panel_title(ax, "(iv) End-to-end RTT")
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=COND_COLOR[c]) for c in conds], [COND_LABEL[c] for c in conds],
               loc="upper right", ncol=len(conds), fontsize=7, bbox_to_anchor=(1.0, 1.08), handlelength=1.0)
    fig.suptitle(f"Closed-loop ablation, 6 TSCH nodes, 120 s, n = {n} seeds per condition "
                 "(bars: mean, whiskers: 95 % CI, dots: seeds)", fontsize=8, color=TEXT2, x=0.01, ha="left", y=1.07)
    fig.tight_layout(w_pad=1.2)
    return pr.save(fig, out, "pub_fig1_ablation", formats)


def line_panel(ax, st, xs, cond, metric, dodge=0.0, label=True, xfmt=canon):
    """One condition as a line over categorical x positions 0..len(xs)-1, shifted by dodge so whiskers do not overlap."""
    s_list = [st.get((cond, xfmt(x)), {}).get(metric) for x in xs]
    pts = [(i + dodge, s) for i, s in enumerate(s_list) if s]
    if not pts:
        return
    X = [p[0] for p in pts]
    Y = [p[1]["mean"] for p in pts]
    E = [[err(p[1])[0] for p in pts], [err(p[1])[1] for p in pts]]
    ax.errorbar(X, Y, yerr=E, color=COND_COLOR[cond], marker=COND_MARK[cond], markersize=5, linewidth=1.8,
                capsize=3, elinewidth=0.9, markeredgecolor="white", markeredgewidth=0.8,
                label=COND_LABEL[cond] if label else None)


def fig_sweep(st, xs, xfmt, xlabel, panels, title, name, out, formats) -> list[str]:
    conds = [c for c in ("Baseline", "Combined") if any(k[0] == c for k in st)]
    if not conds:
        return []
    fig, axes = plt.subplots(1, len(panels), figsize=(2.75 * len(panels), 2.6))
    for ax, (metric, ylabel, ptitle) in zip(axes, panels):
        for k, c in enumerate(conds):
            line_panel(ax, st, xs, c, metric, dodge=(k - (len(conds) - 1) / 2) * 0.08, xfmt=xfmt)
        ax.set_xticks(range(len(xs)))
        ax.set_xticklabels([str(x) for x in xs])
        ax.set_xlabel(xlabel)
        ax.set_ylabel(ylabel)
        ax.margins(x=0.08)
        ax.grid(axis="x", visible=False)
        panel_title(ax, ptitle)
        if metric.endswith("_pct") and "pdr" in metric:
            ax.set_ylim(0, 104)
    axes[0].legend(loc="best", fontsize=6.5)
    fig.suptitle(title, fontsize=8, color=TEXT2, x=0.01, ha="left", y=1.02)
    fig.tight_layout(w_pad=1.0)
    return pr.save(fig, out, name, formats)


def fig2(out, formats) -> list[str]:
    st = load_stats(ROOT / "analysis" / "pub_scalability.csv", ["condition", "n_nodes"])
    panels = [("uplink_pdr_pct", "PDR (%)", "(i) Uplink PDR"), ("echo_pdr_pct", "PDR (%)", "(ii) Echo PDR"),
              ("rtt_p95_ms", "RTT (ms)", "(iii) p95 RTT"),
              ("tsch_uplink_median_ms", "latency (ms)", "(iv) TSCH uplink median")]
    n = next((int(v["echo_pdr_pct"]["n"]) for v in st.values() if "echo_pdr_pct" in v), 0)
    return fig_sweep(st, [10, 25, 50], canon, "TSCH nodes N", panels,
                     f"Node scalability, Baseline vs. Combined, 120 s, n = {n} seeds (mean, 95 % CI)",
                     "pub_fig2_scalability", out, formats)


def fig3(out, formats) -> list[str]:
    st = load_stats(ROOT / "analysis" / "pub_traffic.csv", ["condition", "traffic_interval_s"])
    panels = [("echo_pdr_pct", "PDR (%)", "(i) Echo PDR"), ("rtt_median_ms", "RTT (ms)", "(ii) Median RTT"),
              ("tsch_uplink_mean_ms", "latency (ms)", "(iii) TSCH uplink (queueing)"),
              ("halow_downlink_mean_ms", "latency (ms)", "(iv) HaLow downlink")]
    n = next((int(v["echo_pdr_pct"]["n"]) for v in st.values() if "echo_pdr_pct" in v), 0)
    return fig_sweep(st, [2, 5, 10, 20], canon, "traffic interval (s)", panels,
                     f"Traffic-load sweep, 6 TSCH nodes, 120 s, n = {n} seeds (mean, 95 % CI)",
                     "pub_fig3_traffic", out, formats)


def stacked_energy(ax, labels, entries):
    """entries: (tx, listen, duty, steady duty) stats per bar; stacked listen + TX over the whole run with a CI
    whisker on the total, and the steady-state duty cycle (last 60 s, associated network) as a marker."""
    for i, (tx, li, duty, steady) in enumerate(entries):
        if steady:
            ax.errorbar(i, steady["mean"], yerr=[[err(steady)[0]], [err(steady)[1]]], fmt="D", color="white",
                        markeredgecolor=TEXT, markersize=5, ecolor=TEXT, elinewidth=0.8, capsize=2, zorder=5)
        if not (tx and li):
            continue
        ax.bar(i, li["mean"], width=0.64, color=ENERGY_LISTEN, edgecolor="white", linewidth=1.0)
        ax.bar(i, tx["mean"], bottom=li["mean"], width=0.64, color=ENERGY_TX, edgecolor="white", linewidth=1.0)
        if duty:
            ax.errorbar(i, duty["mean"], yerr=[[err(duty)[0]], [err(duty)[1]]], fmt="none", ecolor=TEXT,
                        elinewidth=0.9, capsize=3, zorder=4)
            ax.annotate(f"{duty['mean']:.2f}", (i, duty["ci95_high"]), xytext=(0, 2), textcoords="offset points",
                        ha="center", va="bottom", fontsize=6.2, color=TEXT)
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=6.5)
    ax.grid(axis="x", visible=False)


def fig4(out, formats) -> list[str]:
    a = load_stats(ROOT / "analysis" / "pub_ablation.csv", ["condition"])
    b = load_stats(ROOT / "analysis" / "pub_scalability.csv", ["condition", "n_nodes"])
    c = load_stats(ROOT / "analysis" / "pub_traffic.csv", ["condition", "traffic_interval_s"])
    if not (a or b or c):
        return []
    keys = ("radio_tx_pct", "radio_listen_pct", "radio_duty_cycle_pct", "radio_duty_cycle_steady_pct")
    fig, axes = plt.subplots(2, 3, figsize=(11.0, 5.0), gridspec_kw={"width_ratios": [1, 1.5, 1.7],
                                                                     "height_ratios": [1.6, 1]}, squeeze=False)
    conds = [x for x in pub_stats.CONDITION_ORDER if (x,) in a]
    groups = []   # (panel title, bar labels, per-bar stats dicts)
    conds = [x for x in pub_stats.CONDITION_ORDER if (x,) in a]
    groups.append(("Ablation (N = 6)", [COND_LABEL[x].split(" ")[0] if x != "Baseline" else "Base." for x in conds],
                   [a[(x,)] for x in conds]))
    labels, entries = [], []
    for n in (10, 25, 50):
        for cond in ("Baseline", "Combined"):
            if (cond, canon(n)) in b:
                labels.append(f"{'B' if cond == 'Baseline' else 'C'}\nN={n}")
                entries.append(b[(cond, canon(n))])
    groups.append(("Network size (B: Baseline, C: Combined)", labels, entries))
    labels, entries = [], []
    for iv in (2, 5, 10, 20):
        for cond in ("Baseline", "Combined"):
            if (cond, canon(iv)) in c:
                labels.append(f"{'B' if cond == 'Baseline' else 'C'}\n{iv} s")
                entries.append(c[(cond, canon(iv))])
    groups.append(("Traffic interval (N = 6)", labels, entries))
    for i, (title, labels, entries) in enumerate(groups):
        stacked_energy(axes[0][i], labels, [tuple(e.get(k) for k in keys) for e in entries])
        panel_title(axes[0][i], f"({('i', 'ii', 'iii')[i]}) {title}: duty cycle")
        # TX share on its own axis: it is two orders of magnitude below the listen time
        ax = axes[1][i]
        for j, e in enumerate(entries):
            s = e.get("radio_tx_pct")
            if s:
                ax.bar(j, s["mean"], width=0.64, color=ENERGY_TX, edgecolor="white", linewidth=1.0)
                ax.errorbar(j, s["mean"], yerr=[[err(s)[0]], [err(s)[1]]], fmt="none", ecolor=TEXT,
                            elinewidth=0.9, capsize=3, zorder=4)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, fontsize=6.5)
        ax.grid(axis="x", visible=False)
        panel_title(ax, "transmit time only")
    axes[0][0].set_ylabel("radio on (% of time)")
    axes[1][0].set_ylabel("transmit (% of time)")
    for row in axes:
        top = max(ax.get_ylim()[1] for ax in row)
        for ax in row:
            ax.set_ylim(0, top * 1.06)
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=ENERGY_LISTEN), plt.Rectangle((0, 0), 1, 1, color=ENERGY_TX),
                plt.Line2D([], [], marker="D", color="white", markeredgecolor=TEXT, linestyle="none")],
               ["listen (RX on), whole run", "transmit, whole run", "steady state (last 60 s)"], loc="upper right",
               ncol=3, fontsize=7, bbox_to_anchor=(1.0, 1.04))
    fig.suptitle("Contiki-NG Energest radio duty cycle of the TSCH senders (label: whole-run total %, whisker: 95 % CI)",
                 fontsize=8, color=TEXT2, x=0.01, ha="left", y=1.02)
    fig.tight_layout(w_pad=1.0)
    return pr.save(fig, out, "pub_fig4_energest", formats)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs_csv", nargs="?", type=Path, default=ROOT / "logs" / "pub" / "runs.csv")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "figures")
    ap.add_argument("--formats", nargs="+", default=["pdf", "png"])
    a = ap.parse_args(argv)
    pr.style()
    a.out.mkdir(parents=True, exist_ok=True)
    rows = pub_stats.load(a.runs_csv)
    paths = fig1(rows, a.out, a.formats) + fig2(a.out, a.formats) + fig3(a.out, a.formats) + fig4(a.out, a.formats)
    for p in paths:
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
