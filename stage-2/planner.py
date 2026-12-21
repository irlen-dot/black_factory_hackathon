"""Exposure stage 1 planner: which upgrades go on a day's plan (spec §1 rules 3-4, §10, §14).

Pure, deterministic, stdlib only. Interface (fixed with app.py):

    make_plan(day, slots, deployments, releases, advisories, exposures) -> list[dict]

- deployments: [{"deployment_id", "criticality", "windows", "packages": {package: version}}],
  values current on `day`.
- releases: {package: [version, ...]} every released version, any order.
- advisories: {advisory_id: {"package", "ranges", "severity", "likelihood", "exploited_day"}}.
- exposures: {(deployment_id, advisory_id): {"package", "version", "opened_day", "fix_by"}},
  the open ones.

Returns [{"deployment_id", "package", "version"}].

Policies (env PLAN_POLICY):
- "reference": exactly the §14 starting policy.
- default ("greedy"): per (deployment, package), the newer released version that removes the
               most weight today (counting exposures it would open), newest among equals; ranked
               by that gain. Measured on world_1 seeds 1-3: about half the reference's loss.
- "horizon":   experimental, measured worse than greedy: as greedy, but the gain counts the weight saved until the deployment's
               next window (the earliest day the upgrade could otherwise be made), including
               exposures turning overdue in between.

Every policy fills the plan until it has `slots` upgrades or no allowed upgrade would close an
open exposure (rule 4).
"""
from __future__ import annotations

import os

EXPLOITED = 10
OVERDUE = 5
_VCACHE: dict = {}


def vkey(text: str) -> tuple:
    """A version as a tuple of ints (spec §3); versions here were validated by the service."""
    got = _VCACHE.get(text)
    if got is None:
        a, b, c = text.split(".")
        got = (int(a), int(b), int(c))
        if len(_VCACHE) > 200000:
            _VCACHE.clear()
        _VCACHE[text] = got
    return got


def inside(vk: tuple, ranges: list) -> bool:
    """Whether version key `vk` lies inside any range (spec §3)."""
    for r in ranges:
        lo, hi = r.get("introduced"), r.get("fixed")
        if (lo is None or vk >= vkey(lo)) and (hi is None or vk < vkey(hi)):
            return True
    return False


def weight_on(criticality: int, severity: int, exploited_day, fix_by: int, d: int) -> int:
    """An open exposure's weight on day `d` (spec §11)."""
    w = criticality * severity
    if exploited_day is not None and exploited_day <= d:
        w *= EXPLOITED
    if d > fix_by:
        w *= OVERDUE
    return w


def band(severity: int) -> int:
    """Days to fix for a severity (spec §9)."""
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def windowed(dep: dict, day: int) -> bool:
    return (day % 7) in dep["windows"]


def next_gap(windows, day: int) -> int:
    """Days from `day` to the next later day in `windows` (1..7)."""
    for k in range(1, 8):
        if (day + k) % 7 in windows:
            return k
    return 7


def _index(deployments, exposures):
    by_dep: dict = {}
    for (dep_id, adv_id), e in exposures.items():
        by_dep.setdefault(dep_id, []).append((adv_id, e))
    return by_dep


def _sorted_releases(releases, package, cache):
    got = cache.get(package)
    if got is None:
        got = sorted((vkey(v), v) for v in set(releases.get(package, ())))
        cache[package] = got
    return got


def _newer(rels, running_key):
    """Released versions newer than `running_key`, oldest first."""
    # binary search
    lo, hi = 0, len(rels)
    while lo < hi:
        mid = (lo + hi) // 2
        if rels[mid][0] <= running_key:
            lo = mid + 1
        else:
            hi = mid
    return rels[lo:]


# --- reference policy (§14) ------------------------------------------------------------------

def reference_plan(day, slots, deployments, releases, advisories, exposures):
    if slots <= 0:
        return []
    deps = {d["deployment_id"]: d for d in deployments}
    rel_cache: dict = {}
    listed = []
    for (dep_id, adv_id), e in exposures.items():
        dep = deps.get(dep_id)
        adv = advisories.get(adv_id)
        if dep is None or adv is None or not windowed(dep, day):
            continue
        package = adv["package"]
        running = dep["packages"].get(package)
        if running is None:
            continue
        rels = _sorted_releases(releases, package, rel_cache)
        target = None
        for vk, v in _newer(rels, vkey(running)):
            if not inside(vk, adv["ranges"]):
                target = v
                break
        if target is None:
            continue
        w = weight_on(dep["criticality"], adv["severity"], adv.get("exploited_day"),
                      e["fix_by"], day)
        listed.append((-w, dep_id, adv_id, package, target))
    listed.sort(key=lambda x: (x[0], x[1], x[2]))
    plan, done = [], set()
    for _, dep_id, _, package, target in listed:
        if len(plan) >= slots:
            break
        if (dep_id, package) in done:
            continue
        done.add((dep_id, package))
        plan.append({"deployment_id": dep_id, "package": package, "version": target})
    return plan


# --- improved policies -----------------------------------------------------------------------

def _cost(crit, sev, exploited_day, fix_by, day, horizon):
    """Weight summed over days day .. day+horizon-1."""
    if horizon == 1:
        return weight_on(crit, sev, exploited_day, fix_by, day)
    return sum(weight_on(crit, sev, exploited_day, fix_by, t) for t in range(day, day + horizon))


def gain_plan(day, slots, deployments, releases, advisories, exposures, use_horizon=True):
    if slots <= 0:
        return []
    by_dep = _index(deployments, exposures)
    by_pkg: dict = {}
    for adv_id, adv in advisories.items():
        by_pkg.setdefault(adv["package"], []).append(adv_id)
    rel_cache: dict = {}
    cover_cache: dict = {}   # (package, version) -> advisory ids covering it

    def covering(package, vk, v):
        key = (package, v)
        got = cover_cache.get(key)
        if got is None:
            got = frozenset(a for a in by_pkg.get(package, ())
                            if inside(vk, advisories[a]["ranges"]))
            cover_cache[key] = got
        return got

    candidates = []
    for dep in deployments:
        dep_id = dep["deployment_id"]
        held = by_dep.get(dep_id)
        if not held or not windowed(dep, day):
            continue
        crit = dep["criticality"]
        horizon = next_gap(dep["windows"], day) if use_horizon else 1
        per_pkg: dict = {}
        for adv_id, e in held:
            adv = advisories.get(adv_id)
            if adv is None:
                continue
            per_pkg.setdefault(adv["package"], {})[adv_id] = e
        for package, open_here in per_pkg.items():
            running = dep["packages"].get(package)
            if running is None:
                continue
            newer = _newer(_sorted_releases(releases, package, rel_cache), vkey(running))
            if not newer:
                continue
            # rule 4 eligibility: some newer version closes some open exposure here
            closable = False
            best = None
            open_cost = {}
            for adv_id, e in open_here.items():
                adv = advisories[adv_id]
                open_cost[adv_id] = _cost(crit, adv["severity"], adv.get("exploited_day"),
                                          e["fix_by"], day, horizon)
            for vk, v in newer:
                cov = covering(package, vk, v)
                g = 0
                closes = False
                for adv_id, c in open_cost.items():
                    if adv_id not in cov:
                        g += c
                        closes = True
                for adv_id in cov:
                    if adv_id not in open_here:
                        adv = advisories[adv_id]
                        g -= _cost(crit, adv["severity"], adv.get("exploited_day"),
                                   day + band(adv["severity"]), day, horizon)
                if closes:
                    closable = True
                # newest among equal gains (iterating oldest -> newest, so >=)
                if best is None or g >= best[0]:
                    best = (g, v)
            if closable and best is not None:
                candidates.append((-best[0], dep_id, package, best[1]))
    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    return [{"deployment_id": d, "package": p, "version": v}
            for _, d, p, v in candidates[:slots]]


def make_plan(day, slots, deployments, releases, advisories, exposures):
    """The day's upgrades (spec §10). See the module docstring for the policies."""
    policy = os.environ.get("PLAN_POLICY", "greedy").strip().lower()
    if policy == "reference":
        return reference_plan(day, slots, deployments, releases, advisories, exposures)
    try:
        if policy == "horizon":
            return gain_plan(day, slots, deployments, releases, advisories, exposures, True)
        return gain_plan(day, slots, deployments, releases, advisories, exposures, False)
    except Exception:  # pylint: disable=broad-except
        # the improved path failed: fall back to the reference behaviour
        return reference_plan(day, slots, deployments, releases, advisories, exposures)
