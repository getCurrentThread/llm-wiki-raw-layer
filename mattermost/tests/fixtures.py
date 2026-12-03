# -*- coding: utf-8 -*-
"""Synthetic inputs of the mattermost app built in code (no data files are committed); every value is made up."""
import json
import tempfile
from pathlib import Path

from rawlayer.capture import paths

# Config refuses a data root outside paths.DATA_PARENT, so the test process points it at the temp directory.
TEST_PARENT = tempfile.gettempdir()
paths.DATA_PARENT = Path(TEST_PARENT)


class Fixture:
    """An mm_archive input (no channels yet) plus a data root and the config.json that names them."""

    def __init__(self):
        self.base = Path(tempfile.mkdtemp(prefix="llmw-"))
        self.data_root, self.mm = self.base / "data", self.base / "in" / "mm" / "archive"
        self.config_path = self.base / "config.json"
        self.mm.mkdir(parents=True)
        self.mm.joinpath("manifest.json").write_text(json.dumps({"channels": {}}), encoding="utf-8")
        self.write_config()

    def write_config(self, **extra):
        (self.base / "frozen").mkdir(exist_ok=True)
        self.data_root.mkdir(exist_ok=True)
        cfg = {"v": 1, "impl": "claude", "data_root": str(self.data_root), "inputs_root": str(self.base / "frozen"),
               "sources": {"mm_archive": str(self.mm)}, "mm_exclude_patterns": [], **extra}
        self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
        return self.config_path

    def mm_write(self, channels, users=None):
        """channels: {cid: {"path": rel, "posts": [post...], "display", "name", "team", "type"}}. Lines are CRLF like
        mattertok writes them; json keeps U+2028 raw (ensure_ascii=False) and writes a lone surrogate as its JSON
        escape (backslashreplace spells it \\udXXX, as a server's JSON would)."""
        man = {"version": 1, "channels": {}}
        for cid, c in channels.items():
            man["channels"][cid] = {
                "channel_id": cid, "type": c.get("type", "O"), "team_name": c.get("team", "t"),
                "channel_name": c.get("name", "n" + cid), "display": c.get("display", "d" + cid),
                "inaccessible_before": 0, "oldest_cursor": "", "newest_post_id": "", "newest_create_at": 0,
                "backfill_done": True, "post_count": len({p["id"] for p in c["posts"]}), "expected": 0, "error": "",
                "path": c["path"]}
            p = self.mm.joinpath("posts", *c["path"].split("/"))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes("".join(json.dumps(x, ensure_ascii=False) + "\r\n" for x in c["posts"])
                          .encode("utf-8", "backslashreplace"))
        self.mm.joinpath("manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8",
                                                     errors="backslashreplace")
        self.mm.joinpath("users.json").write_text(json.dumps(
            users or {"u1": {"username": "a", "first_name": "", "last_name": "", "nickname": ""}}), encoding="utf-8")


def post(pid, cid, msg="hi", create_at=1_600_000_000_000, files=(), root="", user="u1", **extra):
    p = {"id": pid, "channel_id": cid, "create_at": create_at, "update_at": create_at, "edit_at": 0,
         "delete_at": 0, "user_id": user, "root_id": root, "message": msg, "type": "", "props": {},
         "hashtags": "", "file_ids": [f["id"] for f in files], "pending_post_id": "", "reply_count": 0,
         "last_reply_at": 0, "participants": None, "is_pinned": False, "original_id": "",
         "metadata": {"files": list(files)} if files else {}}
    p.update(extra)
    return p


def mm_file(fid, pid, cid, name="f.txt"):
    return {"id": fid, "post_id": pid, "channel_id": cid, "user_id": "u1", "name": name, "extension": "txt",
            "size": 3, "mime_type": "text/plain", "create_at": 1, "update_at": 1, "delete_at": 0,
            "remote_id": "", "archived": False, "mini_preview": None}
