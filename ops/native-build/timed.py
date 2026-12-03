#!/usr/bin/env python3
"""Run a command and write resource usage JSON (wall, user, sys, peak RSS of the largest child) to --out.
Usage: timed.py --out usage.json -- cmd args...  (stdlib only; no /usr/bin/time needed)"""
import argparse, json, os, resource, subprocess, sys, time

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    t0 = time.time()
    r = subprocess.run(cmd)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    json.dump({"command": cmd, "returncode": r.returncode, "wall_seconds": round(time.time() - t0, 1),
               "user_seconds": round(ru.ru_utime, 1), "sys_seconds": round(ru.ru_stime, 1),
               "peak_rss_kib_largest_child": ru.ru_maxrss}, open(a.out, "w"), indent=2)
    return r.returncode

if __name__ == "__main__":
    sys.exit(main())
