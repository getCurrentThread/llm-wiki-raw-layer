# -*- coding: utf-8 -*-
"""discord's capture side: ORIGINS (the registry's contract, rawlayer/registry.py), the strings its
reader puts in manifests (WORDS, PATTERNS) and the reader itself.

DCE JSON partitions, observed in manifest order within one stable pass."""
from urllib.parse import urlsplit, urlunsplit
from appkit.archive import strict_json
from rawlayer.capture import canon, fsio
from rawlayer.capture.model import Obs
from rawlayer.capture.canon import str_key as dc_id
from appkit.archive import ArchiveOrigin, ArchivePass
from rawlayer.capture.origins import MultiVersionMixin


def snowflake_ms(value):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal():
        return None
    ident = int(value)
    return (ident >> 22) + 1420070400000 if 0 < ident < 2 ** 63 else None


WORDS = ("excluded", "orphan_file", "bad_file", "count_mismatch", "channel_mismatch", "order_bad", "pk_bad")
PATTERNS = ()


CH_FIELDS = ("id", "type", "guild_id", "parent_id", "category_id", "category", "name", "topic")
MSG_FIELDS = ("id", "type", "timestamp", "timestampEdited", "isPinned", "content", "_removedAt")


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


def read_once(root, patterns, denylist, origin):
    ap = ArchivePass(root, denylist, origin)
    man, rd, container = ap.man, ap.rd, ap.container
    if not isinstance(man, dict) or man.get("version") != 1 or not isinstance(man.get("channels"), dict) \
            or not isinstance(man.get("guilds"), dict):
        raise ValueError("manifest")
    guilds, first_sources = set(), {}
    for cid, ch in sorted(man["channels"].items()):
        if not isinstance(ch, dict):
            raise ValueError("channel")
        files = ch.get("files")
        if not isinstance(files, list):
            files = []
            malformed = True
        else:
            malformed = False
        ap.referenced.update(r for r in files if isinstance(r, str))
        gid = dc_id(ch.get("guild_id"))
        guild = man["guilds"].get(gid, {})
        if not isinstance(guild, dict):
            raise ValueError("guild")
        label = "\n".join(str(v or "") for v in (guild.get("name"), ch.get("category"), ch.get("name"))).casefold()
        if any(p in label for p in patterns):
            rd.notes["excluded"] += 1
            continue
        if dc_id(cid) is None:          # no key can sit under an id that cannot be a key part: no container
            rd.notes["pk_bad"] += 1
            continue
        if ch.get("id") != cid or gid is None:
            rd.notes["pk_bad"] += 1
            container("manifest.json#ch/" + cid, "error")
            continue
        # A failed partition invalidates every observation of this channel, including metadata.
        failure, parsed = ("bad_file", []) if malformed else ap.partitions(
            files, _safe_rel, (ap.root / "exports",), "messages", "messageCount",
            lambda o, cid=cid: isinstance(o.get("channel"), dict) and o["channel"].get("id") == cid,
            "channel_mismatch", _project)
        if failure:
            ap.failed(failure, "manifest.json#ch/" + cid, files, _safe_rel)
            continue
        sid = container("manifest.json#ch/" + cid)
        rd.add(Obs("ch", "dc:ch:" + cid, {k: ch[k] for k in CH_FIELDS if k in ch}, {}), sid)
        guilds.add(gid)
        for rel, path, messages in parsed:
            sid = container(rel, path=path)
            for msg in messages:
                if msg is None:
                    rd.notes["pk_bad"] += 1
                    continue
                mid, ts_ms, native = msg
                ob = Obs("msg", f"dc:msg:{cid}:{mid}", native, {}, ts_ms, rd.asof[sid])
                rd.add(ob, sid)
                # Immutable refresh copies keep the first source of this signature. The last
                # observation still selects the head (A -> B -> A), without source-only churn.
                signature = canon.record_h(ob.native, ob.derived)
                if ob.key in rd.keys:
                    source = first_sources.setdefault((ob.key, signature), sid)
                    rd.keys[ob.key][signature].src = source
    for gid in sorted(guilds):
        guild = man["guilds"].get(gid)
        if not isinstance(guild, dict) or guild.get("id") != gid:
            container("manifest.json#g/" + gid, "error")
            rd.notes["pk_bad"] += 1
            continue
        sid = container("manifest.json#g/" + gid)
        rd.add(Obs("guild", "dc:guild:" + gid, {k: guild[k] for k in ("id", "name") if k in guild}, {}), sid)
    sid = canon.source_id("users.json")
    try:
        path = ap.root / "users.json"
        users = strict_json(fsio.read_shared(path))
        if not isinstance(users, dict):
            raise ValueError("users")
        container("users.json", path=path)
        for uid, user in sorted(users.items()):
            if dc_id(uid) is None or not isinstance(user, dict) or user.get("id") != uid:
                rd.notes["pk_bad"] += 1
                continue
            rd.add(Obs("user", "dc:user:" + uid, {k: user[k] for k in ("id", "name", "isBot", "nicks") if k in user}, {}), sid)
    except (OSError, ValueError):
        container("users.json", "error")
        rd.notes["bad_file"] += 1
    return ap.finish()


class DcArchive(MultiVersionMixin, ArchiveOrigin):
    name = "dc_archive"
    kinds = frozenset({"guild", "ch", "msg", "user"})
    day_kinds = frozenset({"msg"})
    peak = (("exports", "**/*.json"),)

    def read_once(self, ctx):
        self.fetch(ctx)
        return read_once(ctx.inputs.dc_archive, [p.casefold() for p in ctx.cfg.dc_exclude],
                                 ctx.denylist, self.name)


ORIGINS = (DcArchive,)
