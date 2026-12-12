"""Phase 1B host network bridge: tunslip6 `tun0` (Contiki, fd00::/64) <-> ns-3 TapBridge `tap-ns3` (fd01::/64).

The default design is routed; no NDP proxy is needed:
    TSCH node --RPL--> BR --SLIP--> tunslip6/tun0 --kernel fwd--> tap-ns3 ==TapBridge== STA ~~802.11ah~~ AP
    AP default route -> fd01::2 (host tap); host fd00::/64 -> tun0.

`--ndp-proxy ADDR...` is for the single-prefix variant (if the ns-3 side treats Contiki addresses as on-link):
the host sends Neighbor Advertisements on the relevant interface for the given addresses (proxy_ndp=1 + `ip -6 neigh add proxy`).

Commands require root/CAP_NET_ADMIN. `scripts/run_all.sh` runs them inside an isolated
user+network namespace opened with `unshare -rn`; the host network is untouched and sudo is not required.

    python3 -m bridge.tap_router plan                 # show commands
    python3 -m bridge.tap_router setup-tap --apply    # create tap-ns3 with STA MAC and assign address
    python3 -m bridge.tap_router routes --apply       # configure routes (+ ndp proxy) once tun0 is ready
    python3 -m bridge.tap_router teardown --apply
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import time


def cmds_setup_tap(a) -> list[str]:
    return [
        "sysctl -qw net.ipv6.conf.all.forwarding=1",
        f"ip tuntap add dev {a.tap} mode tap",
        # UseLocal: tap MAC == ns-3 STA MAC (otherwise the AP's AID/MAC table breaks)
        f"ip link set dev {a.tap} address {a.sta_mac}",
        f"ip link set dev {a.tap} mtu {a.mtu}",
        f"ip link set dev {a.tap} up",
        f"ip -6 addr add {a.tap_addr} dev {a.tap} nodad",
    ]


def cmds_routes(a) -> list[str]:
    c = [
        # tunslip6 assigns fd00::1/64 to tun0; write the route explicitly anyway (idempotent)
        f"ip -6 route replace {a.contiki_prefix} dev {a.tun}",
        f"ip -6 route replace {a.ns3_prefix} dev {a.tap}",
    ]
    if a.ndp_proxy:
        c += [f"sysctl -qw net.ipv6.conf.{a.tap}.proxy_ndp=1",
              f"sysctl -qw net.ipv6.conf.{a.tun}.proxy_ndp=1"]
        for addr in a.ndp_proxy:
            dev = a.tap if addr.startswith(a.contiki_prefix.split("::")[0]) else a.tun
            c.append(f"ip -6 neigh add proxy {addr} dev {dev}")
    return c


def cmds_teardown(a) -> list[str]:
    return [f"ip link del {a.tap}"]


def wait_iface(name: str, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if subprocess.run(["ip", "link", "show", name], capture_output=True).returncode == 0:
            return True
        time.sleep(0.2)
    return False


def run(cmds: list[str], apply: bool, tolerant: bool = False) -> int:
    rc = 0
    for c in cmds:
        print(("+ " if apply else "  ") + c, flush=True)
        if apply:
            r = subprocess.run(shlex.split(c))
            if r.returncode and not tolerant:
                rc = rc or r.returncode
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["plan", "setup-tap", "routes", "teardown"])
    ap.add_argument("--tun", default="tun0")
    ap.add_argument("--tap", default="tap-ns3")
    ap.add_argument("--sta-mac", default="02:00:00:00:00:01")
    ap.add_argument("--mtu", type=int, default=1500)
    ap.add_argument("--contiki-prefix", default="fd00::/64")
    ap.add_argument("--ns3-prefix", default="fd01::/64")
    ap.add_argument("--tap-addr", default="fd01::2/64")
    ap.add_argument("--ndp-proxy", nargs="*", default=[], metavar="ADDR")
    ap.add_argument("--wait-tun", type=float, default=30.0, help="routes: wait timeout for tun0 (s)")
    ap.add_argument("--apply", action="store_true", help="execute commands (root/CAP_NET_ADMIN)")
    a = ap.parse_args(argv)

    if a.action == "plan":
        for title, cs in (("setup-tap", cmds_setup_tap(a)), ("routes", cmds_routes(a)),
                          ("teardown", cmds_teardown(a))):
            print(f"# {title}")
            run(cs, False)
        return 0
    if a.action == "setup-tap":
        return run(cmds_setup_tap(a), a.apply)
    if a.action == "routes":
        if a.apply and not wait_iface(a.tun, a.wait_tun):
            print(f"! {a.tun} did not appear within {a.wait_tun}s (is tunslip6 connected?)", file=sys.stderr)
            return 3
        return run(cmds_routes(a), a.apply)
    return run(cmds_teardown(a), a.apply, tolerant=True)


if __name__ == "__main__":
    sys.exit(main())
