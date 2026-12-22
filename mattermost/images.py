# -*- coding: utf-8 -*-
"""mattermost's side of `manage.py images` (appkit/images.py): the pictures attached to the posts of the last
mm_images_days days, and their bytes from the server the fetch step uses."""
from appkit.images import KIND, MAX_BYTES, Picture, latest

INCLUDE, ORIGIN = "mm_images_include", "mm_image_text"


def pictures(cfg, con, now_ms):
    """The pictures of the posts in the ledger that are neither gone nor deleted; con is the app's index."""
    names = {cid: (label or name, team, f"{team}/{label or name}") for cid, label, name, team in con.execute(
        "SELECT channel_id, label, name, team FROM channels")}
    since = now_ms - cfg.mm_images_days * 86_400_000
    out = []
    for rec in latest(cfg.raw, "mm_archive", "post", since):
        post, ts_ms = rec["native"], rec["ts_ms"] or 0
        if rec["op"] != "put" or post.get("delete_at") or ts_ms < since:        # an old post can have a new version
            continue
        files = (post.get("metadata") or {}).get("files") or []
        out += [Picture(f"mm:{KIND}:{f['id']}", rec["key"], n, names.get(post["channel_id"], ()), ts_ms, f)
                for n, f in enumerate(files) if str(f.get("mime_type")).startswith("image/")]
    return out


def fetcher(cfg):
    """fetch(picture) on one client. The server's preview is at most 1920 px wide; a picture without one is read as
    it was attached."""
    from . import fetch as mm  # noqa: PLC0415 -- the client and the token are needed only to fetch
    client = mm.MattermostClient(cfg.mm_url, mm.token(cfg.mm_token_file))

    def fetch(picture):
        f = picture.source
        if f.get("has_preview_image"):
            return client.request("GET", f"/files/{f['id']}/preview", binary=True)
        return None if f.get("size", 0) > MAX_BYTES else client.file(f["id"])
    return fetch
