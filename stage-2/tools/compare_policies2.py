"""Offline comparison of stage-2 planner policies on world_2 quarters (no HTTP service).

Replays a quarter as world_2.World does (feed incl. yanks and freezes, changes, own deploys,
a scan of every change, the plan carried out, loss of what holds after the plan) and calls
planner.make_plan directly. Checks rules 3 and 4 with slots counted as in stage 2.

usage: python tools/compare_policies2.py [--seeds 1,2,3] [--largest] [--policies reference,greedy]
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
from versions import order  # noqa: E402

TEST = "C:/Users/1/df-run/starfield-buildathon-2026/challenges/exposure/test/"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def worlds(test_dir):
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ImportError:
            stub = types.ModuleType("httpx")
            stub.Response = object
            stub.Client = object
            sys.modules["httpx"] = stub
    w1 = load("world_1", test_dir + "world_1.py")
    w2 = load("world_2", test_dir + "world_2.py")
    return w1, w2


def k(row):
    return (row.get("ecosystem", "plain"), row["package"])


def play(w1, w2, quarter, policy):
    os.environ["PLAN_POLICY"] = policy
    reset = quarter["reset"]
    deps = {d["deployment_id"]: {"deployment_id": d["deployment_id"],
                                 "criticality": d["criticality"],
                                 "windows": list(d["windows"])}
            for d in reset["deployments"]}
    truth = {d: {tuple(p.split("/")): v for p, v in quarter["initial"].get(d, {}).items()}
             for d in deps}
    releases, yanked, frozen = {}, {}, {}
    advisories, by_pkg = {}, {}
    svc_open, began = {}, {}
    loss, worst, n_up = 0, 0.0, 0

    def covered(key, v, ranges):
        return w2.inside(key[0], v, ranges)

    def holding(running):
        out = {}
        for key, v in running.items():
            for a in by_pkg.get(key, ()):
                if covered(key, v, advisories[a]["ranges"]):
                    out[a] = (key, v)
        return out

    for day, ev in enumerate(quarter["days"]):
        for r in ev["releases"]:
            releases.setdefault(k(r), []).append(r["version"])
        for a in ev["advisories"]:
            advisories[a["advisory_id"]] = {"ecosystem": a.get("ecosystem", "plain"),
                                            "package": a["package"], "ranges": a["ranges"],
                                            "severity": a["severity"],
                                            "likelihood": a["likelihood"], "exploited_day": None}
            by_pkg.setdefault(k(a), []).append(a["advisory_id"])
        for a in ev["exploited"]:
            advisories[a]["exploited_day"] = day
        for y in ev.get("yanks", ()):
            yanked.setdefault(k(y), []).append(y["version"])
        for f in ev.get("freezes", ()):
            frozen.setdefault(f["deployment_id"], []).append((f["from"], f["until"]))
        for c in ev.get("changes", ()):
            row = deps[c["deployment_id"]]
            for f in ("criticality", "windows"):
                if f in c:
                    row[f] = list(c[f]) if f == "windows" else c[f]
        for ch in ev["deploys"]:
            run = truth[ch["deployment_id"]]
            for p, v in ch["packages"].items():
                key = tuple(p.split("/"))
                if v is None:
                    run.pop(key, None)
                else:
                    run[key] = v
        exposures, now_open = {}, {}
        for d, run in truth.items():
            for a, (key, v) in holding(run).items():
                opened = svc_open.get((d, a), day)
                now_open[(d, a)] = opened
                exposures[(d, a)] = {"ecosystem": key[0], "package": key[1], "version": v,
                                     "opened_day": opened,
                                     "fix_by": w1.fix_by(opened, advisories[a]["severity"])}
        svc_open = now_open

        def is_frozen(d):
            return any(s <= day <= u for s, u in frozen.get(d, ()))

        avail = {key: [v for v in vs if not any(order(key[0], v) == order(key[0], y)
                                                 for y in yanked.get(key, ()))]
                 for key, vs in releases.items()}
        dep_list = [{**row, "frozen": is_frozen(d), "packages": dict(truth[d])}
                    for d, row in sorted(deps.items())]
        slots = ev["slots"]
        t0 = time.perf_counter()
        plan = planner.make_plan(day, slots, dep_list, avail, advisories, exposures)
        worst = max(worst, time.perf_counter() - t0)
        done = set()
        for u in plan:
            d, key, v = u["deployment_id"], k(u), u["version"]
            assert day % 7 in deps[d]["windows"] and not is_frozen(d), (day, u)
            assert key in truth[d], (day, u)
            assert v in avail.get(key, ()), (day, u)
            assert order(key[0], v) > order(key[0], truth[d][key]), (day, u)
            assert (d, key) not in done, (day, u)
            done.add((d, key))
        cost = len({(u["ecosystem"], u["package"], order(u["ecosystem"], u["version"]))
                    for u in plan if u["ecosystem"] != "plain"}) + \
            sum(u["ecosystem"] == "plain" for u in plan)
        assert cost <= slots, (day, cost, slots)
        if cost < slots:
            for (d, a), e in exposures.items():
                key = (e["ecosystem"], e["package"])
                if (d, key) in done or day % 7 not in deps[d]["windows"] or is_frozen(d):
                    continue
                for v in avail.get(key, ()):
                    if order(key[0], v) > order(key[0], e["version"]) and \
                            not covered(key, v, advisories[a]["ranges"]):
                        raise AssertionError(f"rule 4 day {day}: {d} {a} closable by {v}")
        for u in plan:
            truth[u["deployment_id"]][k(u)] = u["version"]
        n_up += len(plan)
        held = [(d, a) for d, run in truth.items() for a in holding(run)]
        began = {pair: began.get(pair, day) for pair in held}
        for d, a in held:
            adv = advisories[a]
            loss += w1.weight(deps[d]["criticality"], adv["severity"], adv["exploited_day"],
                              day, w1.fix_by(began[(d, a)], adv["severity"]))
    return loss, worst, n_up


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-dir", default=TEST)
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--largest", action="store_true")
    ap.add_argument("--policies", default="reference,greedy")
    args = ap.parse_args()
    w1, w2 = worlds(args.test_dir)
    for seed in [int(s) for s in args.seeds.split(",")]:
        kw = w1.largest() if args.largest else {}
        q = w2.make_quarter(seed, **kw)
        row = []
        for pol in args.policies.split(","):
            loss, worst, n = play(w1, w2, q, pol)
            row.append(f"{pol}={loss} (max {worst * 1000:.0f} ms, {n} upg)")
        print(f"seed {seed}{' largest' if args.largest else ''}: " + "  ".join(row), flush=True)


if __name__ == "__main__":
    main()
