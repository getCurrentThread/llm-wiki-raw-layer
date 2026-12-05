# -*- coding: utf-8 -*-
"""toyapp's capture side: its inputs (resolve), vocabulary (WORDS, PATTERNS), readers and ORIGINS.

The toy sources: one directory per origin (a, b, m), every container a file <name>.jsonl of JSON lines.

  {"id": "<id>", "v": <any JSON>, "t": <ms>}   one row, key toy:<origin>:<id> (native {"id", "v"}); an id
                                                canon.pk_text refuses is note pk_bad, skipped (as the apps' readers)
  {"fail": "io"}                                reading the container fails with OSError
  {"fail": "<status>", "note": "<note>"}        the container fails with Failed(status, note)
  a line that is not a JSON object              note bad_line, skipped

toy_a: plain, the toy_last table and a peak. toy_b: pending and absent behind Guard(0.9, 3, 0.01), its containers
"clean", a failed one "unreadable". toy_m: with versions; list.json names the containers (["c1", ...]) and a listed
container without its file is "missing"; one pass reads STAMP before and after, a changed STAMP is Unstable;
`between` (tests) runs after the pass's first file; a line with "first": 1 is a refresh copy, its row names the
container its version was first seen in during the pass."""
import json
from pathlib import Path

from rawlayer.capture import canon, fsio
from rawlayer.core.capture import Failed, Guard, Policy, Unstable


def resolve(cfg):
    root = Path(cfg.sources["toy_dir"])
    return {"toy_a": root / "a", "toy_b": root / "b", "toy_m": root / "m"}


WORDS = ("bad_line", "pk_bad")

PATTERNS = (
    r"^toy:[a-z_]+:[a-z0-9]+$",         # key (pending lists); an id with other characters is unprintable
)

between = None


def key(origin, ident):
    return f"toy:{origin}:{ident}"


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


TOY_LAST = ("toy_last", "CREATE TABLE IF NOT EXISTS toy_last(key TEXT PRIMARY KEY, h TEXT NOT NULL,\n"
                        "  seq INTEGER NOT NULL) WITHOUT ROWID;")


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
