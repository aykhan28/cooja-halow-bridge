"""Lockstep broker protokol v2 testleri.

Çekirdek (soketsiz) testler yönlendirme/teslim/zaman kurallarını; entegrasyon testleri iki sahte istemciyle
(cooja=source, ns3=echo) ZMQ üzerinden çift yönlü geçişi ve koşular arası determinizmi doğrular.
"""
import threading

import pytest

from bridge import sync_broker
from bridge.fake_client import FakeSim, build_udp6
from bridge.protocol import ProtocolError, hello, ready
from bridge.sync_broker import LockstepCore

C_ADDR, N_ADDR = "fd00::202:2:2:2", "fd01::1"


def core(window=1000, link=1000, end=10_000):
    c = LockstepCore(window, link, end)
    c.register(hello("cooja", ["fd00::/64"]).body)
    c.register(hello("ns3", ["fd01::/64"]).body)
    return c


def pkt(src=C_ADDR, dst=N_ADDR, tag=b"x"):
    return build_udp6(src, dst, 8765, 9000, tag)


def step(c, ready_pkts):
    """Bir pencereyi kapat: ready_pkts = {client: [(t_tx, bytes)]}; sonraki pencerenin teslimlerini döndür."""
    for name in sorted(c.clients):
        c.on_ready(name, ready(name, c.until_us, ready_pkts.get(name, [])).body)
    c.advance_window()
    return c.deliveries_for_window()


# --------------------------------------------------------------------------- çekirdek: kayıt / yönlendirme
def test_register_rejects_wrong_proto_duplicate_name_and_same_prefix():
    c = LockstepCore(1000, 1000, 10_000)
    with pytest.raises(ProtocolError):
        c.register({"name": "x", "proto": 1, "prefixes": []})
    c.register(hello("cooja", ["fd00::/64"]).body)
    with pytest.raises(ProtocolError):
        c.register(hello("cooja", ["fd02::/64"]).body)
    with pytest.raises(ProtocolError):
        c.register(hello("ns3", ["fd00::/64"]).body)   # aynı önek


def test_longest_prefix_routing():
    c = LockstepCore(1000, 1000, 10_000)
    c.register(hello("wide", ["fd00::/16"]).body)
    c.register(hello("narrow", ["fd00:1::/64"]).body)
    import ipaddress
    assert c.route(ipaddress.IPv6Address("fd00:1::5")) == "narrow"
    assert c.route(ipaddress.IPv6Address("fd00:2::5")) == "wide"
    assert c.route(ipaddress.IPv6Address("2001:db8::1")) is None


def test_drops_multicast_noroute_loop_malformed():
    c = core()
    c.deliveries_for_window()
    nxt = step(c, {"cooja": [(10, pkt(dst="ff02::1:ff00:1")),   # multicast (ND)
                             (11, pkt(dst="2001:db8::1")),        # rota yok
                             (12, pkt(dst="fd00::203:3:3:3")),    # kendi öneki
                             (13, b"\x45" + b"\x00" * 50)]})      # IPv4
    s = c.stats
    assert (s.drop_multicast, s.drop_noroute, s.drop_loop, s.drop_malformed, s.forwarded) == (1, 1, 1, 1, 0)
    assert nxt == {"cooja": [], "ns3": []}


# --------------------------------------------------------------------------- çekirdek: zaman semantiği
def test_batched_delivery_at_window_boundary_with_link_delay():
    c = core(window=1000, link=1000)
    assert c.deliveries_for_window() == {"cooja": [], "ns3": []}
    nxt = step(c, {"cooja": [(250, pkt(tag=b"a")), (999, pkt(tag=b"b"))]})
    # pencere [1000,2000): t_rx = t_tx + L, hepsi bu pencerede ve >= pencere başı (Δ <= L)
    assert [(d["t_tx_us"], d["t_rx_us"]) for d in nxt["ns3"]] == [(250, 1250), (999, 1999)]
    assert nxt["cooja"] == [] and c.stats.late == 0
    assert nxt["ns3"][0]["src"] == C_ADDR and nxt["ns3"][0]["dst"] == N_ADDR


def test_packet_held_until_window_containing_t_rx_when_link_exceeds_window():
    c = core(window=1000, link=2500)
    c.deliveries_for_window()
    # step() mevcut pencereyi kapatır ve SONRAKİ pencerenin teslimlerini döndürür
    w1 = step(c, {"cooja": [(100, pkt())]})        # t_rx = 2600; teslimler [1000,2000)
    assert w1["ns3"] == [] and len(c.pending) == 1   # erken teslim yok, kuyrukta bekliyor
    w2 = step(c, {})                                 # teslimler [2000,3000)
    assert [d["t_rx_us"] for d in w2["ns3"]] == [2600] and c.stats.late == 0


def test_late_delivery_counted_when_window_exceeds_link():
    c = core(window=1000, link=200)
    c.deliveries_for_window()
    nxt = step(c, {"cooja": [(100, pkt())]})        # t_rx=300 < sonraki pencere başı 1000
    assert nxt["ns3"][0]["t_rx_us"] == 1000
    assert c.stats.late == 1 and c.stats.late_us_max == 700


def test_deterministic_order_independent_of_ready_arrival():
    def run(order):
        c = core()
        c.deliveries_for_window()
        bodies = {"cooja": ready("cooja", 1000, [(500, pkt(tag=b"c1")), (500, pkt(tag=b"c2"))]).body,
                  "ns3": ready("ns3", 1000, [(500, pkt(N_ADDR, C_ADDR, b"n1"))]).body}
        for name in order:
            c.on_ready(name, bodies[name])
        c.advance_window()
        return c.deliveries_for_window()
    assert run(["cooja", "ns3"]) == run(["ns3", "cooja"])
    d = run(["ns3", "cooja"])
    assert [x["data_hex"][-2:] for x in d["ns3"]] == [b"1".hex(), b"2".hex()]  # gönderen içi sıra korunur


def test_ready_validation():
    c = core()
    c.deliveries_for_window()
    with pytest.raises(ProtocolError):
        c.on_ready("cooja", ready("cooja", 999, []).body)               # yanlış t_us
    with pytest.raises(ProtocolError):
        c.on_ready("cooja", ready("cooja", 1000, [(1000, pkt())]).body)  # t_tx pencere dışında


def test_end_clamps_last_window_and_counts_undelivered():
    c = core(window=1000, link=1000, end=2500)
    c.deliveries_for_window()
    step(c, {"cooja": [(900, pkt())]})               # [1000,2000) teslim edilir
    step(c, {"cooja": [(1900, pkt())]})              # t_rx=2900 >= end
    assert c.until_us == 2500
    step(c, {})
    assert c.finished and c.stats.drop_end == 1 and c.stats.delivered == 1


# --------------------------------------------------------------------------- ZMQ entegrasyon
def _run_pair(tmp_path, tag, seed, window=1000, link=1000, end=200_000, jitter=700):
    ep = f"ipc://{tmp_path}/broker-{tag}.sock"
    trace = tmp_path / f"trace-{tag}.jsonl"
    result = {}
    b = threading.Thread(target=lambda: result.update(
        sync_broker.run(ep, ["cooja", "ns3"], window, link, end, trace=trace, recv_timeout_ms=5000)))
    cooja = FakeSim("cooja", "source", ["fd00::/64"], C_ADDR, N_ADDR, period_us=5000,
                    jitter_us=jitter, seed=seed)
    ns3 = FakeSim("ns3", "echo", ["fd01::/64"], N_ADDR, proc_us=137, seed=seed)
    ths = [b] + [threading.Thread(target=s.run, args=(ep, 5000)) for s in (cooja, ns3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=60)
        assert not t.is_alive()
    return result, cooja, ns3, trace.read_text()


def test_zmq_bidirectional_echo(tmp_path):
    r, cooja, ns3, _ = _run_pair(tmp_path, "bi", seed=3, jitter=0)
    assert r["ok"] and r["reason"] == "end" and r["t_us"] == 200_000
    tx = [e for e in cooja.log if e[0] == "tx"]
    echoes = [e for e in cooja.log if e[0] == "echo"]
    rx_at_ns3 = [e for e in ns3.log if e[0] == "rx"]
    assert len(tx) == 40                                # 1000, 6000, ..., 196000 us
    assert len(rx_at_ns3) == 40                         # cooja -> ns3 yönü eksiksiz
    assert len(echoes) == 40                            # ns3 -> cooja yönü eksiksiz (son echo 198137+1000 < end)
    assert {e[3] for e in echoes} == {2 * 1000 + 137}   # RTT = 2L + proc, tam
    assert r["stats"]["late"] == 0 and r["stats"]["drop_end"] == 0
    assert r["stats"]["forwarded"] == r["stats"]["delivered"] == 80


def test_zmq_runs_are_deterministic_for_same_seed(tmp_path):
    r1, c1, n1, t1 = _run_pair(tmp_path, "a", seed=7)
    r2, c2, n2, t2 = _run_pair(tmp_path, "b", seed=7)
    r3, c3, _, t3 = _run_pair(tmp_path, "c", seed=8)
    assert t1 and t1 == t2                               # broker teslim izi bayt-bayt aynı
    assert c1.log == c2.log and n1.log == n2.log         # istemci olay günlükleri aynı
    assert r1["stats"] == r2["stats"]
    assert t3 != t1 and c3.log != c1.log                 # farklı seed -> farklı (test anlamlı)


def test_zmq_client_bye_ends_run(tmp_path):
    import zmq
    ep = f"ipc://{tmp_path}/bye.sock"
    result = {}
    b = threading.Thread(target=lambda: result.update(
        sync_broker.run(ep, ["cooja", "ns3"], 1000, 1000, 10_000_000, recv_timeout_ms=5000)))
    b.start()
    ns3 = FakeSim("ns3", "echo", ["fd01::/64"], N_ADDR)
    tn = threading.Thread(target=ns3.run, args=(ep, 5000))
    tn.start()
    s = zmq.Context.instance().socket(zmq.DEALER)
    s.connect(ep)
    s.send(hello("cooja", ["fd00::/64"]).encode())
    s.RCVTIMEO = 5000
    s.recv()  # ilk ADVANCE
    from bridge.protocol import bye
    s.send(bye("user_stop").encode())
    b.join(10)
    tn.join(10)
    s.close(0)
    assert result["ok"] and result["reason"] == "client_bye:cooja:user_stop"


def test_udp6_checksum_valid():
    from bridge.fake_client import udp6_checksum_ok
    p = pkt(tag=b"odd-length-payload")
    assert udp6_checksum_ok(p)
    assert not udp6_checksum_ok(p[:-1] + bytes([p[-1] ^ 1]))
