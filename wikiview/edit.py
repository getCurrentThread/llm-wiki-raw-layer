# -*- coding: utf-8 -*-
"""Saving a page and making a new one. Every write holds the vault's ingest lock, so no ingest or digest run writes
meanwhile, and is committed to the vault's history. A file is replaced in one step, right after a look that it still is
the one the text was made from: a reader sees the old page or the new one, and an edit made elsewhere since then is
answered, not lost.

Not covered:
- A program that writes without the lock between that look and the replacement (a few ms): its edit is lost.
- One that then puts its own text over the one saved here: hub_sync.py, when it looked at the page just before, or,
  within seconds, Obsidian with the page open and typed text not saved yet. As long as the save is not answered (its
  commit runs) it becomes a 409 with the other text; after that only the history has the one saved here.
- The text a save replaces is in the history only when a run or a save committed it, as with an edit in Obsidian.
- An ingest run that starts during a save (about half a second) finds the lock taken and ends; the next one does its
  work.
- A new page is three files. When the process is killed between them, the page is there and index.md or log.md does not
  name it: the page goes first, so that index.md never names one that is not there.
- A page with bytes that are not UTF-8: a save writes U+FFFD in their place, as the editor showed them."""
import contextlib
import hashlib
import json
import os
import re
import time
import unicodedata
from datetime import date

import ingest_runner as ingest
import lint_structural as lint

NEW = ("entity", "concept", "query", "comparison", "synthesis")     # programs make the pages of the other types
MAX_TITLE = 120         # characters: the path of its file stays below Windows' 260
RESERVED = re.compile("con|prn|aux|nul|(com|lpt)[1-9¹²³]")     # by Windows, of file names; os.path tells since 3.13


def save(site, _query, body):
    """PUT /api/page {"vault", "key", "text", "sha256" (of the file the text was made from)}. 200: the page as
    /api/page answers it, and "history": false when it is saved but could not be committed (the next commit takes it).
    A text the file already holds is neither written nor committed. Refused, and nothing written: 403 "locked"; 409
    "changed" with the text of the file; 422 "frontmatter"; 423 "busy" (an ingest run) or "open" (another program keeps
    the file from being replaced). 409 also when another program wrote the page while the save was committed."""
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
        return _saved(site, name, key, page.sha256)
    if page.sha256 != sha256:
        return 409, {"error": "changed", "text": page.text, "sha256": page.sha256}
    if why:
        return 422, {"error": "frontmatter", "message": why}
    data, history = _encoded(new, page.path), True
    if _replace(page.path, sha256, data, v.state / "edit.tmp"):
        try:
            ingest.commit_vault(v.root, v.state, "edit in the viewer")
        except Exception:  # noqa: BLE001 -- the page is saved, and the answer says so
            history = False
    site.changed(name)
    return _saved(site, name, key, hashlib.sha256(data).hexdigest(), history)


def _saved(site, name, key, sha256, history=True):
    """The answer to a save after which the file has this SHA-256. When it has another one, somebody wrote it meanwhile:
    a 409, for the browser takes the text of a 200 for the person's own."""
    page = _answer(site, name, key)
    if page["sha256"] != sha256:
        return 409, {"error": "changed", "text": page["text"], "sha256": page["sha256"]}
    return 200, {**page, "history": history}


def create(site, _query, body):
    """POST /api/page {"vault", "type", "title"}: a page with that frontmatter and a heading, its line in index.md and
    an entry in log.md, in one commit. 201: the page as /api/page answers it. When a step fails, the commit too, the
    three files are put back as they were, but for one that another program wrote meanwhile or keeps open for more than
    a second, and the error is raised. Refused: 422 "type" (not one of NEW, or not in the vault's schema.md) or "title"
    (no file name can be made of it); 409 "exists" with the key of a page whose name differs in nothing but spaces,
    hyphens and case (a [[link]] could not tell the two apart); 423 as for a save."""
    if not all(isinstance(body.get(field), str) for field in ("vault", "type", "title")):
        return 400, {"error": "request"}
    name, type = body["vault"], body["type"]
    title = " ".join(unicodedata.normalize("NFC", body["title"]).split())
    stem = _file_name(title)
    if not stem or len(title) > MAX_TITLE or "[[" in title or RESERVED.fullmatch(stem):
        return 422, {"error": "title"}
    return _alone(site, name, lambda: _create(site, name, type, title, stem))


def _create(site, name, type, title, stem):
    v, today = site.vault(name), date.today()
    schema = (v.root / "schema.md").read_text(encoding="utf-8")
    folder = type in NEW and re.search(rf"^\|\s*{type}\s*\|\s*wiki/([\w-]+)/", schema, re.M)
    if not folder:
        return 422, {"error": "type"}
    if same := next((key for key in v.pages if _alike(lint.base(key)) == _alike(stem)), None):
        return 409, {"error": "exists", "key": same}
    section, index, log = folder[1], v.pages["index"], v.pages["log"]
    label = title.translate(str.maketrans("[]|`", "()/'"))         # as text of a link
    page = "".join(f"{line}\n" for line in (
        "---", f"type: {type}", f"title: {json.dumps(title, ensure_ascii=False)}", f"created: {today}",
        f"updated: {today}", "tags: []", "related: []", "sources: []", "---", "", f"# {title}"))
    listed = _listed(index.text, section, f"- [[{section}/{stem}|{label}]]")
    logged = f"{log.text.rstrip('\n')}\n\n## [{today}] edit | {label}\n\n- [[{section}/{stem}]] 작성\n"
    try:
        _write_all(v, [(v.root / "wiki" / section / f"{stem}.md", None, page.encode("utf-8")),
                       (index.path, index.sha256, _encoded(listed, index.path)),
                       (log.path, log.sha256, _encoded(logged, log.path))])
    finally:
        site.changed(name)
    return 201, _answer(site, name, lint.norm(f"{section}/{stem}"))


ROUTES = {("PUT", "/api/page"): save, ("POST", "/api/page"): create}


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
    return server.page(site, {"vault": name, "key": key}, None)[1]


def _touched(text):
    """`text` with the day as the `updated` of its frontmatter, a new last line when it has none."""
    front = lint.FM.match(text)
    line = f"updated: {date.today()}"
    lines, n = re.subn("^updated:.*$", line, front[1], count=1, flags=re.M)
    return text[:front.start(1)] + (lines if n else f"{lines}\n{line}") + text[front.end(1):]


def _encoded(text, path):
    """The bytes of `text`, every line end CRLF when the file `path` has one."""
    return (text.replace("\n", "\r\n") if b"\r\n" in path.read_bytes() else text).encode("utf-8")


def _replace(path, sha256, data, tmp):
    """Put the bytes `data` in the place of the file `path`, by way of the file `tmp` on its volume; None removes the
    file. False, and nothing done, when the file is gone or its SHA-256 is another, or, with None as `sha256` for a new
    file, when there is one. Windows refuses while a program has the file open, as a reader does for a moment: tried for
    a second, then PermissionError."""
    try:
        for left in reversed(range(10)):
            try:
                if data is not None:
                    tmp.write_bytes(data)
                if sha256 is None:
                    if os.name == "nt":
                        os.rename(tmp, path)
                    else:                       # there rename() replaces a file, and only link() does not
                        os.link(tmp, path)
                    return True
                if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
                    return False
                if data is None:
                    path.unlink()
                else:
                    os.replace(tmp, path)
                return True
            except (FileNotFoundError, FileExistsError):
                return False
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.1)
    finally:
        tmp.unlink(missing_ok=True)


def _file_name(title):
    """The name of a page's file without .md, by the rule of schema.md: kebab-case, Korean as it is."""
    return re.sub(r"[\W_]+", "-", title.lower()).strip("-")


def _alike(name):
    return re.sub(r"[\s-]", "", unicodedata.normalize("NFC", name)).casefold()


def _listed(text, section, line):
    """The text of index.md with `line` as the last of its `## section`, a new last section when it has none."""
    lines = text.split("\n")
    heads = [n for n, x in enumerate(lines) if x.startswith("## ")]
    start = next((n for n in heads if lines[n][3:].strip().lower() == section.lower()), None)
    if start is None:
        return f"{text.rstrip('\n')}\n\n## {section.capitalize()}\n{line}\n"
    end = next((n for n in heads if n > start), len(lines))
    while not lines[end - 1].strip():
        end -= 1
    return "\n".join([*lines[:end], line, *lines[end:]])


def _write_all(v, files):
    """Write each (path, SHA-256 of the file it replaces or None for a new one, bytes) and commit them; or raise, with
    every file as it was. PermissionError when another program has a file open or wrote it meanwhile."""
    tmp, undo, new_folder = v.state / "edit.tmp", [], not files[0][0].parent.exists()
    try:
        files[0][0].parent.mkdir(exist_ok=True)
        for path, sha256, data in files:
            undo.append((path, hashlib.sha256(data).hexdigest(), path.read_bytes() if sha256 else None))
            if not _replace(path, sha256, data, tmp):
                raise PermissionError("another program wrote a file of the wiki")
        ingest.commit_vault(v.root, v.state, "new page in the viewer")
    except BaseException:
        for path, ours, old in reversed(undo):
            with contextlib.suppress(OSError):          # held open: the others are still put back
                _replace(path, ours, old, tmp)          # not when somebody wrote it since: that would go too
        if new_folder:
            with contextlib.suppress(OSError):
                files[0][0].parent.rmdir()
        raise
