# -*- coding: utf-8 -*-
"""gmail's capture side: ORIGINS (the registry's contract, rawlayer/registry.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

Lazy bounded partitions and nonshrinking state shards; no reader exclusions."""
import re
from pathlib import Path
from appkit.archive import strict_json
from rawlayer.capture import canon, fsio
from rawlayer.capture.model import Container, ContainerError, Obs
from appkit.archive import ArchiveOrigin


# Last millisecond whose KST day is representable by the core's calendar.
MAX_MS = 253402268399999


def gm_id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{1,16}", value) else None


WORDS = ("bad_file", "pk_bad", "ts_bad", "orphan_file", "gmail", "app", "authenticated", "auth_required",
         "account_changed", "http_status", "messages_written", "partitions_written",
         "errors", "limited", "requests", "excluded",
         "api_error", "bad_response", "transport_error", "unsafe_token_path",
         "bad_archive", "collector_busy", "archive_busy", "unsafe_path", "error_type")
PATTERNS = ()


MAX_BYTES = 16 * 1024 * 1024


def safe_rel(rel, folder):
    pattern = r"exports/[0-9]{8}T[0-9]{12}Z\.json" if folder == "exports" else r"state/[0-9a-f]{1,2}\.json"
    return isinstance(rel, str) and re.fullmatch(pattern, rel) is not None


def partition(data):
    if len(data) > MAX_BYTES:
        raise ValueError("partition cap")
    obj = strict_json(data)
    if not isinstance(obj, dict) or obj.get("version") != 1 or not isinstance(obj.get("messages"), list) \
            or len(obj["messages"]) > 100000 or not all(isinstance(v, dict) for v in obj["messages"]):
        raise ValueError("partition")
    return obj["messages"]


def _state(value):
    if not isinstance(value, dict) or not isinstance(value.get("label_ids"), list) \
            or not all(isinstance(v, str) for v in value["label_ids"]) \
            or value["label_ids"] != sorted(set(value["label_ids"])):
        raise ValueError("state")
    if not all(canon.str_key(v) for v in value["label_ids"]):
        return None     # a label ID that cannot be a key part skips its state (pk_bad), not the whole shard
    result = {"label_ids": value["label_ids"]}
    if "_removedAt" in value:
        if not isinstance(value["_removedAt"], str):
            raise ValueError("tombstone")
        result["_removedAt"] = value["_removedAt"]
    return result


def containers(root):
    root = Path(root)
    manifest = root / "manifest.json"
    root_resolved = root.resolve()
    if not manifest.resolve().is_relative_to(root_resolved):
        raise ValueError("path")
    before = fsio.read_shared(manifest)
    man = strict_json(before)
    if not isinstance(man, dict) or man.get("version") != 1:
        raise ValueError("manifest")
    out, paths, seen_messages = [], [], set()
    for field, folder in (("files", "exports"), ("state_files", "state")):
        files = man.get(field)
        if not isinstance(files, list) or not all(isinstance(v, str) for v in files) \
                or files != sorted(set(files)):
            raise ValueError("files")
        paths.extend((rel, folder) for rel in files)
    referenced = {rel for rel, _ in paths}
    paths.append(("labels.json", "labels"))
    for rel, folder in paths:
        c = Container(rel, canon.source_id(rel))

        def read(rel=rel, folder=folder, c=c):
            try:
                if folder != "labels" and not safe_rel(rel, folder):
                    raise ValueError("path")
                path = root / rel
                if not path.resolve().is_relative_to(root_resolved):
                    raise ValueError("path")
                data = fsio.read_shared(path)
                c.asof_s = fsio.mtime_s(path)
                obs = []
                if folder == "exports":
                    for value in partition(data):
                        ident = gm_id(value.get("id"))
                        if ident is None or gm_id(value.get("thread_id")) is None:
                            c.notes["pk_bad"] += 1
                            continue
                        ts = value.get("internal_date_ms")
                        # one message's bad date skips that message, not every message of its partition
                        if type(ts) is not int or not 0 <= ts <= MAX_MS:
                            c.notes["ts_bad"] += 1
                            continue
                        if not isinstance(value.get("body_text"), str) or not isinstance(value.get("attachments"), list):
                            raise ValueError("message")
                        if any(k in value for k in ("label_ids", "_removedAt", "raw", "attachmentId")):
                            raise ValueError("immutable content")
                        obs.append(Obs("msg", "gm:msg:" + ident, value, {}, ts, c.asof_s))
                    ids = [ob.key for ob in obs]
                    if len(set(ids)) != len(ids) or seen_messages.intersection(ids):
                        raise ValueError("duplicate content")
                else:
                    values = strict_json(data)
                    if not isinstance(values, dict):
                        raise ValueError("objects")
                    for ident, value in sorted(values.items()):
                        if (gm_id(ident) if folder == "state" else canon.str_key(ident)) is None:
                            c.notes["pk_bad"] += 1
                            continue
                        if folder == "state":
                            if ident[:2] != Path(rel).stem:
                                raise ValueError("shard")
                            native, kind = _state(value), "lbls"
                            if native is None:
                                c.notes["pk_bad"] += 1
                                continue
                        else:
                            if not isinstance(value, dict) or value.get("id") != ident \
                                    or not all(isinstance(value.get(k), str) for k in ("name", "type")):
                                raise ValueError("label")
                            native, kind = {k: value[k] for k in ("id", "name", "type", "_removedAt") if k in value}, "label"
                        obs.append(Obs(kind, f"gm:{kind}:{ident}", native, {}, src_asof_s=c.asof_s))
                # one check, after the data: a fetch that ran at any time since `before` was read is caught here
                if fsio.read_shared(manifest) != before:
                    raise ValueError("unstable")
                if folder == "exports":
                    seen_messages.update(ob.key for ob in obs)
                yield from obs
            except (OSError, ValueError, TypeError, AttributeError):
                raise ContainerError("error", "bad_file") from None

        c.iter_obs = read
        out.append(c)
    if out:
        for folder in ("exports", "state"):
            for path in (root / folder).rglob("*.json"):
                if path.relative_to(root).as_posix() not in referenced:
                    out[-1].notes["orphan_file"] += 1
    if fsio.read_shared(manifest) != before:
        raise ValueError("unstable")
    return out


class GmArchive(ArchiveOrigin):
    name = "gm_archive"
    kinds = frozenset({"msg", "lbls", "label"})
    day_kinds = frozenset({"msg"})
    peak = (("exports", "*.json"), ("state", "*.json"))

    def read(self, ctx):
        self.fetch(ctx)
        return containers(ctx.inputs.gm_archive)


ORIGINS = (GmArchive,)
