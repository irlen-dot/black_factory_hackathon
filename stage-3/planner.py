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


# --- stage 3: requirements (rule 3 third sentence, rule 4 with sets) ------------------------

def holds(dep_key, v, wanted):
    return v is not None and inside(dep_key[0], order(dep_key[0], v), [wanted])


class _Plan3:
    """A plan under construction with stage-3 rule 3 (requirements) and slot counting."""

    def __init__(self, day, slots, deployments, releases, advisories, exposures, requires):
        self.day, self.slots = day, slots
        self.deps = {d["deployment_id"]: d for d in deployments}
        self.rel = _Releases(releases)
        self.advisories, self.exposures = advisories, exposures
        self.req = {}
        for key, lst in (requires or {}).items():
            eco = key[0]
            m = {}
            for text, reqs in lst:
                try:
                    m[order(eco, text)] = [((eco, r["package"]), r["range"]) for r in reqs]
                except (ValueError, KeyError, TypeError):
                    continue
            self.req[key] = m
        self.plan, self.done, self.groups, self.taken = [], set(), set(), 0
        self.moved = {}
        self.dep_ver, self.group_ver = {}, {}

    def needs(self, key, v):
        m = self.req.get(key)
        if not m:
            return ()
        return m.get(order(key[0], v), ())

    def allowed(self, dep_id):
        dep = self.deps.get(dep_id)
        return dep is not None and allowed_today(dep, self.day)

    def cost(self, extra):
        c, seen = 0, set()
        for key, v in extra.items():
            if key[0] == "plain":
                c += 1
            else:
                g = (key, order(key[0], v))
                if g not in self.groups and g not in seen:
                    seen.add(g)
                    c += 1
        return c

    def broken(self, dep_id, extra):
        running = dict(self.deps[dep_id]["packages"])
        moved = set()
        for key, v in self.moved.get(dep_id, {}).items():
            running[key] = v
            moved.add(key)
        for key, v in extra.items():
            running[key] = v
            moved.add(key)
        for key, v in running.items():
            for dep_key, wanted in self.needs(key, v):
                if (key in moved or dep_key in moved) and \
                        not holds(dep_key, running.get(dep_key), wanted):
                    return key, dep_key, wanted
        return None

    def fits(self, dep_id, extra):
        return self.taken + self.cost(extra) <= self.slots and self.broken(dep_id, extra) is None

    def stamp(self, dep_id):
        """Changes when what dep_id may add can grow: its own upgrades, or a new shared
        version of one of its packages. Slots only shrink otherwise."""
        return (self.dep_ver.get(dep_id, 0),
                sum(self.group_ver.get(k, 0) for k in self.deps[dep_id]["packages"]))

    def add(self, dep_id, extra):
        self.dep_ver[dep_id] = self.dep_ver.get(dep_id, 0) + 1
        self.taken += self.cost(extra)
        for key, v in sorted(extra.items()):
            if key[0] != "plain":
                self.groups.add((key, order(key[0], v)))
                self.group_ver[key] = self.group_ver.get(key, 0) + 1
            self.done.add((dep_id, key))
            self.moved.setdefault(dep_id, {})[key] = v
            self.plan.append({"deployment_id": dep_id, "ecosystem": key[0], "package": key[1],
                              "version": v})

    def newer(self, dep_id, key):
        running = self.deps[dep_id]["packages"]
        if (dep_id, key) in self.done or key not in running:
            return []
        return [v for _, v in self.rel.newer(key, running[key])]

    def closers(self, dep_id, adv_id):
        adv = self.advisories[adv_id]
        key = (adv["ecosystem"], adv["package"])
        running = self.deps[dep_id]["packages"].get(key)
        if running is None:
            return key, []
        return key, [v for vk, v in self.rel.newer(key, running)
                     if not inside(key[0], vk, adv["ranges"])]

    def find_set(self, dep_id, key, targets, limit=None):
        """A set of upgrades of dep_id (key -> version) that rule 3 lets join the plan and
        that moves `key` to one of `targets`; mirrors the simulator's exact search."""
        seen = set()

        def search(chosen):
            fz = frozenset(chosen.items())
            if fz in seen:
                return None
            seen.add(fz)
            if limit is not None and len(chosen) > limit:
                return None
            if self.taken + self.cost(chosen) > self.slots:
                return None
            problem = self.broken(dep_id, chosen)
            if problem is None:
                return dict(chosen)
            holder, dep_key, wanted = problem
            options = [(dep_key, v) for v in self.newer(dep_id, dep_key)
                       if dep_key not in chosen and holds(dep_key, v, wanted)]
            options += [(holder, v) for v in self.newer(dep_id, holder) if holder not in chosen]
            for package, v in options:
                found = search({**chosen, package: v})
                if found:
                    return found
            return None

        for v in targets:
            found = search({key: v})
            if found:
                return found
        return None

    def fewest_set(self, dep_id, key, targets):
        first = self.find_set(dep_id, key, targets)
        if first is None:          # no set at all: skip the deepening searches
            return None
        n = len(first)
        for limit in range(1, n):
            found = self.find_set(dep_id, key, targets, limit)
            if found:
                return found
        return first

    def listed(self):
        out = []
        for (dep_id, adv_id), e in self.exposures.items():
            if not self.allowed(dep_id) or adv_id not in self.advisories:
                continue
            key, closers = self.closers(dep_id, adv_id)
            if not closers:
                continue
            adv = self.advisories[adv_id]
            w = weight_on(self.deps[dep_id]["criticality"], adv["severity"],
                          adv.get("exploited_day"), e["fix_by"], self.day)
            out.append((-w, dep_id, adv_id, key, closers))
        out.sort(key=lambda x: (x[0], x[1], x[2]))
        return out

    def reference_fill(self):
        listed = self.listed()
        tried, set_failed = {}, {}
        while True:
            added = False
            for _, dep_id, adv_id, key, closers in listed:
                if (dep_id, key) in self.done:
                    continue
                st = (self.dep_ver.get(dep_id, 0), self.group_ver.get(key, 0))
                if tried.get((dep_id, adv_id)) == st:
                    continue
                ok = False
                for v in closers:
                    if self.fits(dep_id, {key: v}):
                        self.add(dep_id, {key: v})
                        added = ok = True
                        break
                if not ok:
                    tried[(dep_id, adv_id)] = st
            if added:
                continue
            found = False
            for _, dep_id, adv_id, key, closers in listed:
                if (dep_id, key) in self.done:
                    continue
                st = self.stamp(dep_id)
                if set_failed.get((dep_id, adv_id)) == st:
                    continue
                s = self.fewest_set(dep_id, key, closers)
                if s:
                    self.add(dep_id, s)
                    found = True
                    break
                set_failed[(dep_id, adv_id)] = st
            if not found:
                return self.plan


def plan3(day, slots, deployments, releases, advisories, exposures, requires, policy):
    p = _Plan3(day, slots, deployments, releases, advisories, exposures, requires)
    if policy != "reference":
        proposal = greedy_plan(day, slots, deployments, releases, advisories, exposures)
        for u in proposal:
            key = (u["ecosystem"], u["package"])
            if (u["deployment_id"], key) in p.done:
                continue
            extra = {key: u["version"]}
            if p.fits(u["deployment_id"], extra):
                p.add(u["deployment_id"], extra)
    return p.reference_fill()


def make_plan(day, slots, deployments, releases, advisories, exposures, requires=None):
    """The day's upgrades (stage 3). PLAN_POLICY=reference: the stage-3 starting policy.
    Default: the stage-2 greedy proposal, each upgrade kept only where rule 3 allows it, then
    the starting policy's walks and sets fill what is left (rule 4)."""
    policy = os.environ.get("PLAN_POLICY", "greedy").strip().lower()
    if policy == "reference":
        return plan3(day, slots, deployments, releases, advisories, exposures, requires,
                     "reference")
    try:
        return plan3(day, slots, deployments, releases, advisories, exposures, requires,
                     "greedy")
    except Exception:  # pylint: disable=broad-except
        return plan3(day, slots, deployments, releases, advisories, exposures, requires,
                     "reference")
