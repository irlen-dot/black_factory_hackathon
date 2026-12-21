"""Exposure — stage 3 HTTP service (stdlib only).

State is derived from an append-only journal: every recorded POST is one JSON line,
flushed and fsynced before its response is sent. Startup replays the journal.
Packages are (ecosystem, name); versions are ordered by `versions.order`.
"""
import hashlib
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qsl, unquote

try:
    import planner  # noqa
except Exception:  # pragma: no cover
    planner = None

try:
    import versions  # noqa
except Exception:  # pragma: no cover
    versions = None

HERE = os.path.dirname(os.path.abspath(__file__))
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PKG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PLAIN_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
FORMAT = "exposure/3"
FORMATS = ("exposure/1", "exposure/2", "exposure/3")
KEYED = ("releases", "advisories", "exploited", "scans", "changes", "tokens", "plans",
         "yanks", "freezes")


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message or code


def bad(msg="invalid request"):
    return ApiError(422, "validation_failed", msg)


def _plain_order(text):
    if not isinstance(text, str) or not PLAIN_RE.fullmatch(text):
        raise ValueError("not a plain version")
    a, b, c = text.split(".")
    return (int(a), int(b), int(c))


def vorder(eco, text):
    """Comparable key of `text` in ecosystem `eco`; ValueError when it is not a version."""
    if not isinstance(text, str) or len(text) > 64:
        raise ValueError("not a version")
    if versions is None:
        if eco != "plain":
            raise ValueError("no ordering for ecosystem")
        return _plain_order(text)
    return versions.order(eco, text)


# ---------------------------------------------------------------- validation helpers
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def need_obj(body, required, optional=()):
    if not isinstance(body, dict):
        raise bad("body must be an object")
    allowed = set(required) | set(optional)
    for k in body:
        if k not in allowed:
            raise bad("unknown field %s" % k)
    for k in required:
        if k not in body:
            raise bad("missing field %s" % k)
    return body


def need_int(v, lo, hi=None, name="value"):
    if not is_int(v) or v < lo or (hi is not None and v > hi):
        raise bad("%s out of range" % name)
    return v


def need_day(body):
    return need_int(body.get("day"), 0, None, "day")


def need_id(v, name="id"):
    if not isinstance(v, str) or not ID_RE.fullmatch(v):
        raise bad("invalid %s" % name)
    return v


def need_pkg(v):
    if not isinstance(v, str) or not PKG_RE.fullmatch(v):
        raise bad("invalid package")
    return v


def need_eco(obj):
    eco = obj.get("ecosystem", "plain")
    if not isinstance(eco, str) or eco not in ECOSYSTEMS:
        raise bad("unknown ecosystem")
    return eco


def need_ver(eco, v):
    try:
        return vorder(eco, v)
    except ValueError:
        raise bad("invalid %s version" % eco)


def need_windows(v):
    if not isinstance(v, list) or not v:
        raise bad("invalid windows")
    for w in v:
        need_int(w, 0, 6, "window")
    if len(set(v)) != len(v):
        raise bad("duplicate window")
    return list(v)


def range_keys(eco, ranges):
    out = []
    for r in ranges:
        lo = None if r["introduced"] is None else vorder(eco, r["introduced"])
        hi = None if r["fixed"] is None else vorder(eco, r["fixed"])
        out.append((lo, hi))
    return out


def inside_keys(vk, rk):
    for lo, hi in rk:
        if (lo is None or not vk < lo) and (hi is None or vk < hi):
            return True
    return False


def fix_window(sev):
    if sev >= 90:
        return 7
    if sev >= 70:
        return 30
    if sev >= 40:
        return 90
    return 180


def jline(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


class Raw:
    def __init__(self, data, ctype="application/json"):
        self.data, self.ctype = data, ctype


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def validate_reset(body):
    need_obj(body, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    tokens = []
    for k in ("feed_token", "scanner_token", "ops_token"):
        if not isinstance(body[k], str) or not body[k]:
            raise bad("invalid %s" % k)
        tokens.append(body[k])
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        raise bad("teams and deployments must be lists")
    team_ids = set()
    for t in body["teams"]:
        need_obj(t, ("team_id", "token"))
        need_id(t["team_id"], "team_id")
        if not isinstance(t["token"], str) or not t["token"]:
            raise bad("invalid token")
        if t["team_id"] in team_ids:
            raise bad("duplicate team_id")
        team_ids.add(t["team_id"])
        tokens.append(t["token"])
    if len(set(tokens)) != len(tokens):
        raise bad("duplicate token")
    dep_ids = set()
    for d in body["deployments"]:
        need_obj(d, ("deployment_id", "team_id", "criticality", "windows"))
        need_id(d["deployment_id"], "deployment_id")
        if d["deployment_id"] in dep_ids:
            raise bad("duplicate deployment_id")
        dep_ids.add(d["deployment_id"])
        if not isinstance(d["team_id"], str) or d["team_id"] not in team_ids:
            raise bad("unknown team_id")
        need_int(d["criticality"], 1, 5, "criticality")
        need_windows(d["windows"])


# ---------------------------------------------------------------- slots and reference policy
def slots_taken(upgrades):
    n = 0
    groups = set()
    for u in upgrades:
        if u["ecosystem"] == "plain":
            n += 1
        else:
            groups.add((u["ecosystem"], u["package"], vorder(u["ecosystem"], u["version"])))
    return n + len(groups)


def reference_plan(day, slots, deps, releases, advisories, exposures, start=None, ok=None):
    """Stage-2 starting policy (§14 with ecosystems, slot sharing, freezes, yanks).
    `start` is a list of upgrades already on the plan; the result extends it."""
    plan = list(start or [])
    used = {(u["deployment_id"], u["ecosystem"], u["package"]) for u in plan}
    groups = {(u["ecosystem"], u["package"], vorder(u["ecosystem"], u["version"]))
              for u in plan if u["ecosystem"] != "plain"}
    taken = slots_taken(plan)
    depmap = {d["deployment_id"]: d for d in deps}
    rel_sorted = {}
    cands = []
    for (dep_id, adv_id), e in exposures.items():
        d = depmap.get(dep_id)
        if d is None or d.get("frozen") or (day % 7) not in d["windows"]:
            continue
        adv = advisories[adv_id]
        pk = (adv["ecosystem"], adv["package"])
        if pk not in d["packages"]:
            continue
        w = d["criticality"] * adv["severity"]
        if adv["exploited_day"] is not None and adv["exploited_day"] <= day:
            w *= 10
        if day > e["fix_by"]:
            w *= 5
        cands.append((-w, dep_id, adv_id))
    cands.sort()
    rk_cache = {}
    for _, dep_id, adv_id in cands:
        adv = advisories[adv_id]
        eco, pkg = adv["ecosystem"], adv["package"]
        if (dep_id, eco, pkg) in used:
            continue
        d = depmap[dep_id]
        if (eco, pkg) not in rel_sorted:
            rel_sorted[(eco, pkg)] = sorted(((vorder(eco, t), t) for t in
                                             releases.get((eco, pkg), ())), key=lambda x: x[0])
        if adv_id not in rk_cache:
            rk_cache[adv_id] = range_keys(eco, adv["ranges"])
        rk = rk_cache[adv_id]
        ck = vorder(eco, d["packages"][(eco, pkg)])
        for key, text in rel_sorted[(eco, pkg)]:
            if not ck < key or inside_keys(key, rk):
                continue
            cost = 0 if (eco != "plain" and (eco, pkg, key) in groups) else 1
            if taken + cost > slots:
                continue
            if ok is not None:
                mine = [u for u in plan if u["deployment_id"] == dep_id]
                cand = {"deployment_id": dep_id, "ecosystem": eco, "package": pkg,
                        "version": text}
                if not ok(dep_id, mine + [cand]):
                    continue
            taken += cost
            if eco != "plain":
                groups.add((eco, pkg, key))
            used.add((dep_id, eco, pkg))
            plan.append({"deployment_id": dep_id, "ecosystem": eco, "package": pkg,
                         "version": text})
            break
    return plan


def deps_hold(newpk, moved, req_lookup):
    """T4: after a deployment's upgrades, every requirement of a moved package and every
    requirement on a moved package holds. `newpk`: (eco, pkg) -> version text after the moves;
    `moved`: set of (eco, pkg); `req_lookup(eco, pkg, text)` -> [(req pkg, range keys)]."""
    for (eco, pkg), text in newpk.items():
        reqs = req_lookup(eco, pkg, text)
        check_all = (eco, pkg) in moved
        for rpkg, rk in reqs:
            if not check_all and (eco, rpkg) not in moved:
                continue
            v = newpk.get((eco, rpkg))
            if v is None or not inside_keys(vorder(eco, v), rk):
                return False
    return True


# ---------------------------------------------------------------- state
class State:
    def __init__(self):
        self.reset_body = None
        self.teams = {}
        self.deployments = {}
        self.tokens = {}         # token -> caller id
        self.caller_token = {}   # caller id -> token
        self.used_tokens = set()
        self.releases = {}       # (eco, pkg) -> {order key: {"text", "day", "yanked"}}
        self.advisories = {}
        self.adv_by_pkg = {}     # (eco, pkg) -> [advisory ids]
        self.exposures = {}      # (dep, adv) -> exposure record
        self.exp_by_dep = {}
        self.plans = {}
        self.day = 0
        self.idem = {}           # (caller, key) -> (path, canon body, status, response)
        self.exp_all = []        # every exposure record ever opened (history for as_of)
        self.floor = 0           # lowest as_of allowed (set by an older-format import)
        self.journal = []
        self.lines = []          # serialized journal entries (bytes, no newline)
        self.reset_line = jline(None)
        self.hasher = hashlib.sha256(self.reset_line + b"\n")

    def start_record(self, reset):
        self.reset_line = jline(reset)
        self.hasher = hashlib.sha256(self.reset_line + b"\n")

    def record(self, entry, line=None):
        if line is None:
            line = jline(entry)
        self.journal.append(entry)
        self.lines.append(line)
        self.hasher.update(line + b"\n")
        return line

    def apply_reset(self, body):
        self.reset_body = body
        self.start_record(body)
        for t in body["teams"]:
            self.teams[t["team_id"]] = {"team_id": t["team_id"]}
            self._set_token("team:" + t["team_id"], t["token"])
        for role in ("feed", "scanner", "ops"):
            self._set_token(role, body[role + "_token"])
        for d in body["deployments"]:
            self.deployments[d["deployment_id"]] = {
                "deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": {}, "last_scan_day": None, "history": [], "freezes": [],
                "hist": []}
            self.exp_by_dep[d["deployment_id"]] = set()
            dd = self.deployments[d["deployment_id"]]
            dd["hist"].append((-1, self.dep_view(dd)))

    def _set_token(self, caller, token):
        old = self.caller_token.get(caller)
        if old is not None:
            self.tokens.pop(old, None)
        self.tokens[token] = caller
        self.caller_token[caller] = token
        self.used_tokens.add(token)

    # ---- views
    def dep_view(self, d):
        return {"deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": [{"ecosystem": k[0], "package": k[1], "version": d["packages"][k]}
                             for k in sorted(d["packages"])],
                "last_scan_day": d["last_scan_day"]}

    def adv_view(self, a):
        return {"advisory_id": a["advisory_id"], "ecosystem": a["ecosystem"],
                "package": a["package"],
                "ranges": [dict(r) for r in a["ranges"]], "severity": a["severity"],
                "likelihood": a["likelihood"], "published_day": a["published_day"],
                "exploited_day": a["exploited_day"]}

    def exp_view(self, key):
        e = self.exposures[key]
        adv = self.advisories[key[1]]
        return {"deployment_id": key[0], "advisory_id": key[1], "ecosystem": e["ecosystem"],
                "package": e["package"], "version": e["version"], "via": list(e["via"]),
                "opened_day": e["opened_day"], "fix_by": e["fix_by"],
                "exploited": adv["exploited_day"] is not None,
                "overdue": self.day > e["fix_by"]}

    # ---- the past
    def open_at(self, day):
        """(key, record, version, via) of every exposure open at the end of `day`."""
        out = []
        for e in self.exp_all:
            if e["opened_day"] > day or (e["closed_day"] is not None and e["closed_day"] <= day):
                continue
            ver = via = None
            for cd, cv, cvia in e["changes"]:
                if cd > day:
                    break
                ver, via = cv, cvia
            out.append(((e["dep"], e["adv"]), e, ver, via))
        return out

    def exp_view_at(self, key, e, ver, via, day):
        adv = self.advisories[key[1]]
        return {"deployment_id": key[0], "advisory_id": key[1], "ecosystem": e["ecosystem"],
                "package": e["package"], "version": ver, "via": list(via),
                "opened_day": e["opened_day"], "fix_by": e["fix_by"],
                "exploited": adv["exploited_day"] is not None and adv["exploited_day"] <= day,
                "overdue": day > e["fix_by"]}

    def dep_at(self, d, day):
        view = None
        for hd, v in d["hist"]:
            if hd > day:
                break
            view = v
        return view

    def summary_at(self, day):
        n = overdue = expl = risk = 0
        crit = {}
        for key, e, ver, via in self.open_at(day):
            n += 1
            adv = self.advisories[key[1]]
            if day > e["fix_by"]:
                overdue += 1
            ex = adv["exploited_day"] is not None and adv["exploited_day"] <= day
            if ex:
                expl += 1
            if key[0] not in crit:
                crit[key[0]] = self.dep_at(self.deployments[key[0]], day)["criticality"]
            w = crit[key[0]] * adv["severity"]
            if ex:
                w *= 10
            if day > e["fix_by"]:
                w *= 5
            risk += w
        return {"day": day, "open_exposures": n, "overdue": overdue,
                "exploited_open": expl, "risk": risk}

    # ---- requirements
    def req_lookup(self, eco, pkg, text):
        rel = self.releases.get((eco, pkg), {}).get(vorder(eco, text))
        return rel["rk"] if rel is not None else []

    def compute_via(self, d):
        pk = d["packages"]
        edges = {}
        incoming = set()
        for (eco, p), v in pk.items():
            outs = [(eco, rp) for rp, _ in self.req_lookup(eco, p, v) if (eco, rp) in pk]
            edges[(eco, p)] = outs
            incoming.update(outs)
        via = {k: set() for k in pk}
        for top in pk:
            if top in incoming:
                continue
            stack, seen = [top], {top}
            while stack:
                n = stack.pop()
                via[n].add(top[1])
                for m in edges[n]:
                    if m not in seen:
                        seen.add(m)
                        stack.append(m)
        return {k: sorted(v) for k, v in via.items()}

    def weight(self, key, day):
        e = self.exposures[key]
        adv = self.advisories[key[1]]
        w = self.deployments[key[0]]["criticality"] * adv["severity"]
        if adv["exploited_day"] is not None and adv["exploited_day"] <= day:
            w *= 10
        if day > e["fix_by"]:
            w *= 5
        return w

    @staticmethod
    def frozen(d, day):
        return any(f <= day <= u for f, u in d["freezes"])

    # ---- exposure maintenance
    def _open(self, dep_id, adv_id, version, day, via):
        adv = self.advisories[adv_id]
        e = {"dep": dep_id, "adv": adv_id,
             "ecosystem": adv["ecosystem"], "package": adv["package"], "version": version,
             "via": list(via), "opened_day": day, "closed_day": None,
             "fix_by": day + fix_window(adv["severity"]),
             "changes": [(day, version, list(via))]}
        self.exposures[(dep_id, adv_id)] = e
        self.exp_all.append(e)
        self.exp_by_dep[dep_id].add(adv_id)

    def refresh_dep(self, dep_id, day):
        d = self.deployments[dep_id]
        cur = self.exp_by_dep[dep_id]
        vias = self.compute_via(d)
        for adv_id in list(cur):
            adv = self.advisories[adv_id]
            pk = (adv["ecosystem"], adv["package"])
            v = d["packages"].get(pk)
            if v is None or not inside_keys(vorder(pk[0], v), adv["rk"]):
                e = self.exposures.pop((dep_id, adv_id))
                e["closed_day"] = day
                cur.discard(adv_id)
            else:
                e = self.exposures[(dep_id, adv_id)]
                via = vias.get(pk, [])
                if e["version"] != v or e["via"] != via:
                    e["version"], e["via"] = v, list(via)
                    e["changes"].append((day, v, list(via)))
        for pk, v in d["packages"].items():
            advs = self.adv_by_pkg.get(pk)
            if not advs:
                continue
            vk = vorder(pk[0], v)
            for adv_id in advs:
                if adv_id not in cur and inside_keys(vk, self.advisories[adv_id]["rk"]):
                    self._open(dep_id, adv_id, v, day, vias.get(pk, []))

    # ---- request execution (after token/permission/path/body/idempotency checks)
    def execute(self, caller, kind, pid, body, stored=None):
        day = body["day"]
        if day < self.day:
            raise ApiError(409, "stale_time", "day is older than the highest accepted day")
        fn = getattr(self, "do_" + kind)
        status, resp = fn(caller, pid, body, day, stored)
        self.day = max(self.day, day)
        return status, resp

    def do_releases(self, caller, pid, body, day, stored):
        eco = body.get("ecosystem", "plain")
        pkg, ver = body["package"], body["version"]
        key = vorder(eco, ver)
        rels = self.releases.get((eco, pkg), {})
        if key in rels:
            raise ApiError(409, "already_released", "already released")
        reqs = [{"package": r["package"], "range": {"introduced": r["range"]["introduced"],
                                                     "fixed": r["range"]["fixed"]}}
                for r in body.get("requires", [])]
        rk = [(r["package"], range_keys(eco, [r["range"]])) for r in reqs]
        self.releases.setdefault((eco, pkg), {})[key] = {"text": ver, "day": day,
                                                         "yanked": None, "requires": reqs,
                                                         "rk": rk}
        return 201, {"release": {"ecosystem": eco, "package": pkg, "version": ver, "day": day,
                                 "requires": reqs}}

    def do_yanks(self, caller, pid, body, day, stored):
        eco = body.get("ecosystem", "plain")
        pkg = body["package"]
        rel = self.releases.get((eco, pkg), {}).get(vorder(eco, body["version"]))
        if rel is None:
            raise ApiError(409, "unknown_release", "not released")
        if rel["yanked"] is not None:
            raise ApiError(409, "already_yanked", "already yanked")
        rel["yanked"] = day
        return 200, {"yank": {"ecosystem": eco, "package": pkg, "version": rel["text"],
                              "day": day}}

    def do_freezes(self, caller, pid, body, day, stored):
        d = self.deployments.get(body["deployment_id"])
        if d is None or (caller != "ops" and d["team_id"] != caller[5:]):
            raise ApiError(404, "not_found", "unknown deployment")
        d["freezes"].append((body["from"], body["until"]))
        return 201, {"freeze": {"deployment_id": body["deployment_id"], "from": body["from"],
                                "until": body["until"], "day": day}}

    def do_advisories(self, caller, pid, body, day, stored):
        aid = body["advisory_id"]
        if aid in self.advisories:
            raise ApiError(409, "already_exists", "advisory exists")
        eco = body.get("ecosystem", "plain")
        ranges = [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in body["ranges"]]
        adv = {"advisory_id": aid, "ecosystem": eco, "package": body["package"],
               "ranges": ranges, "rk": range_keys(eco, ranges),
               "severity": body["severity"], "likelihood": body["likelihood"],
               "published_day": day, "exploited_day": None}
        self.advisories[aid] = adv
        pk = (eco, adv["package"])
        self.adv_by_pkg.setdefault(pk, []).append(aid)
        for dep_id, d in self.deployments.items():
            v = d["packages"].get(pk)
            if v is not None and inside_keys(vorder(eco, v), adv["rk"]):
                self._open(dep_id, aid, v, day, self.compute_via(d).get(pk, []))
        return 201, {"advisory": self.adv_view(adv)}

    def do_exploited(self, caller, aid, body, day, stored):
        adv = self.advisories[aid]
        if adv["exploited_day"] is not None:
            raise ApiError(409, "already_exploited", "already flagged")
        adv["exploited_day"] = day
        return 200, {"advisory": self.adv_view(adv)}

    def do_scans(self, caller, dep_id, body, day, stored):
        for p in body["packages"]:
            eco = p.get("ecosystem", "plain")
            if vorder(eco, p["version"]) not in self.releases.get((eco, p["package"]), {}):
                raise ApiError(409, "unknown_release",
                               "%s %s %s is not released" % (eco, p["package"], p["version"]))
        d = self.deployments[dep_id]
        d["packages"] = {(p.get("ecosystem", "plain"), p["package"]): p["version"]
                         for p in body["packages"]}
        d["last_scan_day"] = day
        self.refresh_dep(dep_id, day)
        view = self.dep_view(d)
        d["hist"].append((day, view))
        return 200, {"deployment": view}

    def do_changes(self, caller, dep_id, body, day, stored):
        d = self.deployments[dep_id]
        d["history"].append({"day": day, "criticality": d["criticality"],
                             "windows": list(d["windows"])})
        if "criticality" in body:
            d["criticality"] = body["criticality"]
        if "windows" in body:
            d["windows"] = list(body["windows"])
        view = self.dep_view(d)
        d["hist"].append((day, view))
        return 200, {"deployment": view}

    def do_tokens(self, caller, pid, body, day, stored):
        if "team_id" in body:
            if body["team_id"] not in self.teams:
                raise ApiError(404, "not_found", "unknown team")
            target = "team:" + body["team_id"]
        else:
            target = body["role"]
        if body["token"] in self.used_tokens:
            raise ApiError(409, "token_taken", "token already used")
        self._set_token(target, body["token"])
        out = {"day": day}
        if "team_id" in body:
            out["team_id"] = body["team_id"]
        else:
            out["role"] = body["role"]
        return 200, {"token": out}

    def do_plans(self, caller, pid, body, day, stored):
        if day in self.plans:
            raise ApiError(409, "already_planned", "day already planned")
        slots = body["slots"]
        if stored is not None:
            upgrades = stored["plan"]["upgrades"]
        else:
            upgrades = self.compute_plan(day, slots)
        self.plans[day] = {"day": day, "slots": slots, "upgrades": upgrades}
        return 201, {"plan": {"day": day, "slots": slots,
                              "upgrades": [dict(u) for u in upgrades]}}

    def plan_inputs(self, day):
        deps = [{"deployment_id": d["deployment_id"], "criticality": d["criticality"],
                 "windows": list(d["windows"]), "frozen": self.frozen(d, day),
                 "packages": dict(d["packages"])}
                for d in self.deployments.values()]
        releases = {pk: [r["text"] for r in rs.values() if r["yanked"] is None]
                    for pk, rs in self.releases.items()}
        advs = {a: {"ecosystem": x["ecosystem"], "package": x["package"],
                    "ranges": [dict(r) for r in x["ranges"]],
                    "severity": x["severity"], "likelihood": x["likelihood"],
                    "exploited_day": x["exploited_day"]}
                for a, x in self.advisories.items()}
        exps = {k: {"ecosystem": e["ecosystem"], "package": e["package"],
                    "version": e["version"], "opened_day": e["opened_day"],
                    "fix_by": e["fix_by"]}
                for k, e in self.exposures.items()}
        return deps, releases, advs, exps

    def requires_input(self):
        return {pk: [(r["text"], [dict(package=q["package"], range=dict(q["range"]))
                                  for q in r["requires"]]) for r in rs.values()]
                for pk, rs in self.releases.items()}

    def compute_plan(self, day, slots):
        deps, releases, advs, exps = self.plan_inputs(day)
        upgrades = None
        if planner is not None:
            try:
                got = planner.make_plan(day, slots, deps, releases, advs, exps,
                                        self.requires_input())
                upgrades = self.check_plan(day, slots, got)
            except Exception as exc:  # fall back to the reference policy
                sys.stderr.write("planner failed: %r\n" % (exc,))
                upgrades = None
        if upgrades is not None:
            return upgrades  # checked by check_plan; the planner does the exact rule-4 fill
        # fallback: closing single upgrades that fit the slots and keep rule 3
        return reference_plan(day, slots, deps, releases, advs, exps, start=upgrades,
                              ok=self.dep_ok)

    def dep_ok(self, dep_id, ups):
        d = self.deployments[dep_id]
        newpk = dict(d["packages"])
        moved = set()
        for u in ups:
            newpk[(u["ecosystem"], u["package"])] = u["version"]
            moved.add((u["ecosystem"], u["package"]))
        return deps_hold(newpk, moved, self.req_lookup)

    def check_plan(self, day, slots, got):
        if not isinstance(got, list):
            raise ValueError("bad plan shape")
        seen = set()
        out = []
        for u in got:
            dep_id, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                                     u["version"])
            d = self.deployments[dep_id]
            if (day % 7) not in d["windows"] or self.frozen(d, day):
                raise ValueError("deployment not plannable")
            cur = d["packages"].get((eco, pkg))
            key = vorder(eco, ver)
            rel = self.releases.get((eco, pkg), {}).get(key)
            if cur is None or rel is None or rel["yanked"] is not None \
                    or not vorder(eco, cur) < key:
                raise ValueError("bad upgrade")
            if (dep_id, eco, pkg) in seen:
                raise ValueError("duplicate upgrade")
            seen.add((dep_id, eco, pkg))
            out.append({"deployment_id": dep_id, "ecosystem": eco, "package": pkg,
                        "version": rel["text"]})
        if slots_taken(out) > slots:
            raise ValueError("too many slots")
        by_dep = {}
        for u in out:
            by_dep.setdefault(u["deployment_id"], []).append(u)
        for dep_id, ups in by_dep.items():
            if not self.dep_ok(dep_id, ups):
                raise ValueError("requirements broken")
        return out

    def summary(self):
        d = self.day
        n = overdue = expl = risk = 0
        for key, e in self.exposures.items():
            n += 1
            if d > e["fix_by"]:
                overdue += 1
            if self.advisories[key[1]]["exploited_day"] is not None:
                expl += 1
            risk += self.weight(key, d)
        return {"day": d, "open_exposures": n, "overdue": overdue,
                "exploited_open": expl, "risk": risk}


# ---------------------------------------------------------------- body validation per kind
def validate_body(kind, body):
    if kind == "releases":
        need_obj(body, ("package", "version", "day"), ("ecosystem", "requires"))
        eco = need_eco(body)
        need_pkg(body["package"]); need_ver(eco, body["version"]); need_day(body)
        if "requires" in body:
            rq = body["requires"]
            if not isinstance(rq, list) or len(rq) > 10:
                raise bad("requires must be a list of up to 10")
            seen = set()
            for r in rq:
                need_obj(r, ("package", "range"))
                need_pkg(r["package"])
                if r["package"] == body["package"] or r["package"] in seen:
                    raise bad("requirement names its own package or one twice")
                seen.add(r["package"])
                need_obj(r["range"], ("introduced", "fixed"))
                keys = {}
                for k in ("introduced", "fixed"):
                    if r["range"][k] is not None:
                        keys[k] = need_ver(eco, r["range"][k])
                if len(keys) == 2 and not keys["introduced"] < keys["fixed"]:
                    raise bad("introduced must be older than fixed")
    elif kind == "yanks":
        need_obj(body, ("package", "version", "day"), ("ecosystem",))
        eco = need_eco(body)
        need_pkg(body["package"]); need_ver(eco, body["version"]); need_day(body)
    elif kind == "freezes":
        need_obj(body, ("deployment_id", "from", "until", "day"))
        need_id(body["deployment_id"], "deployment_id")
        day = need_day(body)
        need_int(body["from"], day, None, "from")
        need_int(body["until"], body["from"], None, "until")
    elif kind == "advisories":
        need_obj(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"),
                 ("ecosystem",))
        eco = need_eco(body)
        need_id(body["advisory_id"], "advisory_id"); need_pkg(body["package"])
        rs = body["ranges"]
        if not isinstance(rs, list) or not 1 <= len(rs) <= 10:
            raise bad("ranges must hold 1 to 10 ranges")
        for r in rs:
            need_obj(r, ("introduced", "fixed"))
            keys = {}
            for k in ("introduced", "fixed"):
                if r[k] is not None:
                    keys[k] = need_ver(eco, r[k])
            if len(keys) == 2 and not keys["introduced"] < keys["fixed"]:
                raise bad("introduced must be older than fixed")
        need_int(body["severity"], 0, 100, "severity")
        need_int(body["likelihood"], 0, 1000, "likelihood")
        need_day(body)
    elif kind == "exploited":
        need_obj(body, ("day",)); need_day(body)
    elif kind == "scans":
        need_obj(body, ("day", "packages")); need_day(body)
        ps = body["packages"]
        if not isinstance(ps, list):
            raise bad("packages must be a list")
        seen = set()
        for p in ps:
            need_obj(p, ("package", "version"), ("ecosystem",))
            eco = need_eco(p)
            need_pkg(p["package"]); need_ver(eco, p["version"])
            if (eco, p["package"]) in seen:
                raise bad("package listed twice")
            seen.add((eco, p["package"]))
    elif kind == "changes":
        need_obj(body, ("day",), ("criticality", "windows")); need_day(body)
        if "criticality" not in body and "windows" not in body:
            raise bad("a change needs criticality or windows")
        if "criticality" in body:
            need_int(body["criticality"], 1, 5, "criticality")
        if "windows" in body:
            need_windows(body["windows"])
    elif kind == "tokens":
        need_obj(body, ("token", "day"), ("role", "team_id"))
        if ("role" in body) == ("team_id" in body):
            raise bad("name exactly one of role and team_id")
        if "role" in body and body["role"] not in ("feed", "scanner"):
            raise bad("role must be feed or scanner")
        if "team_id" in body:
            need_id(body["team_id"], "team_id")
        if not isinstance(body["token"], str) or not body["token"]:
            raise bad("invalid token")
        need_day(body)
    elif kind == "plans":
        need_obj(body, ("day", "slots")); need_day(body)
        need_int(body["slots"], 0, 1000, "slots")


ROLE_FOR = {"releases": "feed", "advisories": "feed", "exploited": "feed", "yanks": "feed",
            "scans": "scanner", "changes": "ops", "tokens": "ops", "plans": "ops"}


def allowed(kind, caller):
    if kind == "freezes":
        return caller == "ops" or caller.startswith("team:")
    return caller == ROLE_FOR[kind]


def parse_json(raw):
    def nope(_):
        raise ValueError("bad constant")
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=nope)
    except Exception:
        raise bad("malformed JSON body")


# ---------------------------------------------------------------- service (state + journal)
class Service:
    def __init__(self, data_dir):
        self.lock = threading.Lock()
        self.dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "journal.jsonl")
        self.state = State()
        self.fh = None
        self.load()

    # ---- persistence
    def load(self):
        if not os.path.exists(self.path):
            self.state = State()
            return
        with open(self.path, "rb") as f:
            data = f.read()
        good = 0
        lines = []
        pos = 0
        while True:
            nl = data.find(b"\n", pos)
            if nl < 0:
                break
            line = data[pos:nl]
            try:
                lines.append(json.loads(line.decode("utf-8")))
            except Exception:
                break
            pos = nl + 1
            good = pos
        if good != len(data):  # torn tail: drop it
            with open(self.path, "r+b") as f:
                f.truncate(good)
                f.flush()
                os.fsync(f.fileno())
        if not lines:
            self.state = State()
            return
        self.state = build_state(lines[0].get("reset"), lines[1:])
        self.state.floor = lines[0].get("floor", 0)

    def _append_line(self, line):
        if self.fh is None:
            self.fh = open(self.path, "ab")
        self.fh.write(line + b"\n")
        self.fh.flush()
        os.fsync(self.fh.fileno())

    def _rewrite(self, reset, entries, floor):
        if self.fh is not None:
            self.fh.close()
            self.fh = None
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(jline({"reset": reset, "floor": floor}) + b"\n")
            for e in entries:
                f.write(jline(e) + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        try:
            fd = os.open(self.dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except Exception:
            pass

    # ---- operations
    def reset(self, body):
        validate_reset(body)
        st = State()
        st.apply_reset(body)
        self._rewrite(body, [], 0)
        self.state = st

    def export(self):
        st = self.state
        digest = final_digest(st.hasher.copy().hexdigest(), st.floor)
        return Raw(b"".join((b'{"format":"', FORMAT.encode(), b'","digest":"',
                             digest.encode(), b'","floor":', str(st.floor).encode(),
                             b',"reset":', st.reset_line,
                             b',"journal":[', b",".join(st.lines), b"]}")))

    def import_(self, doc):
        if not isinstance(doc, dict) or doc.get("format") not in FORMATS:
            raise bad("not an export of this service")
        fields = {"format", "reset", "journal", "digest"}
        if doc["format"] == FORMAT:
            fields.add("floor")
        if set(doc) != fields or not isinstance(doc["journal"], list):
            raise bad("not an export of this service")
        h = hashlib.sha256(jline(doc["reset"]) + b"\n")
        for e in doc["journal"]:
            h.update(jline(e) + b"\n")
        if doc["format"] == FORMAT:
            if not is_int(doc["floor"]) or doc["floor"] < 0:
                raise bad("bad floor")
            want = final_digest(h.hexdigest(), doc["floor"])
        else:
            want = h.hexdigest()
        if want != doc["digest"]:
            raise bad("digest mismatch")
        try:
            st = build_state(doc["reset"], doc["journal"], strict=True)
        except ApiError:
            raise
        except Exception:
            raise bad("document does not replay")
        st.floor = doc["floor"] if doc["format"] == FORMAT else st.day
        self._rewrite(doc["reset"], doc["journal"], st.floor)
        self.state = st

    def post(self, caller, kind, pid, key, body, path):
        st = self.state
        ck = (caller, key)
        cb = canon(body)
        prev = st.idem.get(ck)
        if prev is not None:
            if prev[0] != path or prev[1] != cb:
                raise ApiError(409, "idempotency_key_reuse", "key used for another request")
            return prev[2], prev[3]
        try:
            status, resp = st.execute(caller, kind, pid, body)
        except ApiError as e:
            if e.status == 422:
                raise
            status, resp = e.status, err_body(e.code, e.message)
        entry = {"caller": caller, "kind": kind, "pid": pid, "path": path, "key": key,
                 "body": body, "status": status, "response": resp}
        line = jline(entry)
        self._append_line(line)
        st.record(entry, line)
        st.idem[ck] = (path, cb, status, resp)
        return status, resp


def final_digest(journal_hex, floor):
    return hashlib.sha256(("%s:%d" % (journal_hex, floor)).encode()).hexdigest()


def build_state(reset, entries, strict=False):
    """Replay a journal. Stored responses are kept verbatim for retries (including those
    a stage-1 service gave); statuses must replay identically."""
    st = State()
    if reset is not None:
        if strict:
            validate_reset(reset)
        st.apply_reset(reset)
    for e in entries:
        if strict:
            if not isinstance(e, dict) or set(e) != {"caller", "kind", "pid", "path", "key",
                                                    "body", "status", "response"}:
                raise bad("bad journal entry")
            if e["kind"] not in KEYED:
                raise bad("bad journal entry")
            validate_body(e["kind"], e["body"])
        status, resp = e["status"], e["response"]
        if status in (200, 201):
            got_status, _ = st.execute(e["caller"], e["kind"], e["pid"], e["body"],
                                       stored=resp if e["kind"] == "plans" else None)
            if strict and got_status != status:
                raise bad("journal does not replay")
        elif strict:
            try:
                st.execute(e["caller"], e["kind"], e["pid"], e["body"])
                raise bad("journal does not replay")
            except ApiError as x:
                if x.status != status:
                    raise bad("journal does not replay")
        st.record(e)
        st.idem[(e["caller"], e["key"])] = (e["path"], canon(e["body"]), status, resp)
    return st


def err_body(code, message):
    return {"error": {"code": code, "message": message}}


# ---------------------------------------------------------------- HTTP
SERVICE = None


def parse_as_of(st, q):
    if "as_of" not in q:
        return None
    s = q["as_of"]
    if not re.fullmatch(r"[0-9]{1,12}", s):
        raise bad("as_of must be a day")
    v = int(s)
    if v > st.day or v < st.floor:
        raise bad("as_of out of range")
    return v


def parse_query(query):
    q = {}
    for k, v in parse_qsl(query, keep_blank_values=True):
        if k in q:
            raise bad("repeated query parameter %s" % k)
        q[k] = v
    return q


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "exposure/3"

    def log_message(self, *a):
        pass

    def send_json(self, status, obj=None):
        ctype = "application/json"
        if obj is None:
            data = b""
        elif isinstance(obj, Raw):
            data, ctype = obj.data, obj.ctype
        else:
            data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        if obj is not None:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def read_body(self):
        n = self.headers.get("Content-Length")
        try:
            n = int(n) if n else 0
        except ValueError:
            n = 0
        return self.rfile.read(n) if n > 0 else b""

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def dispatch(self, method):
        raw = self.read_body()
        try:
            status, obj = self.route(method, raw)
        except ApiError as e:
            status, obj = e.status, err_body(e.code, e.message)
        except Exception as e:  # pragma: no cover
            sys.stderr.write("internal error: %r\n" % (e,))
            status, obj = 500, err_body("internal", "internal error")
        self.send_json(status, obj)

    def caller(self, svc):
        h = self.headers.get("Authorization")
        if not h or not h.startswith("Bearer "):
            raise ApiError(401, "unauthenticated", "missing token")
        c = svc.state.tokens.get(h[7:])
        if c is None:
            raise ApiError(401, "unauthenticated", "unknown token")
        return c

    def route(self, method, raw):
        u = urlsplit(self.path)
        parts = [unquote(p) for p in u.path.split("/")[1:]]
        if parts and parts[-1] == "" and len(parts) > 1:
            parts = parts[:-1]
        svc = SERVICE
        if method == "GET" and parts == ["health"]:
            return 200, {"status": "ok"}
        if method == "GET" and parts == ["dashboard"]:
            try:
                with open(os.path.join(HERE, "dashboard.html"), "rb") as f:
                    return 200, Raw(f.read(), "text/html; charset=utf-8")
            except OSError:
                raise ApiError(404, "not_found", "dashboard not installed")
        if parts[:1] == ["_test"] and len(parts) == 2:
            with svc.lock:
                if method == "POST" and parts[1] == "reset":
                    svc.reset(parse_json(raw))
                    return 204, None
                if method == "GET" and parts[1] == "export":
                    return 200, svc.export()
                if method == "POST" and parts[1] == "import":
                    svc.import_(parse_json(raw))
                    return 204, None
            raise ApiError(404, "not_found", "no such endpoint")

        kind = pid = None
        if method == "POST":
            if parts in (["releases"], ["advisories"], ["tokens"], ["plans"], ["yanks"],
                         ["freezes"]):
                kind = parts[0]
            elif len(parts) == 3 and parts[0] == "advisories" and parts[2] == "exploited":
                kind, pid = "exploited", parts[1]
            elif len(parts) == 3 and parts[0] == "deployments" and parts[2] in ("scans", "changes"):
                kind, pid = parts[2], parts[1]
        if kind is not None:
            # canonical (decoded) path, so an encoded retry still matches its first request
            return self.handle_post(svc, kind, pid, raw, "/" + "/".join(parts))
        if method == "GET":
            if len(parts) == 2 and parts[0] == "deployments":
                return self.get_deployment(svc, parts[1], u.query)
            if len(parts) == 2 and parts[0] == "advisories":
                return self.get_advisory(svc, parts[1])
            if parts == ["exposures"]:
                return self.get_exposures(svc, u.query)
            if parts == ["summary"]:
                with svc.lock:
                    c = self.caller(svc)
                    if c != "ops":
                        raise ApiError(403, "forbidden", "ops only")
                    as_of = parse_as_of(svc.state, parse_query(u.query))
                    if as_of is not None:
                        return 200, svc.state.summary_at(as_of)
                    return 200, svc.state.summary()
        raise ApiError(404, "not_found", "no such endpoint")

    def handle_post(self, svc, kind, pid, raw, path):
        with svc.lock:
            st = svc.state
            c = self.caller(svc)
            if not allowed(kind, c):
                raise ApiError(403, "forbidden", "not allowed")
            if kind == "exploited" and pid not in st.advisories:
                raise ApiError(404, "not_found", "unknown advisory")
            if kind in ("scans", "changes") and pid not in st.deployments:
                raise ApiError(404, "not_found", "unknown deployment")
            body = parse_json(raw)
            validate_body(kind, body)
            key = self.headers.get("Idempotency-Key")
            if key is None or not 1 <= len(key) <= 200:
                raise bad("Idempotency-Key header of 1 to 200 characters is required")
            return svc.post(c, kind, pid, key, body, path)

    def get_deployment(self, svc, dep_id, query=""):
        with svc.lock:
            st = svc.state
            c = self.caller(svc)
            if c != "ops" and not c.startswith("team:"):
                raise ApiError(403, "forbidden", "not allowed")
            d = st.deployments.get(dep_id)
            if d is None or (c != "ops" and d["team_id"] != c[5:]):
                raise ApiError(404, "not_found", "unknown deployment")
            as_of = parse_as_of(st, parse_query(query))
            if as_of is not None:
                return 200, {"deployment": dict(st.dep_at(d, as_of))}
            return 200, {"deployment": st.dep_view(d)}

    def get_advisory(self, svc, adv_id):
        with svc.lock:
            st = svc.state
            c = self.caller(svc)
            if c != "ops":
                raise ApiError(403, "forbidden", "ops only")
            a = st.advisories.get(adv_id)
            if a is None:
                raise ApiError(404, "not_found", "unknown advisory")
            return 200, {"advisory": st.adv_view(a)}

    def get_exposures(self, svc, query):
        with svc.lock:
            st = svc.state
            c = self.caller(svc)
            if c != "ops" and not c.startswith("team:"):
                raise ApiError(403, "forbidden", "not allowed")
            q = {}
            for k, v in parse_qsl(query, keep_blank_values=True):
                if k in q:
                    raise bad("repeated query parameter %s" % k)
                q[k] = v
            team = None if c == "ops" else c[5:]
            limit = 100
            if "limit" in q:
                s = q["limit"]
                if not re.fullmatch(r"[0-9]{1,4}", s) or not 1 <= int(s) <= 500:
                    raise bad("limit must be 1 to 500")
                limit = int(s)
            after = None
            if "after" in q:
                a = q["after"].split("/")
                if len(a) != 2 or not ID_RE.fullmatch(a[0]) or not ID_RE.fullmatch(a[1]):
                    raise bad("after must be <deployment_id>/<advisory_id>")
                after = (a[0], a[1])
            as_of = parse_as_of(st, q)
            eco = q.get("ecosystem")
            if eco is not None and eco not in ECOSYSTEMS:
                raise bad("unknown ecosystem")
            dep_filter = q.get("deployment_id")
            if dep_filter is not None:
                d = st.deployments.get(dep_filter)
                if d is None or (team is not None and d["team_id"] != team):
                    raise ApiError(404, "not_found", "unknown deployment")
            if as_of is not None:
                rows = {}
                for key, e, ver, via in st.open_at(as_of):
                    if dep_filter is not None and key[0] != dep_filter:
                        continue
                    if team is not None and st.deployments[key[0]]["team_id"] != team:
                        continue
                    if eco is not None and e["ecosystem"] != eco:
                        continue
                    if after is not None and not key > after:
                        continue
                    rows[key] = (e, ver, via)
                keys = sorted(rows)
                page = keys[:limit]
                return 200, {"exposures": [st.exp_view_at(k, *rows[k], as_of) for k in page],
                             "has_more": len(keys) > limit}
            keys = []
            if dep_filter is not None:
                keys = [(dep_filter, a) for a in st.exp_by_dep[dep_filter]]
            else:
                for dep_id, advs in st.exp_by_dep.items():
                    if advs and (team is None or st.deployments[dep_id]["team_id"] == team):
                        keys.extend((dep_id, a) for a in advs)
            if eco is not None:
                keys = [k for k in keys if st.exposures[k]["ecosystem"] == eco]
            keys.sort()
            if after is not None:
                keys = [k for k in keys if k > after]
            page = keys[:limit]
            return 200, {"exposures": [st.exp_view(k) for k in page],
                         "has_more": len(keys) > limit}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def main():
    global SERVICE
    data_dir = os.environ.get("DATA_DIR") or os.path.join(HERE, "data")
    SERVICE = Service(data_dir)
    port = int(os.environ.get("PORT", "8080"))
    srv = Server(("0.0.0.0", port), Handler)
    sys.stdout.write("exposure listening on %d\n" % port)
    sys.stdout.flush()
    srv.serve_forever()


if __name__ == "__main__":
    main()
