# -*- coding: utf-8 -*-
"""notion's capture side: ORIGINS (the capture core's contract, rawlayer/core/capture.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

nt_archive: the fetch step's archive, one atomically replaced JSON snapshot per container, read container by
container: pages/<id[:2]>/<id>.json (the page record, its blocks and comments), ds/<id>.json (a data source record)
and users.json (user records). A container is read and checked whole before its first row (all or nothing:
bad_file); every record carries its file's mtime. A tombstone (a page's _gone_at) keeps all its keys.
ds/ and _gone_at come only from the API source removed in fe0eebe; they are read on, as a known key that vanished would
make the origin suspect."""
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from appkit.archive import strict_json
from rawlayer.capture import canon, fsio
from rawlayer.capture.canon import iso_ms
from rawlayer.core.capture import Failed, Policy, size


def nt_id(value):
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


WORDS = ("bad_file", "pk_bad")
PATTERNS = ()


# Strip temporary file signatures while preserving document content.
def project(value, field="", media=False):
    media = media or field in ("image", "file", "pdf", "video", "audio", "icon", "cover", "files")
    if isinstance(value, list):
        return [project(v, field, media) for v in value]
    if isinstance(value, dict):
        # Formula and rollup are computed, not authored content.
        return {k: project(v, k, media if k not in ("rich_text", "caption", "text", "link") else False)
                for k, v in value.items()
                if not (k == "expiry_time" and media)
                and not (k in ("formula", "rollup") and value.get("type") == k
                         and isinstance(v, dict) and "type" in v)}
    if isinstance(value, str):
        if field in ("id", "page_id", "block_id", "database_id", "data_source_id", "workspace_id"):
            return nt_id(value) or value
        if media and field == "url" and value.startswith(("https://", "http://")):
            url = urlsplit(value)
            return urlunsplit((url.scheme, url.netloc, url.path, "", ""))
    return value


def _objects(value):
    if isinstance(value, dict):
        values = value.values()
    elif isinstance(value, list):
        values = value
    else:
        raise ValueError("objects")
    result = {}
    for obj in values:
        if not isinstance(obj, dict) or nt_id(obj.get("id")) is None:
            raise ValueError("id")
        result[nt_id(obj["id"])] = project(obj)
    return result


def _page(obj, expected):
    page = obj.get("page")
    if not isinstance(page, dict) or nt_id(page.get("id")) != expected:
        raise ValueError("page")
    page = project(page)
    if "_gone_at" in obj:
        page["_gone_at"] = obj["_gone_at"]
    blocks, comments = _objects(obj.get("blocks", {})), _objects(obj.get("comments", {}))
    order, seen = [], set()
    if not isinstance(obj.get("order"), list):
        raise ValueError("order")
    for entry in obj["order"]:
        if not isinstance(entry, list) or len(entry) != 3:
            raise ValueError("order")
        bid, depth, parent = entry
        if parent is not None and nt_id(parent) is None:
            raise ValueError("order parent")
        bid, parent = nt_id(bid), nt_id(parent) if parent is not None else None
        if bid not in blocks or isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
            raise ValueError("order")
        if bid not in seen:
            order.append([bid, depth, parent])
            seen.add(bid)
    result = [("page", "nt:page:" + expected, page, {"order": order}, iso_ms(page.get("last_edited_time")))]
    for kind, values in (("block", blocks), ("comment", comments)):
        for ident, value in sorted(values.items()):
            result.append((kind, f"nt:{kind}:{expected}:{ident}", value, {},
                           iso_ms(value.get("last_edited_time") or value.get("created_time"))))
    return result


def _rows(c, path, rel, within):
    """The rows of one container, read whole before the first is given; sets c["asof"]. Failed(error, bad_file)
    when it cannot be trusted."""
    try:
        if not path.resolve().is_relative_to(within):
            raise ValueError("path")
        obj = strict_json(fsio.read_shared(path))
        c["asof"] = fsio.mtime_s(path)
        if rel.startswith("pages/"):
            ident = nt_id(path.stem)
            # one spelling per page id (uuid.UUID reads many): two files must never yield one key
            if ident is None or rel != f"pages/{ident[:2]}/{ident}.json" or not isinstance(obj, dict):
                raise ValueError("page")
            rows = _page(obj, ident)
        elif rel.startswith("ds/"):
            ident = nt_id(path.stem)
            if not isinstance(obj, dict) or ident != path.stem or nt_id(obj.get("id")) != ident:
                raise ValueError("ds")
            rows = [("ds", "nt:ds:" + ident, project(obj), {}, None)]
        else:
            rows = [("user", "nt:user:" + ident, value, {}, None) for ident, value in sorted(_objects(obj).items())]
        yield from rows
    except (OSError, ValueError, AttributeError, TypeError):
        raise Failed("error", "bad_file") from None


def containers(root):
    """The containers of the archive at root, all listed before any is read."""
    root = Path(root)
    if not root.is_dir():
        raise OSError("archive missing")
    within, out = root.resolve(), []
    for path in sorted((root / "pages").rglob("*.json")) + sorted((root / "ds").glob("*.json")) + [root / "users.json"]:
        rel = path.relative_to(root).as_posix()
        c = {"sid": canon.source_id(rel), "status": "ok", "asof": None}
        c["rows"] = _rows(c, path, rel, within)
        out.append(c)
    return out


ORIGINS = {
    "nt_archive": Policy(read=lambda ctx: containers(ctx.inputs.nt_archive),
                         kinds=("page", "block", "comment", "ds", "user"), day_kinds=("block",),
                         peak=lambda inputs: size(inputs.nt_archive, "**/*.json")),
}
