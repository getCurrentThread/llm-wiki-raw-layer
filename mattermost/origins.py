# -*- coding: utf-8 -*-
"""mattermost's capture side: ORIGINS (the capture core's contract, rawlayer/core/capture.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

mm_archive: mattertok's archive, read whole in one stable pass between two reads of manifest.json (versions: a key
may be seen several times, in lines, files and posts). Containers, in this order: manifest.json (ch records of the
channels read), posts/<path> of each such channel in path order (post and file records; a file not there is ok when
the channel has no posts, else missing), users.json (user records; missing when not there) and, once the fetch step
keeps attached files, files.json (blob records: their pointers, never the files). A channel whose display name + LF +
name, casefolded, holds an mm_exclude pattern is not read; its file is no orphan. Mattermost value rules: SPEC 6.

mm_image_text: the text of the posts' pictures, mm:imgtext:<file id>, from the store `manage.py images mattermost`
writes (appkit/images.py). It is an origin of its own because mm_archive is read whole between two reads of
manifest.json, and the store is not part of that pass."""
import json
import os
import re
from pathlib import Path

from appkit import images
from rawlayer.capture import canon, fsio
from rawlayer.core.capture import Policy, stable

WORDS = (
    # notes
    "excluded", "slim_post", "partial_tail", "bad_line", "orphan_file", "channel_mismatch", "pk_bad",
)

PATTERNS = ()

CH_WHITELIST = ("channel_id", "type", "team_name", "channel_name", "display", "inaccessible_before")
BLOB_FIELDS = ("post_id", "sha256", "size", "path")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _lines(data, notes):
    parts = data.split(b"\n")
    if parts[-1] != b"":
        notes["partial_tail"] += 1
    for ln in parts[:-1]:
        if ln.endswith(b"\r"):
            ln = ln[:-1]
        if not ln.strip():
            continue
        try:
            o = json.loads(ln.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            notes["bad_line"] += 1
            continue
        if not isinstance(o, dict):
            notes["bad_line"] += 1
            continue
        yield o


def excluded(c, patterns):
    """mattertok is_excluded_channel: display + LF + channel_name, casefolded, contains a pattern."""
    s = (str(c.get("display") or "") + "\n" + str(c.get("channel_name") or "")).casefold()
    return any(p in s for p in patterns)


def _safe_rel(path):
    """A manifest channel path stays below posts/: relative, '/'-separated, no empty / '.' / '..' parts, and
    nothing pk_text refuses (a control character, ':', a lone surrogate)."""
    if not isinstance(path, str) or canon.pk_text(path) is None or "\\" in path:
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _posts(data, cid, notes):
    for o in _lines(data, notes):
        pid = canon.str_key(o.get("id"))
        if pid is None:
            notes["pk_bad"] += 1
            continue
        if o.get("channel_id") != cid:
            notes["channel_mismatch"] += 1
        ts = o.get("create_at")         # a positive int (never a bool), else no ts
        yield "post", f"mm:post:{pid}", o, {}, ts if type(ts) is int and ts > 0 else None
        if "_files" in o or "_reactions" in o:
            notes["slim_post"] += 1
            continue
        md = o.get("metadata")
        for f in (md.get("files") if isinstance(md, dict) else None) or []:
            fid = canon.str_key(f.get("id")) if isinstance(f, dict) else None
            if fid is None:
                notes["pk_bad"] += 1
                continue
            yield "file", f"mm:file:{fid}", f, {}, None


def _users(users, notes):
    for uid in sorted(users):
        k, v = canon.str_key(uid), users[uid]
        if k is None or not isinstance(v, dict):
            notes["pk_bad"] += 1
            continue
        native = {"id": uid}
        native.update(v)
        yield "user", f"mm:user:{k}", native, {}, None


def _blobs(stored, notes):
    for fid in sorted(stored):
        k, v = canon.str_key(fid), stored[fid]
        if k is None or not isinstance(v, dict) or v.get("path") != f"files/{fid[:2]}/{fid}" \
                or not isinstance(v.get("sha256"), str) or not _SHA256.fullmatch(v["sha256"]) \
                or type(v.get("size")) is not int or not isinstance(v.get("post_id"), str):
            notes["bad_line"] += 1
            continue
        yield "blob", f"mm:blob:{k}", {f: v[f] for f in BLOB_FIELDS}, {}, None


def _json_file(path, rows, notes, gone):
    """The container of users.json or files.json, its rows rows(value); None when the file is not there. A file
    gone between its read and its stat is status gone without rows: files.json "ok", so its blobs vanish and the
    run commits nothing (in doubt, nothing is written)."""
    sid, value = canon.source_id(path.name), None
    try:
        value = json.loads(fsio.read_shared(path))
        if not isinstance(value, dict):
            raise ValueError(path.name)
        asof = fsio.mtime_s(path)
    except FileNotFoundError:
        return None if value is None else {"sid": sid, "status": gone, "asof": None}
    except (OSError, ValueError):
        notes["read_error"] += 1
        return {"sid": sid, "status": "error", "asof": None}
    return {"sid": sid, "status": "ok", "asof": asof, "rows": rows(value, notes)}


def containers(root, data, notes, patterns=()):
    """The containers of one pass over the archive at root whose manifest.json holds data; patterns: the casefolded
    channel exclusions."""
    root = Path(root)
    channels = json.loads(data).get("channels")
    if not isinstance(channels, dict):
        raise ValueError("manifest channels")
    referenced, chs, files = set(), [], []
    for cid in sorted(channels):
        c = channels[cid]
        if not isinstance(c, dict):
            notes["bad_line"] += 1
            continue
        if isinstance(c.get("path"), str):
            referenced.add(c["path"])       # an excluded channel's file is known, not an orphan
        if excluded(c, patterns):
            notes["excluded"] += 1
            continue
        k = canon.str_key(c.get("channel_id"))
        if k is None:
            notes["pk_bad"] += 1
        else:
            chs.append(("ch", f"mm:ch:{k}", {f: c[f] for f in CH_WHITELIST if f in c}, {}, None))
        if not _safe_rel(c.get("path")):
            notes["bad_line"] += 1          # missing, absolute, or leaving posts/ (traversal)
            continue
        files.append(("posts/" + c["path"], cid, c))
    yield {"sid": canon.source_id("manifest.json"), "status": "ok", "asof": fsio.mtime_s(root / "manifest.json"),
           "rows": chs}
    for rel, cid, c in sorted(files, key=lambda t: t[0]):
        sid, p = canon.source_id(rel), root.joinpath(*rel.split("/"))
        try:
            data = fsio.read_shared(p)
        except FileNotFoundError:
            yield {"sid": sid, "status": "ok" if c.get("post_count") == 0 else "missing", "asof": None}
            continue
        except OSError:
            notes["read_error"] += 1
            yield {"sid": sid, "status": "error", "asof": None}
            continue
        yield {"sid": sid, "status": "ok", "asof": fsio.mtime_s(p), "rows": _posts(data, cid, notes)}
    # os.walk, not Path.walk: Path.walk lists links and junctions as files and never enters a junction, which would
    # change the orphan count the manifest records
    posts = root / "posts"
    for dp, _d, fs in os.walk(posts):
        notes["orphan_file"] += sum(f.endswith(".jsonl") and Path(dp, f).relative_to(posts).as_posix() not in referenced
                                    for f in fs)
    yield _json_file(root / "users.json", _users, notes, "missing") or \
        {"sid": canon.source_id("users.json"), "status": "missing", "asof": None}
    stored = _json_file(root / "files.json", _blobs, notes, "ok")
    if stored is not None:              # a config that keeps no files sees no change
        yield stored


def read(ctx):
    root = Path(ctx.inputs.mm_archive)
    patterns = [p.casefold() for p in ctx.cfg.mm_exclude]
    return stable(root / "manifest.json", lambda data: containers(root, data, ctx.notes, patterns))


ORIGINS = {
    "mm_archive": Policy(read=read, kinds=("ch", "post", "file", "user", "blob"), day_kinds=("post",), versions=True),
    "mm_image_text": Policy(read=images.reader, kinds=(images.KIND,)),
}
