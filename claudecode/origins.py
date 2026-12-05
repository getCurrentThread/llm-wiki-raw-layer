# -*- coding: utf-8 -*-
"""claudecode's capture side: ORIGINS (the capture core's contract, rawlayer/core/capture.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

Immutable Claude Code partitions, listed by the archive's manifest.json and read in its order in one stable pass.
Containers: "manifest.json#container/<id>" (no rows: it says the conversation is listed) and each partition's
relpath; a conversation whose listing or partitions cannot be trusted is an error with all its safe partitions."""
from pathlib import Path

from appkit.archive import orphans, partitions, strict_json
from rawlayer.capture import fsio
from rawlayer.capture.canon import iso_ms, source_id, str_key as cc_id
from rawlayer.core.capture import Policy, size, stable

WORDS = ("orphan_file", "bad_file", "count_mismatch", "container_mismatch", "order_bad", "pk_bad", "ts_bad")
PATTERNS = ()


def _safe_rel(rel, cid):
    return isinstance(rel, str) and rel.startswith(f"exports/{cid}/") and rel.endswith(".json") \
        and not any(x in rel for x in ("\\", ":", "\x00")) \
        and len(rel.split("/")) == 3 and all(p not in ("", ".", "..") for p in rel.split("/"))


def _rows(cid, rows, notes):
    for row in rows:
        uuid = cc_id(row.get("uuid"))
        if uuid is None:
            notes["pk_bad"] += 1
            continue
        ts_ms = iso_ms(row.get("ts"))
        if ts_ms is None:
            notes["ts_bad"] += 1
            continue
        yield "msg", f"cc:msg:{cid}:{uuid}", row, {}, ts_ms


def containers(root, data, notes):
    """The containers of the archive at root whose manifest.json holds data."""
    root = Path(root)
    man = strict_json(data)
    if not isinstance(man, dict) or type(man.get("version")) is not int or man["version"] != 1 \
            or not isinstance(man.get("containers"), dict):
        raise ValueError("manifest")
    referenced = set()
    for cid, info in sorted(man["containers"].items()):
        files = info.get("files") if isinstance(info, dict) else None
        failure = None
        if not isinstance(files, list):
            files, failure = [], "bad_file"
        referenced.update(r for r in files if isinstance(r, str))
        safe = lambda r, cid=cid: _safe_rel(r, cid)  # noqa: E731
        if cc_id(cid) is None or not isinstance(info, dict) or info.get("id") != cid:
            failure = "pk_bad"
        if failure is None:
            failure, parsed = partitions(root, files, safe, (root / "exports" / cid, root), "rows", "rowCount",
                                         lambda o, cid=cid: o.get("container") == cid, "container_mismatch")
        head = "manifest.json#container/" + cid
        if failure:
            notes[failure] += 1
            for rel in [head] + [r for r in files if safe(r)]:
                yield {"sid": source_id(rel), "status": "error"}
            continue
        yield {"sid": source_id(head), "status": "ok", "asof": None}
        for rel, path, rows in parsed:
            yield {"sid": source_id(rel), "status": "ok", "asof": fsio.mtime_s(path), "rows": _rows(cid, rows, notes)}
    notes["orphan_file"] += orphans(root, referenced)


def read(ctx):
    root = Path(ctx.inputs.cc_archive)
    return stable(root / "manifest.json", lambda data: containers(root, data, ctx.notes))


ORIGINS = {
    "cc_archive": Policy(read=read, kinds=("msg",), day_kinds=("msg",), versions=True,
                         peak=lambda inputs: size(inputs.cc_archive, "**/*.json")),
}
