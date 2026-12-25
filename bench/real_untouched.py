"""Report a bag-gap-doctor run on untouched real bags, one compact line per window.

Usage: python bench/real_untouched.py <bag-gap-doctor executable> <bag_dir> [<bag_dir> ...]

Runs ``<cli> report --json --quiet <bag>`` on each bag (the bag is only read) and prints a
summary line per bag followed by one line per multi-topic window. No ground truth is
involved: this only shows what the tool labels, and how many windows of each kind.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    cli = sys.argv[1]
    for raw in sys.argv[2:]:
        bag = Path(raw).resolve()
        t = time.perf_counter()
        res = subprocess.run([cli, "report", "--json", "--quiet", str(bag)], capture_output=True, text=True)
        wall = time.perf_counter() - t
        try:
            rep = json.loads(res.stdout)
        except ValueError:
            print(f"## {bag.name}\texit={res.returncode}\tPARSE ERROR {res.stderr[-200:]!r}")
            continue
        kinds: dict[str, int] = {}
        for w in rep.get("windows", []):
            kinds[w["kind"]] = kinds.get(w["kind"], 0) + 1
        print(
            f"## {bag.name}\texit={res.returncode}\twall={wall:.2f}s\tmsgs={rep.get('message_count')}"
            f"\tdur={rep.get('duration_s')}\tsummary={json.dumps(rep.get('summary'), separators=(',', ':'))}"
            f"\tmin_loss_duration_s={rep.get('min_loss_duration_s', 'n/a')}"
        )
        for w in rep.get("windows", []):
            if w["kind"] == "bursty_source":
                continue
            flags = ""
            if "in_startup" in w:
                flags = f"\tin_startup={w['in_startup']}\tbelow_min_loss_duration={w['below_min_loss_duration']}"
            print(
                f"  {w['kind']}\t[{w['start_s']:.3f}, {w['end_s']:.3f}]\tduration_s={w['duration_s']:.3f}"
                f"\tquiet={w.get('quiet_expected_active_topics')}/{w.get('expected_active_topics')}{flags}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
