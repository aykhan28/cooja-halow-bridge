"""Phase 4B publication matrix tests: job list, statistics (t interval, Welch's test), aggregation and figures on a
synthetic runs.csv (no simulator needed)."""
import csv
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "analysis"))
import pub_stats  # noqa: E402
import run_publication_matrix as rpm  # noqa: E402


def test_job_list_shares_interval_2s_runs_between_a_and_c():
    jobs = rpm.jobs_for(["A", "B", "C"], 10, 5)
    assert len(jobs) == 40 + 30 + 40 - 10
    shared = [j for j in jobs if {t["experiment"] for t in j["tags"]} == {"A", "C"}]
    assert len(shared) == 10 and all(not j["set"] for j in shared)
    assert all(j["config"].exists() for j in jobs)
    assert len({j["rid"] for j in jobs}) == len(jobs)


@pytest.mark.parametrize("df,q", [(1, 12.706), (4, 2.776), (9, 2.262), (29, 2.045)])
def test_t_quantile_matches_table(df, q):
    assert pub_stats.t_quantile(0.05, df) == pytest.approx(q, abs=1e-3)


def test_describe_and_welch():
    d = pub_stats.describe([1.0, 2.0, 3.0, 4.0, 5.0])
    half = 2.776 * math.sqrt(2.5) / math.sqrt(5)
    assert d["mean"] == 3.0 and d["ci95_low"] == pytest.approx(3 - half, abs=1e-3)
    w = pub_stats.welch([1, 2, 3], [4, 5, 6.5])
    assert w["p_value"] == pytest.approx(0.029, abs=2e-3)
    assert pub_stats.welch([1], [2])["p_value"] is None


def synthetic_runs(path: Path):
    rows = []
    for exp, conds, ctx_key, ctx_vals, seeds in (
            ("A", pub_stats.CONDITION_ORDER, None, [None], 4),
            ("B", ["Baseline", "Combined"], "n_nodes", [10, 25, 50], 3),
            ("C", ["Baseline", "Combined"], "traffic_interval_s", [2, 5, 10, 20], 3)):
        for ci, cond in enumerate(conds):
            for v in ctx_vals:
                for s in range(1, seeds + 1):
                    r = {k: "" for k in rpm.COLUMNS}
                    r.update(experiment=exp, condition=cond, seed=s, ok=1, n_nodes=v if ctx_key == "n_nodes" else 6,
                             traffic_interval_s=v if ctx_key == "traffic_interval_s" else 2,
                             uplink_pdr=0.8 + 0.04 * ci + 0.01 * s, echo_pdr=0.7 + 0.05 * ci + 0.01 * s,
                             rtt_median_ms=300 + 10 * s, rtt_p95_ms=900 + 20 * s, tx_counted=100,
                             tsch_uplink_mean_ms=100 + s, halow_uplink_mean_ms=5, halow_downlink_mean_ms=60,
                             tsch_downlink_mean_ms=90, tsch_uplink_median_ms=80, halow_downlink_median_ms=50,
                             radio_duty_cycle_mean=0.137 + 0.001 * s, tx_ratio_mean=0.0015,
                             listen_ratio_mean=0.1355 + 0.001 * s, drop_interference=10 - 2 * ci)
                    rows.append(r)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rpm.COLUMNS)
        w.writeheader()
        w.writerows(rows)


def test_aggregate_markdown_and_figures(tmp_path, monkeypatch):
    runs = tmp_path / "runs.csv"
    synthetic_runs(runs)
    tables = pub_stats.aggregate(pub_stats.load(runs), tmp_path)
    assert {"ablation", "scalability", "traffic", "tests"} <= set(tables)
    echo = [r for r in tables["ablation"] if r["metric"] == "echo_pdr_pct"]
    assert [r["condition"] for r in echo] == pub_stats.CONDITION_ORDER and echo[0]["n"] == 4
    assert "± " in pub_stats.markdown(tables)
    import plot_publication as pp
    monkeypatch.setattr(pp, "ROOT", tmp_path)
    (tmp_path / "analysis").mkdir()
    for name in ("ablation", "scalability", "traffic"):
        (tmp_path / "analysis" / f"pub_{name}.csv").write_text((tmp_path / f"pub_{name}.csv").read_text())
    pp.pr.style()
    rows = pub_stats.load(runs)
    out = tmp_path / "fig"
    out.mkdir()
    paths = pp.fig1(rows, out, ["png"]) + pp.fig2(out, ["png"]) + pp.fig3(out, ["png"]) + pp.fig4(out, ["png"])
    assert len(paths) == 4 and all(Path(p).stat().st_size > 10_000 for p in paths)
