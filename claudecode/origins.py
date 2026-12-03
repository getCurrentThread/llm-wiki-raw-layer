# -*- coding: utf-8 -*-
"""claudecode's capture side: ORIGINS (the registry's contract, rawlayer/registry.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

Immutable Claude Code partitions, read in manifest order in one stable pass."""
from rawlayer.capture.model import Obs
from rawlayer.capture.canon import iso_ms, str_key as cc_id
from appkit.archive import ArchiveOrigin, ArchivePass
from rawlayer.capture.origins import MultiVersionMixin


WORDS = ("orphan_file", "bad_file", "count_mismatch", "container_mismatch", "order_bad", "pk_bad", "ts_bad")
PATTERNS = ()


def _safe_rel(rel, cid):
    return isinstance(rel, str) and rel.startswith(f"exports/{cid}/") and rel.endswith(".json") \
        and not any(x in rel for x in ("\\", ":", "\x00")) \
        and len(rel.split("/")) == 3 and all(p not in ("", ".", "..") for p in rel.split("/"))


def read_once(root, denylist, origin):
    ap = ArchivePass(root, denylist, origin)
    man, rd = ap.man, ap.rd
    if not isinstance(man, dict) or type(man.get("version")) is not int or man["version"] != 1 \
            or not isinstance(man.get("containers"), dict):
        raise ValueError("manifest")
    for cid, info in sorted(man["containers"].items()):
        files = info.get("files") if isinstance(info, dict) else None
        failure = None
        if not isinstance(files, list):
            files, failure = [], "bad_file"
        ap.referenced.update(r for r in files if isinstance(r, str))
        safe = lambda r, cid=cid: _safe_rel(r, cid)  # noqa: E731
        if cc_id(cid) is None or not isinstance(info, dict) or info.get("id") != cid:
            failure = "pk_bad"
        if failure is None:
            failure, parsed = ap.partitions(files, safe, (ap.root / "exports" / cid, ap.root), "rows", "rowCount",
                                            lambda o, cid=cid: o.get("container") == cid, "container_mismatch")
        if failure:
            ap.failed(failure, "manifest.json#container/" + cid, files, safe)
            continue
        ap.container("manifest.json#container/" + cid)
        for rel, path, rows in parsed:
            sid = ap.container(rel, path=path)
            for row in rows:
                uuid = cc_id(row.get("uuid"))
                if uuid is None:
                    rd.notes["pk_bad"] += 1
                    continue
                ts_ms = iso_ms(row.get("ts"))
                if ts_ms is None:
                    rd.notes["ts_bad"] += 1
                    continue
                rd.add(Obs("msg", f"cc:msg:{cid}:{uuid}", row, {}, ts_ms, rd.asof[sid]), sid)
    return ap.finish()


class CcArchive(MultiVersionMixin, ArchiveOrigin):
    name = "cc_archive"
    kinds = day_kinds = frozenset({"msg"})
    peak = (("", "**/*.json"),)

    def read_once(self, ctx):
        self.fetch(ctx)
        return read_once(ctx.inputs.cc_archive, ctx.denylist, self.name)


ORIGINS = (CcArchive,)
