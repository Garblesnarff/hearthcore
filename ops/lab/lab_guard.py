#!/usr/bin/env python3
"""Refuse anything that could touch production. Stdlib only. Used by every ops/lab script.

A target is allowed only if: host is loopback or a name starting `hc-lab-`; database name starts `lab_`;
port is in the lab range 33300-33399. Production-like names (acore_*, ac-*, the Acer LAN 192.168.*, port 3306, 8787) are refused
even if they also satisfy the rules above (defence in depth). Exit 2 = refused.
"""
from __future__ import annotations
import ipaddress, re, sys

LAB_PORTS = range(33300, 33400)
PROD_NAME = re.compile(r"^(acore_|ac-|acer)", re.I)


def check(host: str, port: int, database: str) -> list[str]:
    bad: list[str] = []
    h = host.strip().lower()
    try:
        ip = ipaddress.ip_address(h)
        if not ip.is_loopback:
            bad.append(f"host {host} is not loopback")
    except ValueError:
        if not h.startswith("hc-lab-") and h != "localhost":
            bad.append(f"host {host} is not loopback and does not start with hc-lab-")
    if PROD_NAME.match(h):
        bad.append(f"host {host} looks like production")
    if port not in LAB_PORTS:
        bad.append(f"port {port} is outside the lab range 33300-33399 (3306/8787 are production)")
    if not database.startswith("lab_"):
        bad.append(f"database {database!r} does not start with lab_")
    if PROD_NAME.match(database):
        bad.append(f"database {database!r} looks like production")
    return bad


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: lab_guard.py HOST PORT DATABASE", file=sys.stderr)
        return 2
    try:
        port = int(argv[2])
    except ValueError:
        print("port must be an integer", file=sys.stderr)
        return 2
    bad = check(argv[1], port, argv[3])
    for b in bad:
        print("REFUSED:", b, file=sys.stderr)
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
