# -*- coding: utf-8 -*-
"""Saving a page. Every write holds the vault's ingest lock, so no ingest or digest run writes meanwhile, and is
committed to the vault's history. A file is replaced in one step, right after a look that it still is the one the text
was made from: a reader sees the old page or the new one, and an edit made elsewhere since then is answered, not lost.

Not covered:
- A program that writes without the lock between that look and the replacement (a few ms): its edit is lost, or, when it
  writes just after, the one made here. hub_sync.py looks at the text the same way before it writes.
- Obsidian with the same page open and typed text not saved yet: it writes its own text over this one within seconds.
  This one is then in the history.
- The text a save replaces is in the history only when a run or a save committed it, as with an edit in Obsidian.
- An ingest run that starts during a save (about half a second) finds the lock taken and ends; the next one does its
  work."""
import hashlib
import os
import re
import time
from datetime import date

import ingest_runner as ingest
import lint_structural as lint


def save(site, _query, body):
    """PUT /api/page {"vault", "key", "text", "sha256" (of the file the text was made from)}. 200: the page as
    /api/page answers it, and "history": false when it is saved but could not be committed (the next commit takes it).
    A text the file already holds is neither written nor committed. Refused, and nothing written: 403 "locked"; 409
    "changed" with the text of the file; 422 "frontmatter"; 423 "busy" (an ingest run) or "open" (another program keeps
    the file from being replaced)."""
    if not all(isinstance(body.get(field), str) for field in ("vault", "key", "text", "sha256")):
        return 400, {"error": "request"}
    name, key, text = body["vault"], body["key"], body["text"].replace("\r\n", "\n")
    return _alone(site, name, lambda: _save(site, name, key, text, body["sha256"]))


def _save(site, name, key, text, sha256):
    v = site.vault(name)
    page = v.pages.get(key)
    if not page:
        raise LookupError("no such page")
    if page.locked:
        return 403, {"error": "locked", "reason": page.locked}
    if page.text.endswith("\n") and not text.endswith("\n"):
        text += "\n"
    why = lint.frontmatter_error(text)
    new = text if why else _touched(text)
    if page.text in (text, new):
        return 200, {**_answer(site, name, key), "history": True}
    if page.sha256 != sha256:
        return 409, {"error": "changed", "text": page.text, "sha256": page.sha256}
    if why:
        return 422, {"error": "frontmatter", "message": why}
    written = _replace(page.path, sha256, _encoded(new, page.path), v.state / "edit.tmp")
    site.changed(name)
    if not written:
        return _save(site, name, key, text, sha256)     # changed since the model read it: now a 409, or a 404
    history = True
    try:
        ingest.commit_vault(v.root, v.state, "edit in the viewer")
    except Exception:  # noqa: BLE001 -- the page is saved, and the answer says so
        history = False
    return 200, {**_answer(site, name, key), "history": history}


ROUTES = {("PUT", "/api/page"): save}


def _alone(site, name, work):
    """work() under the ingest lock of the vault, once what a killed ingest call left is put right."""
    v = site.vault(name)
    for _ in range(10):
        with ingest.locked(v.state / "ingest.lock") as got:
            if got:
                try:
                    if ingest.recover(v.root, v.state):
                        site.changed(name)
                    return work()
                except PermissionError:
                    return 423, {"error": "open"}
        time.sleep(0.1)         # another save, or a look whether a run is going (ingest.held), is over at once
    return 423, {"error": "busy"}


def _answer(site, name, key):
    from . import server  # noqa: PLC0415 -- server.py imports this module for its ROUTES
    return server.ROUTES["GET", "/api/page"](site, {"vault": name, "key": key}, None)[1]


def _touched(text):
    """`text` with the day as the `updated` of its frontmatter, a new last line when it has none."""
    front = lint.FM.match(text)
    line = f"updated: {date.today()}"
    lines, n = re.subn("^updated:.*$", line, front[1], count=1, flags=re.M)
    return text[:front.start(1)] + (lines if n else f"{lines}\n{line}") + text[front.end(1):]


def _encoded(text, path):
    """The bytes of `text` with the line ends of the file `path`."""
    return (text.replace("\n", "\r\n") if b"\r\n" in path.read_bytes() else text).encode("utf-8")


def _replace(path, sha256, data, tmp):
    """Put the bytes `data` in the place of the file `path`, by way of the file `tmp` on its volume. False, and nothing
    done, when the file is gone or its SHA-256 is another. Windows refuses while a program has the file open, as a
    reader does for a moment: tried for a second, then PermissionError."""
    try:
        for left in reversed(range(10)):
            try:
                tmp.write_bytes(data)
                if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
                    return False
                os.replace(tmp, path)
                return True
            except FileNotFoundError:
                return False
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.1)
    finally:
        tmp.unlink(missing_ok=True)
