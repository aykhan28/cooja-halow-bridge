"""Phase 3B cross-layer control channel (CTRL) tests: protocol validation, deterministic routing,
capability gating, backward compatibility of ADVANCE, and an end-to-end ZMQ run with fake clients."""
import json
import threading

import pytest

from bridge import sync_broker
from bridge.fake_client import FakeSim
from bridge.interference import CoexistenceConfig, CoexistenceModel
from bridge.protocol import (CTRL, Msg, ProtocolError, advance, ctrl, hello, ready, validate_ctrl_data)
from bridge.sync_broker import LockstepCore

C_ADDR, N_ADDR = "fd00::202:2:2:2", "fd01::1"


def core(caps_cooja=(), caps_ns3=(), coexistence=None, window=1000, link=1000, end=10_000):
    c = LockstepCore(window, link, end, coexistence=coexistence)
    c.register(hello("cooja", ["fd00::/64"], list(caps_cooja)).body)
    c.register(hello("ns3", ["fd01::/64"], list(caps_ns3)).body)
    return c


def close_window(c, ctrl_msgs=()):
    """ctrl_msgs: [(sender, t_us, dst, kind, data)] in arrival order; returns ADVANCE ctrl lists of next window."""
    for name, t, dst, kind, data in ctrl_msgs:
        c.on_ctrl(name, ctrl(name, t, dst, kind, data).body)
    c.route_ctrl()
    for name in sorted(c.clients):
        c.on_ready(name, ready(name, c.until_us, []).body)
    c.advance_window()
    c.deliveries_for_window()
    return c.ctrl_for_window()


# --------------------------------------------------------------------------- protocol
def test_ctrl_message_roundtrip_and_validation():
    m = ctrl("ns3", 1500, "cooja", "beacon_phase", {"tbtt_us": 102400, "aid": [1, 2], "ok": True})
    assert Msg.decode(m.encode()) == m and m.type == CTRL
    with pytest.raises(ProtocolError):
        ctrl("ns3", 0, "cooja", "Bad-Kind", {})
    with pytest.raises(ProtocolError):
        ctrl("ns3", 0, "cooja", "x", {"rate": 0.5})            # floats are not parseable by C++/Java clients
    with pytest.raises(ProtocolError):
        validate_ctrl_data([1, 2])
    with pytest.raises(ProtocolError):
        validate_ctrl_data({"a": {"b": {"c": {"d": {"e": 1}}}}})  # too deep
    with pytest.raises(ProtocolError):
        validate_ctrl_data({"a": list(range(5000))})


def test_hello_caps_optional_and_advance_unchanged_without_ctrl():
    assert "caps" not in hello("cooja", ["fd00::/64"]).body
    assert hello("cooja", ["fd00::/64"], ["ctrl"]).body["caps"] == ["ctrl"]
    # an ADVANCE without control records is byte-identical to the Phase 2 encoding
    assert advance(2000, [], []).encode() == b'{"body":{"pkts":[],"until_us":2000},"type":"ADVANCE"}'
    assert "ctrl" in advance(2000, [], [{"kind": "x"}]).body


def test_register_rejects_reserved_names_and_bad_caps():
    c = LockstepCore(1000, 1000, 10_000)
    for bad in ("broker", "*"):
        with pytest.raises(ProtocolError):
            c.register(hello(bad, ["fd02::/64"]).body)
    with pytest.raises(ProtocolError):
        c.register({**hello("x", ["fd02::/64"]).body, "caps": "ctrl"})


# --------------------------------------------------------------------------- core routing
def test_ctrl_delivered_in_next_advance_only_to_capable_clients():
    c = core(caps_cooja=["ctrl"])
    out = close_window(c, [("ns3", 500, "cooja", "beacon_phase", {"tbtt_us": 0}),
                           ("cooja", 10, "ns3", "traffic_period", {"period_us": 5_000_000})])
    assert out["cooja"] == [{"t_us": 500, "src_client": "ns3", "dst": "cooja", "kind": "beacon_phase",
                             "data": {"tbtt_us": 0}}]
    assert out["ns3"] == []                                  # ns3 did not announce caps:["ctrl"]
    assert c.stats.ctrl_received == 2 and c.stats.ctrl_delivered == 1 and c.stats.ctrl_drop_nocap == 1
    assert close_window(c) == {"cooja": [], "ns3": []}       # delivered once


def test_ctrl_order_is_deterministic_regardless_of_arrival():
    msgs = [("ns3", 700, "cooja", "a", {"i": 1}), ("ns3", 100, "cooja", "b", {"i": 2}),
            ("ns3", 100, "cooja", "c", {"i": 3}), ("cooja", 100, "*", "d", {"i": 4})]

    def run(order):
        c = core(caps_cooja=["ctrl"], caps_ns3=["ctrl"])
        return close_window(c, [msgs[i] for i in order])

    a = run([0, 1, 2, 3])
    assert [r["kind"] for r in a["cooja"]] == ["b", "c", "a"]   # (t_us, sender, per-sender index)
    assert [r["kind"] for r in a["ns3"]] == ["d"]                # broadcast excludes the sender
    # per-sender index preserves each client's own send order; interleaving with other clients is irrelevant
    assert run([3, 0, 1, 2]) == a


def test_ctrl_validation_in_core():
    c = core()
    with pytest.raises(ProtocolError):
        c.on_ctrl("ns3", ctrl("ns3", 1000, "cooja", "x").body)   # t_us == until: belongs to the next window
    with pytest.raises(ProtocolError):
        c.on_ctrl("ns3", ctrl("ns3", 0, "nobody", "x").body)
    with pytest.raises(ProtocolError):
        c.on_ctrl("ns3", ctrl("ns3", 0, "ns3", "x").body)
    with pytest.raises(ProtocolError):
        c.on_ctrl("ns3", {"t_us": 0, "dst": "cooja", "kind": "x", "data": {"f": 1.5}})


def test_broker_addressed_ctrl_feeds_coexistence_model():
    m = CoexistenceModel(CoexistenceConfig(enabled=True))
    c = core(caps_ns3=["ctrl"], coexistence=m)
    close_window(c, [("ns3", 0, "broker", "halow_config", {"beacon_us": 204800}),
                     ("ns3", 10, "broker", "halow_tx", {"intervals": [[100, 400, 0]]})])
    assert c.stats.ctrl_to_broker == 2
    assert m.beacon_interval_us == 204800 and m.busy(300, 301) and not m.busy(600, 700)


# --------------------------------------------------------------------------- ZMQ end to end
def _run(tmp_path, tag, ctrl_on):
    ep = f"ipc://{tmp_path}/ctrl-{tag}.sock"
    trace, ctrace = tmp_path / f"trace-{tag}.jsonl", tmp_path / f"ctrl-{tag}.jsonl"
    result = {}
    b = threading.Thread(target=lambda: result.update(sync_broker.run(
        ep, ["cooja", "ns3"], 1000, 1000, 50_000, trace=trace, recv_timeout_ms=5000, ctrl_trace=ctrace)))
    cooja = FakeSim("cooja", "source", ["fd00::/64"], C_ADDR, N_ADDR, period_us=5000, seed=1,
                    ctrl_peer="ns3" if ctrl_on else "")
    ns3 = FakeSim("ns3", "echo", ["fd01::/64"], N_ADDR, proc_us=137, seed=1, ctrl=ctrl_on)
    ths = [b] + [threading.Thread(target=s.run, args=(ep, 5000)) for s in (cooja, ns3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=60)
        assert not t.is_alive()
    return result, cooja, ns3, trace.read_text(), ctrace.read_text()


def test_zmq_ctrl_end_to_end_does_not_perturb_data_plane(tmp_path):
    r0, c0, n0, t0, _ = _run(tmp_path, "off", False)
    r1, c1, n1, t1, ct = _run(tmp_path, "on", True)
    assert r1["ok"] and r1["stats"]["ctrl_received"] == 1 and r1["stats"]["ctrl_delivered"] == 1
    assert ("ctrl", 1000, "traffic_period", "cooja", 0) in n1.log    # delivered in the 2nd ADVANCE
    assert t0 == t1 and c0.log == c1.log                                # delivery trace unchanged by CTRL
    assert [e for e in n1.log if e[0] != "ctrl"] == n0.log
    assert "ctrl_received" not in r0["stats"]                           # Phase 2 result keys unchanged
    ev = [json.loads(line) for line in ct.splitlines()]
    assert ev == [{"event": "ctrl", "t_us": 0, "src_client": "cooja", "dst": "ns3", "kind": "traffic_period",
                   "data": {"node": 2, "period_us": 5000, "jitter_us": 0}}]
