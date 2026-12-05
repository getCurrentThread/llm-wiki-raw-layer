# -*- coding: utf-8 -*-
"""toycore: the toy sources of tests/core/toyapp (see its origins.py) read by the capture core, ORIGINS as data, so
one scenario runs through both engines and their ledgers compare: toy_a plain with the toy_last table, toy_b two-phase
behind Guard(0.9, 3, 0.01), toy_m with versions (list.json, STAMP; between runs after the pass's first file; a
"first" line's row names the container its version was first seen in)."""
import json
from pathlib import Path

from rawlayer.capture import canon, fsio
from rawlayer.core.capture import Failed, Guard, Policy, Unstable
from tests.core.toyapp import origins as toy

resolve, WORDS, PATTERNS, TOY_LAST, key = toy.resolve, toy.WORDS, toy.PATTERNS, toy.TOY_LAST, toy.key

between = None


def _lines(path, notes):
    for ln in Path(path).read_bytes().splitlines():
        if not ln.strip():
            continue
        try:
            o = json.loads(ln)
        except ValueError:
            notes["bad_line"] += 1
            continue
        if not isinstance(o, dict):
            notes["bad_line"] += 1
            continue
        if "fail" in o:
            if o["fail"] == "io":
                raise OSError(5, "toy read failure")
            raise Failed(o["fail"], o.get("note", "bad_line"))
        yield o


def _rows(path, origin, kind, notes, first=None, sid=None):
    for o in _lines(path, notes):
        ident = canon.pk_text(o.get("id"))
        if ident is None:
            notes["pk_bad"] += 1
            continue
        row = (kind, key(origin, ident), {"id": o["id"], "v": o.get("v")}, {}, o.get("t"))
        if first is not None and o.get("first"):
            row += (first.setdefault((row[1], canon.record_h(row[2], row[3])), sid),)
        yield row


def containers(origin, root, kind, notes, status="ok"):
    """One container per <name>.jsonl of root, in name order."""
    root = Path(root)
    return [{"sid": canon.source_id(root.name + "/" + p.name), "status": status, "asof": fsio.mtime_s(p),
             "rows": _rows(p, origin, kind, notes)}
            for p in sorted(root.iterdir(), key=lambda p: p.name) if p.name.endswith(".jsonl")]


def _stamp(root):
    try:
        return (Path(root) / "STAMP").read_bytes()
    except FileNotFoundError:
        return b""


def versions(origin, root, notes):
    root = Path(root)
    stamp, first = _stamp(root), {}
    listed = json.loads((root / "list.json").read_bytes())
    if not isinstance(listed, list):
        raise ValueError("list.json")
    for i, name in enumerate(sorted(listed)):
        sid, path = canon.source_id("m/" + name + ".jsonl"), root / (name + ".jsonl")
        if not path.exists():
            yield {"sid": sid, "status": "missing"}
            continue
        yield {"sid": sid, "status": "ok", "asof": fsio.mtime_s(path),
               "rows": _rows(path, origin, "rec", notes, first, sid)}
        if i == 0 and between is not None:
            between(root)
    if _stamp(root) != stamp:
        raise Unstable()


def _last(cur, rec):
    cur.execute("INSERT OR REPLACE INTO toy_last(key, h, seq) VALUES(?,?,?)", (rec["key"], rec["h"], rec["seq"]))


def _peak(inputs):
    root = inputs.toy_a
    return sum(fsio.size(p) for p in root.iterdir()) if root.is_dir() else 0


ORIGINS = {
    "toy_a": Policy(read=lambda ctx: containers("toy_a", ctx.inputs.toy_a, "item", ctx.notes), kinds=("item",),
                    day_kinds=("item",), tables=(TOY_LAST + (_last,),), peak=_peak),
    "toy_b": Policy(read=lambda ctx: containers("toy_b", ctx.inputs.toy_b, "item", ctx.notes, "clean"),
                    kinds=("item",), guard=Guard(0.9, 3, 0.01), fail=("unreadable",)),
    "toy_m": Policy(read=lambda ctx: versions("toy_m", ctx.inputs.toy_m, ctx.notes), kinds=("rec",),
                    day_kinds=("rec",), versions=True),
}
