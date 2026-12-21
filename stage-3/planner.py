"""Exposure stage 2 planner: which upgrades go on a day's plan.

Pure, deterministic, stdlib only (plus versions.py). Interface (fixed with app.py):

    make_plan(day, slots, deployments, releases, advisories, exposures) -> list[dict]

- deployments: [{"deployment_id", "criticality", "windows", "frozen": bool,
                 "packages": {(ecosystem, package): version_text}}], values current on `day`.
- releases: {(ecosystem, package): [version text as released, ...]}, yanked ones removed.
- advisories: {advisory_id: {"ecosystem", "package", "ranges", "severity", "likelihood",
               "exploited_day"}}.
- exposures: {(deployment_id, advisory_id): {"ecosystem", "package", "version", "opened_day",
              "fix_by"}}, the open ones.

Returns [{"deployment_id", "ecosystem", "package", "version"}], `version` as released.

Slots (stage 2, "Plans"): each `plain` upgrade takes a slot; the upgrades of one package of
another ecosystem to the same version take one slot together.

Policies (env PLAN_POLICY):
- "reference": exactly the stage-2 starting policy.
- default ("greedy"): per (deployment, package) the newer release that removes the most weight
  today (counting exposures it would open), newest among equals. Plain pairs and non-plain
  groups (package, version) are ranked by the weight they remove per slot; once slots are
  used, further deployments join versions already on the plan for free when that helps.
Both fill until the slots are used or no allowed upgrade would close an open exposure.
"""
from __future__ import annotations

import os

from versions import order

EXPLOITED = 10
OVERDUE = 5


def weight_on(criticality, severity, exploited_day, fix_by, d):
    w = criticality * severity
    if exploited_day is not None and exploited_day <= d:
        w *= EXPLOITED
    if d > fix_by:
        w *= OVERDUE
    return w


def band(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def inside(eco, vk, ranges):
    for r in ranges:
        lo, hi = r.get("introduced"), r.get("fixed")
        if (lo is None or vk >= order(eco, lo)) and (hi is None or vk < order(eco, hi)):
            return True
    return False


def allowed_today(dep, day):
    return (day % 7) in dep["windows"] and not dep.get("frozen")


class _Releases:
    def __init__(self, releases):
        self.releases = releases
        self.cache = {}

    def sorted(self, key):
        got = self.cache.get(key)
        if got is None:
            eco = key[0]
            got = sorted(((order(eco, v), v) for v in set(self.releases.get(key, ()))),
                         key=lambda x: x[0])
            self.cache[key] = got
        return got

    def newer(self, key, running):
        eco = key[0]
        rk = order(eco, running)
        return [(vk, v) for vk, v in self.sorted(key) if rk < vk]


# --- reference policy (stage 2, "A starting policy") -----------------------------------------

def reference_plan(day, slots, deployments, releases, advisories, exposures):
    deps = {d["deployment_id"]: d for d in deployments}
    rel = _Releases(releases)
    listed = []
    for (dep_id, adv_id), e in exposures.items():
        dep = deps.get(dep_id)
        adv = advisories.get(adv_id)
        if dep is None or adv is None or not allowed_today(dep, day):
            continue
        key = (adv["ecosystem"], adv["package"])
        running = dep["packages"].get(key)
        if running is None:
            continue
        closers = [(vk, v) for vk, v in rel.newer(key, running)
                   if not inside(key[0], vk, adv["ranges"])]
        if not closers:
            continue
        w = weight_on(dep["criticality"], adv["severity"], adv.get("exploited_day"),
                      e["fix_by"], day)
        listed.append((-w, dep_id, adv_id, key, closers))
    listed.sort(key=lambda x: (x[0], x[1], x[2]))
    plan, done, groups, taken = [], set(), set(), 0
    for _, dep_id, _, key, closers in listed:
        if (dep_id, key) in done:
            continue
        for vk, v in closers:              # oldest first
            if key[0] == "plain":
                cost = 1
            else:
                cost = 0 if (key, vk) in groups else 1
            if taken + cost <= slots:
                taken += cost
                if key[0] != "plain":
                    groups.add((key, vk))
                done.add((dep_id, key))
                plan.append({"deployment_id": dep_id, "ecosystem": key[0],
                             "package": key[1], "version": v})
                break
    return plan


# --- improved policy --------------------------------------------------------------------------

def greedy_plan(day, slots, deployments, releases, advisories, exposures):
    rel = _Releases(releases)
    by_pkg = {}
    for adv_id, adv in advisories.items():
        by_pkg.setdefault((adv["ecosystem"], adv["package"]), []).append(adv_id)
    by_dep = {}
    for (dep_id, adv_id), e in exposures.items():
        by_dep.setdefault(dep_id, []).append(adv_id)
    cover_cache = {}

    def covering(key, vk, v):
        ck = (key, v)
        got = cover_cache.get(ck)
        if got is None:
            got = frozenset(a for a in by_pkg.get(key, ())
                            if inside(key[0], vk, advisories[a]["ranges"]))
            cover_cache[ck] = got
        return got

    # pair -> {"best": (gain, vk, v), "gains": {vk: (gain, v)}}
    pairs = {}
    for dep in deployments:
        dep_id = dep["deployment_id"]
        held = by_dep.get(dep_id)
        if not held or not allowed_today(dep, day):
            continue
        crit = dep["criticality"]
        per_pkg = {}
        for adv_id in held:
            adv = advisories.get(adv_id)
            if adv is None:
                continue
            per_pkg.setdefault((adv["ecosystem"], adv["package"]), []).append(adv_id)
        for key, open_ids in per_pkg.items():
            running = dep["packages"].get(key)
            if running is None:
                continue
            newer = rel.newer(key, running)
            if not newer:
                continue
            open_cost = {}
            for adv_id in open_ids:
                adv = advisories[adv_id]
                open_cost[adv_id] = weight_on(crit, adv["severity"], adv.get("exploited_day"),
                                              exposures[(dep_id, adv_id)]["fix_by"], day)
            open_set = set(open_ids)
            gains, best, closable = {}, None, False
            for vk, v in newer:
                cov = covering(key, vk, v)
                g = 0
                for adv_id, c in open_cost.items():
                    if adv_id not in cov:
                        g += c
                        closable = True
                for adv_id in cov:
                    if adv_id not in open_set:
                        adv = advisories[adv_id]
                        g -= weight_on(crit, adv["severity"], adv.get("exploited_day"),
                                       day + band(adv["severity"]), day)
                gains[vk] = (g, v)
                if best is None or g >= best[0]:
                    best = (g, vk, v)
            if closable:
                pairs[(dep_id, key)] = {"best": best, "gains": gains}

    # items: plain pairs (one slot each) and non-plain groups (package, version) of the pairs
    # that prefer that version
    items = []
    groups = {}
    for (dep_id, key), info in pairs.items():
        g, vk, v = info["best"]
        if key[0] == "plain":
            items.append((-g, 0, dep_id, key, vk, v, [(dep_id, g, v)]))
        else:
            groups.setdefault((key, vk), []).append((dep_id, g, v))
    for (key, vk), members in groups.items():
        total = sum(g for _, g, _ in members)
        members.sort(key=lambda m: m[0])
        items.append((-total, 1, members[0][0], key, vk, members[0][2], members))
    items.sort(key=lambda x: (x[0], x[1], x[2], x[3]))

    plan, done, opened, taken = [], set(), {}, 0
    for _, _, _, key, vk, v, members in items:
        if taken >= slots:
            break
        taken += 1
        if key[0] != "plain":
            opened[(key, vk)] = v
        for dep_id, _, mv in members:
            done.add((dep_id, key))
            plan.append({"deployment_id": dep_id, "ecosystem": key[0], "package": key[1],
                         "version": mv})
    # free riders: unplanned pairs join a version already on the plan when it removes weight
    if opened:
        for (dep_id, key), info in sorted(pairs.items()):
            if (dep_id, key) in done or key[0] == "plain":
                continue
            choice = None
            for vk, (g, v) in info["gains"].items():
                if (key, vk) in opened and g > 0 and (choice is None or g > choice[0]
                                                       or (g == choice[0] and vk > choice[1])):
                    choice = (g, vk, v)
            if choice is not None:
                done.add((dep_id, key))
                plan.append({"deployment_id": dep_id, "ecosystem": key[0], "package": key[1],
                             "version": opened[(key, choice[1])]})
    return plan


def make_plan(day, slots, deployments, releases, advisories, exposures):
    """The day's upgrades (stage 2). See the module docstring for the policies."""
    policy = os.environ.get("PLAN_POLICY", "greedy").strip().lower()
    if policy == "reference":
        return reference_plan(day, slots, deployments, releases, advisories, exposures)
    try:
        return greedy_plan(day, slots, deployments, releases, advisories, exposures)
    except Exception:  # pylint: disable=broad-except
        return reference_plan(day, slots, deployments, releases, advisories, exposures)
