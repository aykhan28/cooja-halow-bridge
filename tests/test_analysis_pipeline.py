"""Phase 3B/3C benchmark pipeline tests: run_matrix summary rows and plot_results figure generation on synthetic runs
(no simulator needed)."""
import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "analysis"))
import plot_results  # noqa: E402
import run_matrix  # noqa: E402


def fake_run(run_dir: Path, seed: int, coex: bool) -> dict:
    run_dir.mkdir(parents=True)
    (run_dir / "generate.json").write_text(json.dumps({"sim_s": 60, "nodes": 2, "border_routers": 1, "stas": 1,
                                                       "ctrl": coex, "coexistence": coex}))
    pk = [{"node": n, "seq": q, "cluster": 1, "rtt_ms": 60.0 + 10 * q + seed, "tsch_uplink": 20.0 + q,
           "halow_uplink": 4.24, "ns3_echo": 0.0, "halow_downlink": 15.0 + seed, "tsch_downlink": 20.76 + 9 * q}
          for n in (2, 3) for q in range(1, 6)]
    pk.append({"node": 3, "seq": 6, "cluster": 1, "rtt_ms": None, "tsch_uplink": 20.0, "halow_uplink": None,
               "ns3_echo": None, "halow_downlink": None, "tsch_downlink": None})
    (run_dir / "samples.json").write_text(json.dumps({"run_dir": str(run_dir), "packets": pk}))
    seg = {k: {"median": 1.0, "mean": 2.0 + seed} for k in run_matrix.SEGMENT_KEYS.values()}
    a = {"pdr": {"tx_counted": 11, "uplink_pdr": 1.0, "echo_pdr": 0.9091,
                 "per_node": {"2": {"tx": 5, "uplink_at_ap": 5, "echo_rx": 5},
                              "3": {"tx": 6, "uplink_at_ap": 5, "echo_rx": 5}}},
         "rtt_ms": {"sim_log": {"median": 80.0, "p95": 110.0, "mean": 90.0 + seed}}, "segments_ms": seg,
         "energy": {"nodes": {"2": {"radio_duty_cycle": 0.2, "radio_energy_mj": 200.0},
                              "3": {"radio_duty_cycle": 0.1 + 0.01 * seed, "radio_energy_mj": 100.0}}},
         "clock": {"drift_ms": 0.0}, "broker": {"drop_interference": 1 if coex else 0},
         "coexistence": {"blacklisted": [20]} if coex else None,
         "losses": {"coexistence_tsch_uplink": ["3:6"]} if coex else {}}
    (run_dir / "analysis.json").write_text(json.dumps(a))
    return a


def test_summary_row_and_plots(tmp_path):
    rows = []
    for cfg, coex in (("default", False), ("coexistence", True)):
        for seed in (1, 2):
            rd = tmp_path / f"{cfg}-s{seed}"
            a = fake_run(rd, seed, coex)
            rows.append(run_matrix.summarize(Path(f"{cfg}.yaml"), seed, rd, True, 12.3, a))
    r = rows[-1]
    assert r["config"] == "coexistence" and r["ok"] == 1 and r["coexistence"] == 1
    assert r["drop_interference"] == 1 and r["blacklisted"] == "20" and r["losses"] == "coexistence_tsch_uplink=1"
    assert r["radio_duty_cycle_mean"] == 0.16 and r["tsch_uplink_median_ms"] == 1.0
    assert set(r) <= set(run_matrix.COLUMNS)

    csv_path = tmp_path / "summary.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=run_matrix.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    out = tmp_path / "fig"
    assert plot_results.main([str(csv_path), "--out", str(out), "--labels", "default=Baseline"]) == 0
    for name in ("fig_segment_latency", "fig_rtt_cdf", "fig_node_energy_pdr"):
        for ext in ("pdf", "png", "csv"):
            assert (out / f"{name}.{ext}").stat().st_size > 0
    seg = list(csv.DictReader(open(out / "fig_segment_latency.csv")))
    assert [s["config"] for s in seg] == ["default", "coexistence"] and seg[0]["n_packets"] == "20"
    # segments of complete packets sum to the mean RTT (ns-3 echo time is 0)
    s0 = seg[0]
    total = sum(float(s0[k]) for k in ("tsch_uplink", "halow_uplink", "halow_downlink", "tsch_downlink"))
    assert abs(total - float(s0["rtt_mean_ms"])) < 1e-6


def test_closed_loop_columns_and_comparison_figure(tmp_path):
    rows = []
    for cfg, coex in (("base", False), ("on", True)):
        for seed in (1, 2):
            rd = tmp_path / f"{cfg}-s{seed}"
            a = fake_run(rd, seed, coex)
            if coex:
                a["coexistence"] = {"blacklisted": [20], "per_channel": {"20": {"frames": 4, "overlap": 3},
                                                                          "0": {"frames": 6, "overlap": 0}},
                                    "applied": [{"version": 0}, {"version": 1}]}
                (rd / "cooja_events.log").write_text("COOJA t_us=1 id=2 [INFO: APP ] SYNC seq=1 hold_ms=40\n"
                                                     "COOJA t_us=2 id=3 [INFO: APP ] SYNC seq=4 hold_ms=60\n")
            rows.append(run_matrix.summarize(Path(f"{cfg}.yaml"), seed, rd, True, 1.0, a))
    r = rows[-1]
    assert (r["coex_checked"], r["coex_overlap"], r["hop_switches"]) == (10, 3, 1)
    assert (r["sync_held"], r["sync_hold_mean_ms"]) == (2, 50.0)
    assert r["rtt_mean_ms"] == 92.0 and r["halow_uplink_mean_ms"] == 4.0
    assert rows[0]["sync_held"] == 0 and rows[0]["sync_hold_mean_ms"] is None
    csv_path = tmp_path / "summary.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=run_matrix.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    out = tmp_path / "fig"
    assert plot_results.main([str(csv_path), "--out", str(out), "--prefix", "cl_", "--formats", "png",
                              "--compare", "base:on=Feature"]) == 0
    assert (out / "cl_fig_closed_loop.png").stat().st_size > 0 and (out / "cl_fig_rtt_cdf.png").exists()
    tab = {(t["metric"], t["config"]): t for t in csv.DictReader(open(out / "cl_fig_closed_loop.csv"))}
    assert tab[("echo_pdr", "on")]["pair"] == "Feature" and tab[("echo_pdr", "base")]["feature"] == "off"
    assert float(tab[("rtt_mean", "base")]["mean"]) == 91.5 and tab[("drop_interference", "on")]["mean"] == "1.0"
    assert float(tab[("halow_mean", "on")]["min"]) == 6.0

    ab = tmp_path / "ab"
    assert plot_results.main([str(csv_path), "--out", str(ab), "--formats", "png", "--labels", "on=Feature",
                              "--ablation", "base", "on"]) == 0
    tab = {(t["metric"], t["config"]): t for t in csv.DictReader(open(ab / "fig_closed_loop.csv"))}
    assert tab[("echo_pdr", "on")]["label"] == "Feature" and float(tab[("rtt_mean", "base")]["mean"]) == 91.5
    with pytest.raises(SystemExit):
        plot_results.main([str(csv_path), "--out", str(ab), "--compare", "base:on", "--ablation", "base", "on"])
