# -*- coding: utf-8 -*-
"""discord's capture side: ORIGINS (the capture core's contract, rawlayer/core/capture.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

dc_archive: DiscordChatExporter JSON partitions under exports/, listed per channel by the archive's manifest.json and
read in its order in one stable pass (versions). Containers, in this order: per channel (id order)
"manifest.json#ch/<id>" (its ch record) and its partitions (msg records); per guild of a channel read,
"manifest.json#g/<id>" (its guild record); users.json (user records). A channel whose guild name, category and name,
LF-joined and casefolded, hold a dc_exclude pattern is not read; a channel whose listing or partitions cannot be
trusted is an error with all its safe partitions. Partitions are immutable refresh copies: a message version keeps
the partition it was first seen in during the pass, and the version seen last is still the head (A -> B -> A)."""
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from appkit.archive import orphans, partitions, strict_json
from rawlayer.capture import canon, fsio
from rawlayer.capture.canon import str_key as dc_id
from rawlayer.core.capture import Policy, size, stable


def snowflake_ms(value):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal():
        return None
    ident = int(value)
    return (ident >> 22) + 1420070400000 if 0 < ident < 2 ** 63 else None


WORDS = ("excluded", "orphan_file", "bad_file", "count_mismatch", "channel_mismatch", "order_bad", "pk_bad")
PATTERNS = ()


CH_FIELDS = ("id", "type", "guild_id", "parent_id", "category_id", "category", "name", "topic")
MSG_FIELDS = ("id", "type", "timestamp", "timestampEdited", "isPinned", "content",
              "_removedAt")     # only in archives of the API source removed in fe0eebe


def _text_projection(value, field=""):
    if isinstance(value, list):
        return [_text_projection(v, field) for v in value]
    if isinstance(value, dict):
        return {k: _text_projection(v, k) for k, v in value.items()
                if k in ("title", "description", "text", "content", "name", "value", "fields",
                         "url", "author", "footer", "inline")}
    if field == "url" and isinstance(value, str) and value.startswith(("https://", "http://")):
        u = urlsplit(value)
        return urlunsplit((u.scheme, u.netloc, u.path, "", ""))
    return value


def msg_native(message):
    """Shared projection contract; display and CDN rotation never change the signature."""
    out = {f: message[f] for f in MSG_FIELDS if f in message}
    author = message.get("author")
    out["author"] = {"id": author.get("id")} if isinstance(author, dict) else {}
    for field, fields in (("attachments", ("id", "fileName", "fileSizeBytes")),
                          ("stickers", ("id", "name"))):
        values = message.get(field)
        out[field] = [{k: v[k] for k in fields if k in v} for v in values if isinstance(v, dict)] \
            if isinstance(values, list) else []
    for field in ("embeds", "forwardedMessage"):
        if field in message:
            out[field] = _text_projection(message[field])
    for field, fields in (("reference", ("messageId", "channelId", "guildId")),
                          ("interaction", ("id", "name"))):
        value = message.get(field)
        if isinstance(value, dict):
            out[field] = {k: value[k] for k in fields if k in value}
    return out


def _safe_rel(rel):
    return isinstance(rel, str) and rel.startswith("exports/") and rel.endswith(".json") \
        and not any(x in rel for x in '\\:*?"<>|') and rel.isprintable() \
        and all(p not in ("", ".", "..") for p in rel.split("/"))


def _project(messages):
    # Projection may reject malformed URLs: it completes before any of the channel's observations is added, so a
    # bad partition cannot discard healthy channels.
    projected = []
    for msg in messages:
        mid = dc_id(msg.get("id"))
        ts_ms = snowflake_ms(mid)
        projected.append((mid, ts_ms, msg_native(msg)) if ts_ms is not None else None)
    return projected


def _listed(path, rel, rows):
    """An ok container whose records carry no source time; path is stat'ed as the old reader did, so a file gone by
    then fails here (OSError)."""
    fsio.mtime_s(path)
    return {"sid": canon.source_id(rel), "status": "ok", "asof": None, "rows": rows}


def _msgs(cid, sid, messages, first, notes):
    for msg in messages:
        if msg is None:
            notes["pk_bad"] += 1
            continue
        mid, ts_ms, native = msg
        key = f"dc:msg:{cid}:{mid}"
        # a refresh copy names the partition its version was first seen in: no source-only churn
        yield "msg", key, native, {}, ts_ms, first.setdefault((key, canon.record_h(native, {})), sid)


def _users(users, notes):
    for uid, user in sorted(users.items()):
        if dc_id(uid) is None or not isinstance(user, dict) or user.get("id") != uid:
            notes["pk_bad"] += 1
            continue
        yield "user", "dc:user:" + uid, {k: user[k] for k in ("id", "name", "isBot", "nicks") if k in user}, {}, None


def containers(root, data, notes, patterns=()):
    """The containers of one pass over the archive at root whose manifest.json holds data; patterns: the casefolded
    channel exclusions."""
    root = Path(root)
    manifest, man = root / "manifest.json", strict_json(data)
    if not isinstance(man, dict) or man.get("version") != 1 or not isinstance(man.get("channels"), dict) \
            or not isinstance(man.get("guilds"), dict):
        raise ValueError("manifest")
    guilds, first, referenced = set(), {}, set()
    for cid, ch in sorted(man["channels"].items()):
        if not isinstance(ch, dict):
            raise ValueError("channel")
        files = ch.get("files")
        malformed = not isinstance(files, list)
        if malformed:
            files = []
        referenced.update(r for r in files if isinstance(r, str))
        gid = dc_id(ch.get("guild_id"))
        guild = man["guilds"].get(gid, {})
        if not isinstance(guild, dict):
            raise ValueError("guild")
        label = "\n".join(str(v or "") for v in (guild.get("name"), ch.get("category"), ch.get("name"))).casefold()
        if any(p in label for p in patterns):
            notes["excluded"] += 1
            continue
        if dc_id(cid) is None:          # no key can sit under an id that cannot be a key part: no container
            notes["pk_bad"] += 1
            continue
        head = "manifest.json#ch/" + cid
        if ch.get("id") != cid or gid is None:
            notes["pk_bad"] += 1
            yield {"sid": canon.source_id(head), "status": "error"}
            continue
        # a failed partition fails every container of the channel, its ch record included
        failure, parsed = ("bad_file", []) if malformed else partitions(
            root, files, _safe_rel, (root / "exports",), "messages", "messageCount",
            lambda o, cid=cid: isinstance(o.get("channel"), dict) and o["channel"].get("id") == cid,
            "channel_mismatch", _project)
        if failure:
            notes[failure] += 1
            for rel in [head] + [r for r in files if _safe_rel(r)]:
                yield {"sid": canon.source_id(rel), "status": "error"}
            continue
        yield _listed(manifest, head, [("ch", "dc:ch:" + cid, {k: ch[k] for k in CH_FIELDS if k in ch}, {}, None)])
        guilds.add(gid)
        for rel, path, messages in parsed:
            sid = canon.source_id(rel)
            yield {"sid": sid, "status": "ok", "asof": fsio.mtime_s(path),
                   "rows": _msgs(cid, sid, messages, first, notes)}
    for gid in sorted(guilds):
        guild, head = man["guilds"].get(gid), "manifest.json#g/" + gid
        if not isinstance(guild, dict) or guild.get("id") != gid:
            notes["pk_bad"] += 1
            yield {"sid": canon.source_id(head), "status": "error"}
            continue
        yield _listed(manifest, head, [("guild", "dc:guild:" + gid, {k: guild[k] for k in ("id", "name") if k in guild},
                                        {}, None)])
    path = root / "users.json"
    try:
        users = strict_json(fsio.read_shared(path))
        if not isinstance(users, dict):
            raise ValueError("users")
        c = _listed(path, "users.json", _users(users, notes))
    except (OSError, ValueError):
        notes["bad_file"] += 1
        c = {"sid": canon.source_id("users.json"), "status": "error"}
    yield c
    notes["orphan_file"] += orphans(root, referenced)


def read(ctx):
    root = Path(ctx.inputs.dc_archive)
    patterns = [p.casefold() for p in ctx.cfg.dc_exclude]
    return stable(root / "manifest.json", lambda data: containers(root, data, ctx.notes, patterns))


ORIGINS = {
    "dc_archive": Policy(read=read, kinds=("guild", "ch", "msg", "user"), day_kinds=("msg",), versions=True,
                         peak=lambda inputs: size(inputs.dc_archive, "exports/**/*.json")),
}
