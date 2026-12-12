"""Phase 3C closed-loop tests: RAW slot layout, HaLow phase aligner, coexistence model following the TSCH-reported
hopping sequence and network time, and their broker integration."""
import pytest

from bridge.closed_loop import PhaseAligner, PhaseConfig, PhaseConfigError, raw_slot_offset
from bridge.interference import CoexistenceConfig, CoexistenceConfigError, CoexistenceModel
from bridge.protocol import hello, validate_ctrl_data
from bridge.sync_broker import LockstepCore

MODEL = [0, 8, 16, 20, 24, 32, 40, 48]
RADIO = [11, 12, 13, 14, 15, 16, 17, 18]


def cl_cfg(**kw):
    return CoexistenceConfig.from_dict({"enabled": True, "closed_loop": True, "tsch_hopping_sequence": MODEL,
                                        "tsch_radio_channels": RADIO, **kw})


# --------------------------------------------------------------------------- RAW layout and phase aligner
def test_raw_slot_offset_follows_ns3_layout():
    # one group of 2 STAs: AID 1 uses slot 1 % 2 = 1, AID 2 slot 0
    assert raw_slot_offset(1, 2, 1, 48140) == (48140, 48140)
    assert raw_slot_offset(2, 2, 1, 48140) == (0, 48140)
    # two groups of 2 STAs (AIDs 1-2, 3-4): group 1 starts after the 2 slots of group 0
    assert raw_slot_offset(3, 4, 2, 10000) == (20000 + 10000 * (3 % 2), 10000)
    assert raw_slot_offset(5, 4, 2, 10000) is None


def phase_records(a, t=1000):
    return a.end_window(t)


def test_aligner_emits_raw_phase_once_both_inputs_are_known_and_only_on_change():
    a = PhaseAligner(PhaseConfig.from_dict({"targets": [[1, 1]], "guard_us": 4000}))
    assert phase_records(a) == []
    a.on_ctrl({"kind": "halow_config", "data": {"beacon_us": 102400, "num_stas": 2, "raw_groups": 1,
                                                 "raw_slot_us": 48140}})
    assert phase_records(a) == []                       # beacon phase still unknown
    a.on_ctrl({"kind": "beacon_phase", "data": {"tbtt_us": 204800 + 12, "airtime_us": 2200}})
    (kind, rec), = phase_records(a, 2000)
    assert kind == "raw_phase" and rec["version"] == 1 and rec["tbtt_us"] == 12
    # target: beacon airtime + slot start + slot duration - guard
    assert rec["targets"] == [[1, 2200 + 48140 + 48140 - 4000, 2200 + 48140, 48140]]
    validate_ctrl_data(rec)                             # integers only: deliverable to Java/C++ clients
    a.on_ctrl({"kind": "beacon_phase", "data": {"tbtt_us": 307200 + 12, "airtime_us": 2200}})
    assert phase_records(a, 3000) == []                 # same phase: nothing new
    a.on_ctrl({"kind": "beacon_phase", "data": {"tbtt_us": 50, "airtime_us": 2200}})
    assert phase_records(a, 4000)[0][1]["version"] == 2


def test_aligner_short_slot_targets_its_middle_and_config_is_validated():
    a = PhaseAligner(PhaseConfig(targets=((1, 1),), guard_us=4000))
    a.on_ctrl({"kind": "halow_config", "data": {"beacon_us": 102400, "num_stas": 1, "raw_groups": 1,
                                                 "raw_slot_us": 3000}})
    a.on_ctrl({"kind": "beacon_phase", "data": {"tbtt_us": 0}})   # airtime unknown: configured default
    assert a.phase()["targets"] == [[1, 1500 + 3000 * (1 % 1) + 1500, 1500, 3000]]
    with pytest.raises(PhaseConfigError):
        PhaseConfig.from_dict({"targets": []})
    with pytest.raises(PhaseConfigError):
        PhaseConfig.from_dict({"targets": [[1, 1]], "bogus": 1})


def test_core_routes_halow_telemetry_to_aligner_and_raw_phase_to_cooja():
    c = LockstepCore(1000, 1000, 100_000, aligner=PhaseAligner(PhaseConfig()))
    c.register(hello("cooja", ["fd00::/64"], ["ctrl"]).body)
    c.register(hello("ns3", ["fd01::/64"], ["ctrl"]).body)
    c.on_ctrl("ns3", {"t_us": 0, "dst": "broker", "kind": "halow_config",
                      "data": {"beacon_us": 102400, "num_stas": 1, "raw_groups": 1, "raw_slot_us": 96140}})
    c.on_ctrl("ns3", {"t_us": 0, "dst": "broker", "kind": "beacon_phase", "data": {"tbtt_us": 0, "airtime_us": 1000}})
    c.route_ctrl()
    c.on_ready("cooja", {"name": "cooja", "t_us": 1000, "pkts": []})
    c.on_ready("ns3", {"name": "ns3", "t_us": 1000, "pkts": []})
    c.advance_window()
    out = c.ctrl_for_window()
    assert [r["kind"] for r in out["cooja"]] == ["raw_phase"] and out["ns3"] == []
    assert out["cooja"][0]["data"]["targets"] == [[1, 1000 + 96140 * (1 % 1) + 96140 - 4000, 1000, 96140]]


# --------------------------------------------------------------------------- closed-loop coexistence model
def test_closed_loop_config_validation_and_channel_mapping():
    c = cl_cfg()
    assert c.to_radio([20, 24]) == [14, 15] and c.from_radio([14, 15, 99]) == [20, 24]
    for bad in ({"tsch_radio_channels": RADIO[:-1]}, {"tsch_radio_channels": [11] * 8},
                {"tsch_radio_channels": []}, {"closed_loop": "yes"}):
        with pytest.raises(CoexistenceConfigError):
            cl_cfg(**bad)


def test_blacklist_record_carries_radio_channels_and_takes_effect_only_when_tsch_reports_it():
    m = CoexistenceModel(cl_cfg(mode="blacklist", per_overlap=1.0, blacklist_threshold=1))
    m.on_ctrl({"kind": "halow_tx", "data": {"intervals": [[0, 10_000_000, 0]]}})
    m.telemetry_until(10_000_000)
    # ASN 3 -> channel index 3 = 20 (overlapping)
    assert m.check("down", 25_000, "a")
    (kind, rec), = m.end_window(40_000)
    assert kind == "channel_blacklist" and rec["channels"] == [20] and rec["radio_channels"] == [14]
    assert rec["radio_hopping_sequence"] == [11, 12, 13, 15, 16, 17, 18]
    # decided, but the TSCH network still hops over the full sequence until the border router reports otherwise
    assert m.hopping_sequence(50_000) == MODEL
    m.on_ctrl({"kind": "tsch_hopping", "t_us": 60_000,
               "data": {"br": 1, "net_us": 60_000, "version": 1, "sequence": [11, 12, 13, 15, 16, 17, 18]}})
    assert m.hopping_sequence(59_999) == MODEL
    assert m.hopping_sequence(60_000) == [0, 8, 16, 24, 32, 40, 48]
    assert m.summary()["applied"] == [{"t_us": 60_000, "sequence": [0, 8, 16, 24, 32, 40, 48], "version": 1}]


def test_reported_network_time_shifts_the_asn_and_slot_boundaries():
    m = CoexistenceModel(cl_cfg())
    assert m.tsch_frame(25_000, "down")[0] == 3
    # TSCH network time runs 563 ms behind bridge time (the coordinator started at 563 ms)
    m.on_ctrl({"kind": "br_status", "t_us": 649_000, "data": {"br": 1, "net_us": 86_000}})
    asn, start, end = m.tsch_frame(649_000, "down")
    assert asn == 9 and start == 563_000 + 9 * 10_000 + 2120 and end - start == 4256
    # a second border router does not move the time base of the first
    m.on_ctrl({"kind": "br_status", "t_us": 700_000, "data": {"br": 2, "net_us": 1}})
    assert m.tsch_frame(649_000, "down")[0] == 9


def test_open_loop_model_ignores_tsch_reports():
    m = CoexistenceModel(CoexistenceConfig.from_dict({"enabled": True}))
    m.on_ctrl({"kind": "br_status", "t_us": 649_000, "data": {"br": 1, "net_us": 86_000}})
    assert m.tsch_frame(25_000, "down")[0] == 3 and "closed_loop" not in m.summary()
