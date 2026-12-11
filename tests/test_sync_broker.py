"""sync_broker lockstep davranışı: iki sahte istemci, 3 pencere, PKT yönlendirme."""
import threading

import zmq

from bridge import sync_broker
from bridge.protocol import ADVANCE, BYE, HELLO, PKT, READY, Msg

ADDR = "tcp://127.0.0.1:55991"


def client(name, log, send_pkt=False):
    s = zmq.Context.instance().socket(zmq.DEALER)
    s.connect(ADDR)
    s.send(Msg(HELLO, {"name": name}).encode())
    while True:
        m = Msg.decode(s.recv())
        log.append((m.type, m.body))
        if m.type == ADVANCE:
            if send_pkt and m.body["until_us"] == 1000:
                s.send(Msg(PKT, {"name": name, "id": 7}).encode())
            s.send(Msg(READY, {"name": name, "t_us": m.body["until_us"]}).encode())
        elif m.type == BYE:
            s.close()
            return


def test_lockstep():
    a, b = [], []
    t = threading.Thread(target=sync_broker.run, args=(ADDR, ["cooja", "ns3"], 1000, 3000))
    t.start()
    ca = threading.Thread(target=client, args=("cooja", a, True))
    cb = threading.Thread(target=client, args=("ns3", b))
    ca.start(); cb.start()
    for th in (t, ca, cb):
        th.join(timeout=10)
        assert not th.is_alive()
    adv = lambda log: [x[1]["until_us"] for x in log if x[0] == ADVANCE]
    assert adv(a) == adv(b) == [1000, 2000, 3000]
    assert any(x[0] == PKT and x[1]["id"] == 7 for x in b)
    assert a[-1][0] == b[-1][0] == BYE
