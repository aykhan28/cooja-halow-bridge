"""Tests for scripts/generate_scenario.py (YAML scenario rendering, Phase 3A)."""
import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import generate_scenario as gs  # noqa: E402


def run(tmp_path, config, *sets):
    out = tmp_path / "run"
    res = gs.generate(Path(config), out, "tcp://127.0.0.1:5999", list(sets), conf_h=tmp_path / "scenario-conf.h")
    return res, out, json.loads((out / "scenario.json").read_text())


def motes_from_csc(csc: Path):
    root = ET.parse(csc).getroot()
    out = []
    for mt in root.iter("motetype"):
        for m in mt.iter("mote"):
            pos = m.find(".//pos")
            out.append((int(m.find(".//id").text), float(pos.get("x")), float(pos.get("y"))))
    return sorted(out)


def test_default_config_reproduces_phase2_network(tmp_path):
    res, out, _ = run(tmp_path, ROOT / "configs/default.yaml")
    assert motes_from_csc(out / "sim.csc") == [(1, 0, 0), (2, 30, 0), (3, 0, 30), (4, 60, 0)]
    plug = ET.parse(out / "sim.csc").getroot().find("plugin/plugin_config")
    assert plug.find("prefix").text == "fd00::/64" and plug.find("br_mote_id").text == "1"
    ns3 = (out / "ns3.args").read_text().split()
    assert "--numStas=1" in ns3 and "--beaconUs=102400" in ns3 and "--rawSlotUs=0" in ns3
    assert "--subnets=fd00::/64@1" in ns3
    conf = (tmp_path / "scenario-conf.h").read_text()
    assert "TSCH_SCHEDULE_CONF_DEFAULT_LENGTH 3" in conf and "APP_SEND_INTERVAL_MS 5000" in conf
    assert "APP_PAYLOAD_LEN 24" in conf
    assert res["contiki_conf_changed"] is True
    assert (res["sim_s"], res["delta_us"], res["link_us"], res["seed"]) == (60, 1000, 1000, 1)


def test_conf_header_rewritten_only_on_change(tmp_path):
    run(tmp_path, ROOT / "configs/default.yaml")
    res, _, _ = run(tmp_path, ROOT / "configs/default.yaml")
    assert res["contiki_conf_changed"] is False
    res, _, _ = run(tmp_path, ROOT / "configs/default.yaml", "tsch_network.slotframe_length=17")
    assert res["contiki_conf_changed"] is True


def test_multi_gateway_clusters_are_isolated_and_mapped(tmp_path):
    _, out, scen = run(tmp_path, ROOT / "configs/multi_gw_10n.yaml")
    motes = scen["derived"]["motes"]
    brs = [m for m in motes if m["role"] == "br"]
    nodes = [m for m in motes if m["role"] == "node"]
    assert [m["id"] for m in brs] == [1, 2] and [m["id"] for m in nodes] == list(range(3, 13))
    assert [m["prefix"] for m in brs] == ["fd00::/64", "fd00:0:0:1::/64"] and [m["sta"] for m in brs] == [1, 2]
    assert all(m["hops"] >= 1 for m in nodes)
    intf = scen["config"]["tsch_network"]["interference_range_m"]
    for a in motes:
        for b in motes:
            if a["cluster"] != b["cluster"]:
                assert math.dist((a["x"], a["y"]), (b["x"], b["y"])) > intf
    assert "--subnets=fd00::/64@1,fd00:0:0:1::/64@2" in (out / "ns3.args").read_text().split()
    assert ET.parse(out / "sim.csc").getroot().find("plugin/plugin_config/br_mote_id").text == "1,2"


@pytest.mark.parametrize("topology", ["star", "grid", "random_disk"])
def test_generated_topologies_are_connected(tmp_path, topology):
    _, _, scen = run(tmp_path, ROOT / "configs/multi_gw_10n.yaml", f"tsch_network.topology={topology}",
                     "tsch_network.num_nodes=25")
    nodes = [m for m in scen["derived"]["motes"] if m["role"] == "node"]
    assert len(nodes) == 25 and all(m["hops"] >= 1 for m in nodes)


def test_random_disk_is_seed_deterministic(tmp_path):
    _, _, a = run(tmp_path / "a", ROOT / "configs/default.yaml", "tsch_network.topology=random_disk")
    _, _, b = run(tmp_path / "b", ROOT / "configs/default.yaml", "tsch_network.topology=random_disk")
    _, _, c = run(tmp_path / "c", ROOT / "configs/default.yaml", "tsch_network.topology=random_disk",
                  "simulation.seed=2")
    assert a["derived"]["motes"] == b["derived"]["motes"] != c["derived"]["motes"]


def test_brs_share_sta_when_fewer_stas(tmp_path):
    _, out, scen = run(tmp_path, ROOT / "configs/multi_gw_10n.yaml", "halow_network.num_stas=1",
                       "halow_network.raw_groups=1")
    assert [m["sta"] for m in scen["derived"]["motes"] if m["role"] == "br"] == [1, 1]
    assert "--subnets=fd00::/64@1,fd00:0:0:1::/64@1" in (out / "ns3.args").read_text().split()


@pytest.mark.parametrize("override", [
    "simulation.delta_ms=2.0",                 # delta > link delay breaks causality
    "simulation.delta_ms=0.0005",              # not a whole microsecond
    "tsch_network.topology=ring",
    "tsch_network.payload_bytes=8",
    "halow_network.num_stas=64",
    "halow_network.raw_groups=3",              # more groups than STAs
    "halow_network.channel_mhz=4",
    "halow_network.raw_slot_duration_ms=0.1",
    "tsch_network.unknown_key=1",
])
def test_invalid_values_are_rejected(tmp_path, override):
    with pytest.raises(gs.ConfigError):
        run(tmp_path, ROOT / "configs/default.yaml", override)


def test_manual_positions_must_match_counts(tmp_path):
    with pytest.raises(gs.ConfigError):
        run(tmp_path, ROOT / "configs/default.yaml", "tsch_network.num_nodes=4")


# --------------------------------------------------------------------------- Phase 3B
def test_phase3b_sections_disabled_by_default_keep_phase3a_arguments(tmp_path):
    res, out, scen = run(tmp_path, ROOT / "configs/default.yaml")
    assert not res["ctrl"] and not res["coexistence"]
    assert "--ctrl=1" not in (out / "ns3.args").read_text()
    broker = (out / "broker.args").read_text()
    assert "--coexistence" not in broker and "--ctrl-trace" not in broker
    assert not (out / "coexistence.json").exists()


def test_coexistence_renders_model_config_and_enables_ns3_telemetry(tmp_path):
    res, out, _ = run(tmp_path, ROOT / "configs/default.yaml", "coexistence.enabled=true",
                      "coexistence.mode=blacklist", "halow_network.channel_mhz=2")
    assert res["ctrl"] and res["coexistence"]
    assert "--ctrl=1" in (out / "ns3.args").read_text().split()
    broker = (out / "broker.args").read_text().split()
    assert broker[broker.index("--coexistence") + 1] == str(out.resolve() / "coexistence.json")
    model = json.loads((out / "coexistence.json").read_text())
    assert model["mode"] == "blacklist" and model["halow_bw_mhz"] == 2.0 and model["seed"] == 1
    assert model["beacon_interval_us"] == 102400 and model["tsch_clients"] == ["cooja"]
    assert "COEXISTENCE_ENABLED=1" in (out / "scenario.env").read_text()


def test_coexistence_model_activity_does_not_need_ns3_telemetry(tmp_path):
    res, out, _ = run(tmp_path, ROOT / "configs/default.yaml", "coexistence.enabled=true",
                      "coexistence.halow_activity=model")
    assert res["coexistence"] and not res["ctrl"]
    assert "--ctrl=1" not in (out / "ns3.args").read_text()


@pytest.mark.parametrize("override", [
    "coexistence.mode=jam", "coexistence.per_overlap=2", "coexistence.tsch_hopping_sequence=[]",
    "coexistence.enabled=yes_please", "coexistence.unknown=1",
])
def test_invalid_coexistence_values_are_rejected(tmp_path, override):
    with pytest.raises(gs.ConfigError):
        run(tmp_path, ROOT / "configs/default.yaml", "coexistence.enabled=true", override)
