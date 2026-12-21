"""Exposure stage 2: version text and order per ecosystem (stage-2 spec, "Versions").

order(ecosystem, text) -> comparable key; equal keys <=> the same version.
Raises ValueError when `text` is not a str, not ASCII, longer than 64 characters, or not a
version of that ecosystem.
"""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")

NUM = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({NUM})\.({NUM})\.({NUM})")
_IDENT = r"[0-9A-Za-z-]+"
_WREN = re.compile(rf"({NUM})\.({NUM})\.({NUM})"
                   rf"(?:-({_IDENT}(?:\.{_IDENT})*))?"
                   rf"(?:\+({_IDENT}(?:\.{_IDENT})*))?")
_NUMERIC = re.compile(r"[0-9]+")
_NUMBER = re.compile(NUM)
_HERON = re.compile(rf"(?:({NUM})!)?({NUM}(?:\.{NUM}){{0,4}})"
                    rf"(?:(a|b|rc)({NUM})|\.(post|dev)({NUM}))?")
_CRANE = re.compile(rf"(?:({NUM}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_RUNS = re.compile(r"([^0-9]*)([0-9]*)")
_LONG_DIGITS = re.compile(r"[0-9]{10,}")

_SUFFIX_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


def _plain(text):
    m = _PLAIN.fullmatch(text)
    if not m:
        raise ValueError("not a plain version")
    return tuple(int(g) for g in m.groups())


def _wren(text):
    m = _WREN.fullmatch(text)
    if not m:
        raise ValueError("not a wren version")
    core = tuple(int(m.group(i)) for i in (1, 2, 3))
    pre = m.group(4)
    if pre is None:
        return core + ((1,),)
    ids = []
    for ident in pre.split("."):
        if _NUMERIC.fullmatch(ident):
            if not _NUMBER.fullmatch(ident):
                raise ValueError("numeric pre-release identifier is not a number")
            ids.append((1, int(ident)))
        else:
            ids.append((0, ident))
    return core + ((0, tuple(ids)),)


def _heron(text):
    m = _HERON.fullmatch(text)
    if not m:
        raise ValueError("not a heron version")
    epoch = int(m.group(1)) if m.group(1) is not None else 0
    release = [int(x) for x in m.group(2).split(".")]
    release += [0] * (5 - len(release))
    if m.group(3) is not None:
        kind, n = m.group(3), int(m.group(4))
    elif m.group(5) is not None:
        kind, n = m.group(5), int(m.group(6))
    else:
        kind, n = None, 0
    return (epoch, tuple(release), _SUFFIX_RANK[kind], n)


def _char_weight(c):
    if c == "~":
        return -1
    if c.isalpha():
        return ord(c)          # 65..122, all above the end of a run (0)
    if c == ".":
        return 200
    if c == "+":
        return 201
    raise ValueError("bad character")


_END = (0,)


@functools.total_ordering
class _Part:
    """A crane upstream part or revision, compared by alternating runs."""
    __slots__ = ("runs",)

    def __init__(self, text):
        runs = []
        pos = 0
        while pos < len(text):
            m = _RUNS.match(text, pos)
            nd, dg = m.group(1), m.group(2)
            runs.append((tuple(_char_weight(c) for c in nd) + _END, int(dg) if dg else 0))
            pos = m.end()
        empty = (_END, 0)
        while runs and runs[-1] == empty:
            runs.pop()
        self.runs = tuple(runs)

    def __eq__(self, other):
        return isinstance(other, _Part) and self.runs == other.runs

    def __hash__(self):
        return hash(self.runs)

    def __lt__(self, other):
        a, b = self.runs, other.runs
        empty = (_END, 0)
        for i in range(max(len(a), len(b))):
            x = a[i] if i < len(a) else empty
            y = b[i] if i < len(b) else empty
            if x != y:
                return x < y
        return False

    def __repr__(self):
        return "_Part(%r)" % (self.runs,)


def _crane(text):
    m = _CRANE.fullmatch(text)
    if not m or _LONG_DIGITS.search(text):
        raise ValueError("not a crane version")
    epoch = int(m.group(1)) if m.group(1) is not None else 0
    revision = m.group(3) if m.group(3) is not None else "0"
    return (epoch, _Part(m.group(2)), _Part(revision))


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@functools.lru_cache(maxsize=200000)
def _order(ecosystem, text):
    return _PARSERS[ecosystem](text)


def order(ecosystem, text):
    """A comparable key for version `text` in `ecosystem`; equal keys <=> same version."""
    if ecosystem not in _PARSERS:
        raise ValueError("unknown ecosystem")
    if not isinstance(text, str) or len(text) > 64 or not text.isascii():
        raise ValueError("not a version")
    return _order(ecosystem, text)


def is_version(ecosystem, text):
    try:
        order(ecosystem, text)
        return True
    except ValueError:
        return False
