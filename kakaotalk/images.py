# -*- coding: utf-8 -*-
"""kakaotalk's side of `manage.py images` (appkit/images.py): the photos of the PC client's messages, while their
links work. A link is a signed address on KakaoTalk's image server that needs no sign-in and stops working 3 days
after the message (its `expires`), so a photo older than that when the step first runs is never read."""
from http.client import HTTPException
import json
import re
from urllib import error, request

from appkit.archive import FetchError
from appkit.images import KIND, MAX_BYTES, Picture, latest
from rawlayer.capture.canon import as_int

from .search import DELETE_ALL, nonzero

INCLUDE, ORIGIN = "kk_images_include", "kk_image_text"
SITE = "https://talk.kakaocdn.net/"
LINK_MS = 3 * 86_400_000
TIMEOUT = 30
PHOTO, PHOTOS = 2, 27                   # message types: one photo, several
KEY = re.compile(r"^kakao:([0-9]+):msg:([0-9]+)$")
EXPIRES = re.compile(r"[?&]expires=([0-9]{1,12})(?:&|$)")


def links(native):
    """The links of a message's photos, in order; none for a deleted message, another type or an encrypted photo."""
    typ = as_int(native.get("type"))
    if typ is None or typ & DELETE_ALL or nonzero(native.get("deleted")) \
            or nonzero(native.get("is_encrypt_delete_msg")) or typ & (DELETE_ALL - 1) not in (PHOTO, PHOTOS):
        return []
    try:
        att = json.loads(native.get("attachement"))         # the client's spelling
    except (TypeError, ValueError):
        return []
    if not isinstance(att, dict) or "enc" in att:
        return []
    if typ & (DELETE_ALL - 1) == PHOTOS:
        return att.get("imageUrls") or []
    return [att["url"]] if att.get("url") else []


def pictures(cfg, con, now_ms):
    """The photos in the ledger whose link still works; con is the app's index."""
    titles = {chat: title for chat, title in con.execute("SELECT chat_id, title FROM rooms")}
    since, out = now_ms - LINK_MS, []
    for rec in latest(cfg.raw, "edb", "msg", since):
        key, ts_ms = KEY.fullmatch(rec["key"]), rec["ts_ms"] or 0
        if rec["op"] != "put" or not key or ts_ms < since:      # a room read for the first time brings years of them
            continue
        for n, link in enumerate(links(rec["native"])):
            expires = EXPIRES.search(link)
            if not expires or int(expires[1]) * 1000 > now_ms:
                out.append(Picture(f"kakao:{key[1]}:{KIND}:{key[2]}:{n}", rec["key"], n, (titles.get(key[1], ""),),
                                   ts_ms, link))
    return out


class _NoRedirect(request.HTTPRedirectHandler):
    """A 3xx is an error: a link leads to SITE and nowhere else."""

    def redirect_request(self, *args):
        return None


OPEN = request.build_opener(_NoRedirect).open


def fetch(picture):
    """The photo's bytes; at most one more than MAX_BYTES is read, which run() refuses."""
    if not picture.source.startswith(SITE):         # the scheme, and the host up to its "/"
        raise FetchError("bad_link")
    try:
        with OPEN(picture.source, timeout=TIMEOUT) as r:
            data = r.read(MAX_BYTES + 1)
            cut = len(data) <= MAX_BYTES and r.length       # read(n) does not tell a reply that was cut short
    except error.HTTPError as e:
        e.close()
        raise FetchError("api_error", e.code) from None
    except (OSError, HTTPException, ValueError):            # ValueError: a link no request can be made of
        raise FetchError("transport_error") from None
    if cut:
        raise FetchError("transport_error")
    return data


def fetcher(cfg):
    return fetch
