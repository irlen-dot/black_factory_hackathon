"""Offline comparison of planner policies on world_1 quarters (no HTTP service needed).

Replays a quarter the way world_1.World does (feed, changes, own deploys, scan of every
change, the day's plan carried out, loss of what holds after the plan), but calls
planner.make_plan directly with what the service would know. Also checks rules 3 and 4.

usage: python tools/compare_policies.py [--world PATH_TO_world_1.py] [--seeds 1,2,3] [--largest]
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import planner  # noqa: E402

DEFAULT_WORLD = ("C:/Users/1/df-run/starfield-buildathon-2026/challenges/exposure/test/"
                 "world_1.py")


def load_world(path):
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ImportError:
            stub = types.ModuleType("httpx")
            stub.Response = object
            stub.Client = object
            sys.modules["httpx"] = stub
    spec = importlib.util.spec_from_file_location("world_1", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["world_1"] = mod
    spec.loader.exec_module(mod)
    return mod


def play(w, quarter, policy):
    os.environ["PLAN_POLICY"] = policy
    reset = quarter["reset"]
    deps = {d["deployment_id"]: {"deployment_id": d["deployment_id"],
                                 "criticality": d["criticality"],
                                 "windows": list(d["windows"])}
            for d in reset["deployments"]}
    truth = {d: dict(quarter["initial"].get(d, {})) for d in deps}
    releases: dict = {}
    advisories: dict = {}
    by_pkg: dict = {}
    svc_open: dict = {}      # (d, a) -> opened_day, service view (pre-plan truth)
    began: dict = {}
    loss, worst, upgrades_total = 0, 0.0, 0

    def holding(d, running):
        out = {}
        for p, v in running.items():
            for a in by_pkg.get(p, ()):
                if w.inside(v, advisories[a]["ranges"]):
                    out[a] = (p, v)
        return out

    for day, events in enumerate(quarter["days"]):
        for r in events["releases"]:
            releases.setdefault(r["package"], []).append(r["version"])
        for a in events["advisories"]:
            advisories[a["advisory_id"]] = {"package": a["package"], "ranges": a["ranges"],
                                            "severity": a["severity"],
                                            "likelihood": a["likelihood"],
                                            "exploited_day": None}
            by_pkg.setdefault(a["package"], []).append(a["advisory_id"])
        for a in events["exploited"]:
            advisories[a]["exploited_day"] = day
        for c in events.get("changes", ()):
            row = deps[c["deployment_id"]]
            for k in ("criticality", "windows"):
                if k in c:
                    row[k] = list(c[k]) if k == "windows" else c[k]
        for ch in events["deploys"]:
            run = truth[ch["deployment_id"]]
            for p, v in ch["packages"].items():
                if v is None:
                    run.pop(p, None)
                else:
                    run[p] = v
        # service view = truth now (scanner reports every change before the plan)
        exposures, now_open = {}, {}
        for d, run in truth.items():
            for a, (p, v) in holding(d, run).items():
                opened = svc_open.get((d, a), day)
                now_open[(d, a)] = opened
                exposures[(d, a)] = {"package": p, "version": v, "opened_day": opened,
                                     "fix_by": w.fix_by(opened, advisories[a]["severity"])}
        svc_open = now_open
        dep_list = [{**row, "packages": dict(truth[d])} for d, row in sorted(deps.items())]
        slots = events["slots"]
        t0 = time.perf_counter()
        plan = planner.make_plan(day, slots, dep_list, releases, advisories, exposures)
        worst = max(worst, time.perf_counter() - t0)
        # rule 3
        assert len(plan) <= slots, (day, len(plan), slots)
        done = set()
        for u in plan:
            d, p, v = u["deployment_id"], u["package"], u["version"]
            assert day % 7 in deps[d]["windows"], (day, u)
            assert p in truth[d], (day, u)
            assert v in releases[p] and w.version(v) > w.version(truth[d][p]), (day, u)
            assert (d, p) not in done, (day, u)
            done.add((d, p))
        # rule 4
        if len(plan) < slots:
            for (d, a), e in exposures.items():
                if (d, e["package"]) in done or day % 7 not in deps[d]["windows"]:
                    continue
                for v in releases[e["package"]]:
                    if w.version(v) > w.version(e["version"]) and \
                            not w.inside(v, advisories[a]["ranges"]):
                        raise AssertionError(f"rule 4 day {day}: {d} {a} closable by {v}")
        for u in plan:
            truth[u["deployment_id"]][u["package"]] = u["version"]
        upgrades_total += len(plan)
        held = [(d, a) for d, run in truth.items() for a in holding(d, run)]
        began = {pair: began.get(pair, day) for pair in held}
        for d, a in held:
            adv = advisories[a]
            loss += w.weight(deps[d]["criticality"], adv["severity"], adv["exploited_day"],
                             day, w.fix_by(began[(d, a)], adv["severity"]))
    return loss, worst, upgrades_total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--world", default=DEFAULT_WORLD)
    ap.add_argument("--seeds", default="1,2,3,4,5")
    ap.add_argument("--largest", action="store_true")
    ap.add_argument("--policies", default="reference,greedy,horizon")
    args = ap.parse_args()
    w = load_world(args.world)
    policies = args.policies.split(",")
    for seed in [int(s) for s in args.seeds.split(",")]:
        kw = w.largest() if args.largest else {}
        q = w.make_quarter(seed, **kw)
        row = []
        for pol in policies:
            loss, worst, n = play(w, q, pol)
            row.append(f"{pol}={loss} (max {worst*1000:.0f} ms, {n} upg)")
        print(f"seed {seed}{' largest' if args.largest else ''}: " + "  ".join(row), flush=True)


if __name__ == "__main__":
    main()
