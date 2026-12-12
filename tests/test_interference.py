"""Phase 3B Sub-1 GHz coexistence model tests: spectrum overlap, TSCH slot mapping, deterministic PER,
channel blacklisting feedback and broker integration."""
import threading

import pytest

from bridge import sync_broker
from bridge.fake_client import FakeSim, build_udp6
from bridge.interference import CoexistenceConfig, CoexistenceConfigError, CoexistenceModel, uniform
from bridge.protocol import hello, ready
from bridge.sync_broker import LockstepCore

C_ADDR, N_ADDR = "fd00::202:2:2:2", "fd01::1"


def cfg(**kw):
    return CoexistenceConfig.from_dict({"enabled": True, **kw})


def test_config_validation():
    with pytest.raises(CoexistenceConfigError):
        CoexistenceConfig.from_dict({"bogus": 1})
    with pytest.raises(CoexistenceConfigError):
        cfg(mode="jam")
    with pytest.raises(CoexistenceConfigError):
        cfg(per_overlap=1.5)
    with pytest.raises(CoexistenceConfigError):
        cfg(tsch_tx_offset_us=8000, tsch_frame_us=4000)  # does not fit a 10 ms timeslot
    assert cfg(tsch_hopping_sequence=[1, 2]).tsch_hopping_sequence == (1, 2)


def test_spectral_overlap():
    # 902.2 + 0.2 k MHz; HaLow 1 MHz at 906.5 MHz covers 906.0-907.0; a 200 kHz TSCH channel overlaps if
    # |f - 906.5| < 0.6 MHz
    c = cfg(tsch_hopping_sequence=list(range(64)))
    assert c.overlapping_channels() == list(range(19, 25))
    assert cfg().overlapping_channels() == [20, 24]            # default sequence 0, 4, ..., 60
    assert cfg(halow_center_mhz=920.0).overlapping_channels() == []
    assert cfg(halow_bw_mhz=2.0, tsch_hopping_sequence=list(range(64))).overlapping_channels() == list(range(17, 27))


def test_tsch_frame_mapping():
    m = CoexistenceModel(cfg())
    assert m.tsch_frame(25_000, "down") == (3, 32_120, 36_376)  # first slot starting at/after t
    assert m.tsch_frame(30_000, "down") == (3, 32_120, 36_376)
    assert m.tsch_frame(36_376, "up") == (3, 32_120, 36_376)    # frame ended exactly at t
    assert m.tsch_frame(36_375, "up")[0] == 2


def test_beacon_and_background_busy():
    m = CoexistenceModel(cfg(halow_activity="model"))
    assert m.busy(0, 1) and m.busy(102_400 + 1_499, 102_400 + 1_500) and not m.busy(1_500, 102_400)
    bg = CoexistenceModel(cfg(halow_activity="model", background_load=0.5, beacon_airtime_us=0))
    busy = sum(bg.busy(t, t + 1) for t in range(0, 1_024_000, 1_000))
    assert 400 <= busy <= 620                                    # ~50 % of the time


def test_ns3_mode_uses_telemetry_up_to_horizon_then_beacon_prediction():
    m = CoexistenceModel(cfg())
    m.on_ctrl({"kind": "halow_tx", "data": {"intervals": [[50_000, 1_000, 1]]}})
    m.telemetry_until(100_000)
    assert not m.busy(0, 1)                     # covered by telemetry: no beacon reported at t=0
    assert m.busy(50_500, 50_600)
    assert m.busy(102_400, 102_401)             # beyond the horizon: predicted beacon


def test_per_is_deterministic_and_matches_probability():
    m = CoexistenceModel(cfg(halow_activity="model", per_overlap=0.0, per_base=0.3, seed=5))
    drops = [m.check("up", 40_000 + 10_000 * i, f"k{i}") for i in range(2000)]
    assert 0.25 < sum(drops) / len(drops) < 0.35
    m2 = CoexistenceModel(cfg(halow_activity="model", per_overlap=0.0, per_base=0.3, seed=5))
    assert [m2.check("up", 40_000 + 10_000 * i, f"k{i}") for i in range(2000)] == drops
    assert uniform(1, "a") != uniform(2, "a")


def test_overlap_drop_only_on_overlapping_channel_when_halow_busy():
    m = CoexistenceModel(cfg(per_overlap=1.0, tsch_hopping_sequence=[20, 0]))
    m.on_ctrl({"kind": "halow_tx", "data": {"intervals": [[0, 1_000_000, 0]]}})   # HaLow always busy
    m.telemetry_until(1_000_000)
    assert m.check("down", 0, "a") is True              # ASN 0 -> channel 20 (overlaps)
    assert m.check("down", 10_000, "b") is False        # ASN 1 -> channel 0 (clear)
    s = m.summary()
    assert s["dropped"] == 1 and s["per_channel"]["20"] == {"frames": 1, "overlap": 1, "dropped": 1}


def test_blacklist_feedback_removes_channel_at_window_boundary():
    m = CoexistenceModel(cfg(mode="blacklist", per_overlap=1.0, blacklist_threshold=2,
                             tsch_hopping_sequence=[20, 0]))
    m.on_ctrl({"kind": "halow_tx", "data": {"intervals": [[0, 10_000_000, 0]]}})
    m.telemetry_until(10_000_000)
    assert m.check("down", 0, "a") and m.check("down", 20_000, "b")   # 2 overlaps on channel 20
    assert m.check("down", 40_000, "c")                                 # still in use until the boundary
    assert m.end_window(50_000) == [("channel_blacklist", {"t_us": 50_000, "channels": [20],
                                                           "hopping_sequence": [0]})]
    assert not m.check("down", 60_000, "d") and m.hopping_sequence() == [0]
    assert m.end_window(60_000) == []


def test_core_drops_and_queues_blacklist_ctrl_for_capable_tsch_client():
    m = CoexistenceModel(cfg(mode="blacklist", per_overlap=1.0, blacklist_threshold=1,
                             tsch_hopping_sequence=[20], halow_activity="model", beacon_airtime_us=102_400))
    c = LockstepCore(1000, 1000, 100_000, coexistence=m)
    c.register(hello("cooja", ["fd00::/64"], ["ctrl"]).body)
    c.register(hello("ns3", ["fd01::/64"]).body)
    c.route_ctrl()
    c.on_ready("cooja", ready("cooja", 1000, [(500, build_udp6(C_ADDR, N_ADDR, 1, 2, b"x"))]).body)
    c.on_ready("ns3", ready("ns3", 1000, []).body)
    c.advance_window()
    assert c.stats.drop_interference == 1 and c.stats.forwarded == 0
    assert c.events[-2]["event"] == "coexistence_drop" and c.events[-1]["kind"] == "channel_blacklist"
    out = c.ctrl_for_window()
    assert out["cooja"][0]["kind"] == "channel_blacklist" and out["ns3"] == []


def _run(tmp_path, tag, coex):
    ep = f"ipc://{tmp_path}/coex-{tag}.sock"
    result = {}
    b = threading.Thread(target=lambda: result.update(sync_broker.run(
        ep, ["cooja", "ns3"], 1000, 1000, 2_000_000, recv_timeout_ms=5000, coexistence=coex)))
    cooja = FakeSim("cooja", "source", ["fd00::/64"], C_ADDR, N_ADDR, period_us=7_000, jitter_us=3_000, seed=4)
    ns3 = FakeSim("ns3", "echo", ["fd01::/64"], N_ADDR, proc_us=137, seed=4, halow_telemetry=True)
    ths = [b] + [threading.Thread(target=s.run, args=(ep, 5000)) for s in (cooja, ns3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=120)
        assert not t.is_alive()
    return result, cooja


def test_zmq_coexistence_run_is_deterministic(tmp_path):
    coex = cfg(per_overlap=1.0, background_load=0.4, tsch_hopping_sequence=[20, 24, 0, 4])
    r1, c1 = _run(tmp_path, "a", coex)
    r2, c2 = _run(tmp_path, "b", coex)
    assert r1["ok"] and r1["stats"]["drop_interference"] > 0
    assert r1["coexistence"]["telemetry_intervals"] > 0
    assert r1 == r2 and c1.log == c2.log
    r0, _ = _run(tmp_path, "off", CoexistenceConfig(enabled=False))
    assert "coexistence" not in r0 and "drop_interference" not in r0["stats"]
