"""The fetch step: token-free, read-only recovery of message JSON from Discord Desktop cache.

The scan strategy (embedded JSON plus bounded gzip streams) follows discrawl's
MIT-licensed discorddesktop scanner.
Cache eviction is never evidence of message deletion.
"""
import copy
import json
import os
from pathlib import Path
import re
import zlib
from appkit.archive import PARTITION_ROWS, FetchError, atomic, inside, load, locked, now, partition_stamp
from .origins import snowflake_ms
from .origins import _safe_rel, msg_native

CHANNEL_TYPES = {0: "GuildTextChat", 1: "DirectTextChat", 2: "GuildVoiceChat", 3: "DirectGroupTextChat",
                 4: "GuildCategory", 5: "GuildNewsChat", 10: "GuildNewsThread", 11: "GuildPublicThread",
                 12: "GuildPrivateThread", 13: "GuildStageVoice", 15: "GuildForum", 16: "GuildMedia"}
MESSAGE_TYPES = {0: "Default", 6: "ChannelPinnedMessage", 19: "Reply", 20: "ChatInputCommand",
                 21: "ThreadStarterMessage", 23: "ContextMenuCommand"}


def _id(value):
    if snowflake_ms(value) is None:
        raise FetchError("bad_response")
    return value


def dce_message(obj):
    """Port the DCE JSON field mapping used by the raw-layer projection contract."""
    ident = _id(obj.get("id"))
    author = obj.get("author")
    if not isinstance(author, dict):
        raise FetchError("bad_response")
    _id(author.get("id"))
    out = {"id": ident, "type": MESSAGE_TYPES.get(obj.get("type", 0), str(obj.get("type"))),
           "timestamp": obj.get("timestamp"), "timestampEdited": obj.get("edited_timestamp"),
           "isPinned": bool(obj.get("pinned")), "content": obj.get("content", ""),
           "author": {"id": author["id"], "name": author.get("username", ""), "isBot": bool(author.get("bot"))},
           "attachments": [{"id": a.get("id"), "fileName": a.get("filename"),
                            "fileSizeBytes": a.get("size"), "url": a.get("url")} for a in obj.get("attachments", [])],
           "embeds": copy.deepcopy(obj.get("embeds", [])),
           "stickers": [{"id": s.get("id"), "name": s.get("name")} for s in obj.get("sticker_items", [])]}
    ref = obj.get("message_reference")
    if isinstance(ref, dict):
        out["reference"] = {"messageId": ref.get("message_id"), "channelId": ref.get("channel_id"), "guildId": ref.get("guild_id")}
    interaction = obj.get("interaction_metadata") or obj.get("interaction")
    if isinstance(interaction, dict):
        out["interaction"] = {"id": interaction.get("id"), "name": interaction.get("name", "")}
    snapshots = obj.get("message_snapshots")
    if isinstance(snapshots, list):
        out["forwardedMessage"] = [{"content": s.get("message", {}).get("content", "")} for s in snapshots]
    return out


def _heads(root, ch):
    heads = {}
    files = ch.get("files", [])
    if not isinstance(files, list) or files != sorted(files) or len(set(files)) != len(files):
        raise FetchError("bad_archive")
    for rel in files:
        if not _safe_rel(rel):
            raise FetchError("unsafe_path")
        obj = load(inside(root, Path(root) / rel))
        if not isinstance(obj, dict) or obj.get("channel", {}).get("id") != ch["id"] \
                or not isinstance(obj.get("messages"), list) or type(obj.get("messageCount")) is not int \
                or obj["messageCount"] != len(obj["messages"]):
            raise FetchError("bad_archive")
        for msg in obj["messages"]:
            heads[_id(msg.get("id"))] = msg
    return heads


MAX_BYTES = 32 * 1024 * 1024


def default_path():
    return Path(os.environ.get("APPDATA", Path.home())) / "discord"


def json_values(data):
    text = data.decode("utf-8", "replace")
    decoder, pos = json.JSONDecoder(parse_constant=int), 0     # int("NaN") raises: the archive cannot hold one
    # Starting only at JSON object/array prefixes avoids treating arbitrary
    # media bytes and cache headers as structured records.
    starts = re.compile(r'\{\s*"|\[\s*\{')
    while True:
        match = starts.search(text, pos)
        if not match:
            return
        try:
            obj, end = decoder.raw_decode(text, match.start())
            yield obj
            pos = end
        except (ValueError, RecursionError):
            pos = match.start() + 1


def payloads(data):
    yield data
    for match in re.finditer(b"\x1f\x8b\x08", data):
        try:
            decoder = zlib.decompressobj(31)
            value = decoder.decompress(data[match.start():], MAX_BYTES + 1)
            if decoder.eof and len(value) <= MAX_BYTES:
                yield value
        except zlib.error:
            continue


def scan(source):
    source = Path(source)
    if not source.is_dir():
        raise FetchError("desktop_missing")
    # Deliberately exclude Local Storage, cookies, keychains and session files.
    roots = [source / "Cache/Cache_Data", source / "Service Worker/CacheStorage"]
    messages, channels, routes = {}, {}, {}
    stats = {"files_scanned": 0, "files_skipped": 0, "json_values": 0, "messages_found": 0,
             "unclassified_channels": 0, "source": "desktop", "coverage": "cached_only"}

    def visit(obj, mtime):
        if isinstance(obj, list):
            for child in obj:
                visit(child, mtime)
        elif isinstance(obj, dict):
            ident, cid, author = obj.get("id"), obj.get("channel_id"), obj.get("author")
            if snowflake_ms(ident) is not None and snowflake_ms(cid) is not None and isinstance(author, dict) \
                    and snowflake_ms(author.get("id")) is not None and isinstance(obj.get("content", ""), str):
                key = (cid, ident)
                rank = (obj.get("edited_timestamp") or obj.get("timestamp") or "", mtime)
                if key not in messages or rank > messages[key][0]:
                    messages[key] = (rank, obj)
            elif snowflake_ms(ident) is not None and "channel_id" not in obj and isinstance(obj.get("type"), int) and obj.get("type") in CHANNEL_TYPES \
                    and (obj.get("guild_id") or obj.get("type") in (1, 3) or "recipients" in obj):
                channels[ident] = obj
            for child in obj.values():
                if isinstance(child, (dict, list)):
                    visit(child, mtime)

    source_root = source.resolve()
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            try:
                if not path.resolve().is_relative_to(source_root):
                    raise FetchError("unsafe_path")
                before = path.stat()
                if not 0 < before.st_size <= MAX_BYTES:
                    stats["files_skipped"] += 1
                    continue
                data = path.read_bytes()
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    stats["files_skipped"] += 1
                    continue
                stats["files_scanned"] += 1
                for payload in payloads(data):
                    for match in re.finditer(rb"/channels/(@me|[0-9]{1,19})/([0-9]{1,19})", payload):
                        gid, cid = (v.decode("ascii") for v in match.groups())
                        routes[cid] = "0" if gid == "@me" else gid
                    if b'"author"' not in payload and b'"recipients"' not in payload and b'"guild_id"' not in payload:
                        continue
                    for obj in json_values(payload):
                        stats["json_values"] += 1
                        visit(obj, before.st_mtime_ns)
            except OSError:
                stats["files_skipped"] += 1
    grouped = {}
    for (cid, mid), (_, msg) in messages.items():
        grouped.setdefault(cid, []).append(msg)
        ch = channels.setdefault(cid, {"id": cid, "name": ""})
        gid = msg.get("guild_id") or ch.get("guild_id") or routes.get(cid)
        if gid:
            ch["guild_id"] = gid
    stats["messages_found"] = len(messages)
    stats["unclassified_channels"] = sum(not c.get("guild_id") and c.get("type") not in (1, 3) for c in channels.values())
    return channels, grouped, stats


def sync(root, source, patterns=(), selected=(), max_items=0):
    channels, grouped, stats = scan(source)
    root = Path(root)
    stamp = now()
    stats.update(status="ok", channels=0, messages_written=0, partitions_written=0, errors=0, limited=False)
    with locked(root):
        man = load(root / "manifest.json", {"version": 1, "guilds": {}, "channels": {}})
        users = load(root / "users.json", {})
        for cid, values in sorted(grouped.items(), key=lambda p: int(p[0])):
            if selected and cid not in selected:
                continue
            if max_items and stats["channels"] >= max_items:
                stats["limited"] = True
                break
            raw = channels[cid]
            old = man["channels"].get(cid, {"id": cid, "files": []})
            gid = raw.get("guild_id") or ("0" if raw.get("type") in (1, 3) else old.get("guild_id", "cache_unknown"))
            guild = man["guilds"].setdefault(gid, {"id": gid, "name": "Direct Messages" if gid == "0" else "Cached guild"})
            name = raw.get("name") or old.get("name", "Cached channel")
            label = "\n".join((guild["name"], old.get("category") or "", name)).casefold()      # as the reader has it
            if any(p.casefold() in label for p in patterns):
                continue
            heads = _heads(root, old)
            delta = []
            for obj in sorted(values, key=lambda m: int(m["id"])):
                msg = dce_message(obj)
                previous = heads.get(msg["id"])
                if previous and (previous.get("_removedAt") or (previous.get("timestampEdited") or "") > (msg.get("timestampEdited") or "")):
                    continue
                if previous is None or msg_native(previous) != msg_native(msg):
                    delta.append(msg)
                author = obj["author"]
                uid = author["id"]
                user = dict(users.get(uid, {}), id=uid, name=author.get("global_name") or author.get("username", ""), isBot=bool(author.get("bot")))
                user.setdefault("nicks", {})
                users[uid] = user
            ch = {"id": cid, "guild_id": gid,
                  "type": CHANNEL_TYPES.get(raw["type"], "GuildTextChat") if "type" in raw
                  else old.get("type", "GuildTextChat"),
                  "parent_id": raw.get("parent_id") if raw.get("type") in (10, 11, 12) else old.get("parent_id"),
                  "name": name, "topic": raw.get("topic", old.get("topic")), "category": old.get("category"),
                  "category_id": old.get("category_id"), "files": list(old["files"]),
                  "last_message_id": str(max([int(m["id"]) for m in values] + [int(old.get("last_message_id") or "0")])), "error": ""}
            for start in range(0, len(delta), PARTITION_ROWS):
                chunk = delta[start:start + PARTITION_ROWS]
                bucket = old["files"][0].split("/")[1] if old["files"] else gid
                rel = f"exports/{bucket}/{cid}/{partition_stamp(ch['files'])}.json"
                atomic(root, root / rel, {"guild": guild, "channel": {"id": cid, "name": name, "type": ch["type"]},
                                        "exportedAt": stamp, "messages": chunk, "messageCount": len(chunk)}, immutable=True)
                ch["files"].append(rel)
                stats["partitions_written"] += 1
            man["channels"][cid] = ch
            stats["channels"] += 1
            stats["messages_written"] += len(delta)
        atomic(root, root / "users.json", users, skip_same=True)     # dc user records carry no as-of time
        import uuid
        man["generation"] = uuid.uuid4().hex
        atomic(root, root / "manifest.json", man)
    return stats


def sync_config(cfg, auth_only=False, full=False, max_items=0):
    source = cfg.dc_desktop_path or default_path()
    if auth_only:
        if not Path(source).is_dir():
            raise FetchError("desktop_missing")
        return {"status": "local_ready", "authentication_required": False}
    return sync(cfg.sources["dc_archive"], source, cfg.dc_exclude, cfg.dc_channel_ids, max_items)


if __name__ == "__main__":
    from appkit.archive import main
    raise SystemExit(main("discord", sync_config))
