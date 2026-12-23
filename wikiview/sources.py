# -*- coding: utf-8 -*-
"""The raw sources of a vault (raw/sources/, what `collect` wrote and the ingest read): their list, their days, the
lines of one day.

A source's name is its path below raw/sources, as a page's `sources` holds it. It comes from a client or from a page,
so it is only ever looked up among the files a walk of the folders found. A file is read whole once per size and mtime,
to find its days; what is kept is where each day's text lies, and opening a day reads those bytes alone.

A day's part begins at a heading that is a date and nothing else, as `collect` writes a chat. What stands before the
first (frontmatter and title) is in no part. A file without such a heading is one part, named ""."""
import contextlib
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import lint_structural as lint
from ingest_runner import TEXT

from .vault import source_roots

LINES = 2000        # at most, in one answer
SPEND = 1.0         # seconds one answer of /api/sources may read files for: the first read of 1,446 took 18 s
WALK_AGE = 5.0      # seconds a walk of a folder is good for (0.06 s each); /api/sources always walks
DATE = re.compile(r"\d{4}-\d\d-\d\d")
FRONT = re.compile(rb"---\r?\n.*?\n---[^\n]*\n?", re.S)
HEADING = re.compile(rb"^## (\d{4}-\d\d-\d\d)[ \t]*\r?$", re.M)


class Source(NamedTuple):
    stamp: tuple        # (size, mtime_ns) of the file when it was read
    title: str
    parts: dict         # day -> (start, end, lines) of its text in the file's bytes, in file order


_walks = {}             # folder -> (when, {name: path})
_known = {}             # path -> Source


def _names(vault, age=WALK_AGE):
    """{name: path} of the sources a page of the vault may cite, its own before dev-brain's: the files an ingest takes
    (ingest_runner.scan)."""
    found = {}
    for root in reversed(source_roots(vault)):
        when, names = _walks.get(root, (None, {}))
        if when is None or time.monotonic() - when >= age:
            names = {}
            for folder, folders, files in os.walk(root):
                folders[:] = [name for name in folders if not name.startswith(".")]
                for path in (Path(folder, name) for name in files if not name.startswith(".")):
                    if path.suffix.lower() in TEXT:
                        names[path.relative_to(root).as_posix()] = path
            _walks[root] = time.monotonic(), names
        found |= names
    return found


def _source(path, read=True):
    """The Source of a file. With read=False a file that is new or has changed is not read: its parts are None."""
    st = path.stat()
    stamp, known = (st.st_size, st.st_mtime_ns), _known.get(path)
    if known and known.stamp == stamp:
        return known
    if not read:
        return Source(stamp, "", None)
    data = path.read_bytes()
    front, heads = FRONT.match(data), {}
    for m in HEADING.finditer(data):
        heads.setdefault(m[1].decode(), m.span())       # a day once more is a line of the part it stands in
    heads = heads or {"": (0, front.end() if front else 0)}
    ends, parts = [*[start for start, _ in heads.values()][1:], len(data)], {}
    for (day, (_, start)), end in zip(heads.items(), ends):
        text = data[start:end].lstrip(b"\r\n")
        start, text = end - len(text), text.rstrip(b"\r\n")
        parts[day] = start, start + len(text), text.count(b"\n") + bool(text)
    title = lint.frontmatter(front[0].decode("utf-8", "replace")).get("title") if front else None
    title = " ".join(title.split()) if isinstance(title, str) else ""
    _known[path] = Source(stamp, title or path.stem, parts)
    return _known[path]


def _open(names, name):
    """(path, Source) of a source by its name, or None: no such file, or gone since the walk."""
    with contextlib.suppress(FileNotFoundError):
        return (names[name], _source(names[name])) if name in names else None


def days(_site, vault, page):
    """{day: names of the sources that have it} for the dates in the body of a page that are a day of a source it
    cites."""
    dates, names, found = set(DATE.findall(lint.FM.sub("", page.text))), _names(vault), {}
    for name in dict.fromkeys(page.sources) if dates else ():
        if opened := _open(names, name):
            for day in sorted(dates & opened[1].parts.keys()):
                found.setdefault(day, []).append(name)
    return found


def _list(site, query, _body):
    """The vault's sources and those of dev-brain that its pages cite. "days" is null for a file there was no time to
    read: the next request goes on from there."""
    vault = site.vault(query["vault"])
    cited = Counter(name for page in vault.pages.values() for name in set(page.sources))
    rows, own, until = [], source_roots(vault)[0], time.monotonic() + SPEND
    for name, path in sorted(_names(vault, age=0).items()):
        if name not in cited and not path.is_relative_to(own):
            continue
        with contextlib.suppress(FileNotFoundError):
            source = _source(path, read=time.monotonic() < until)
            app, _, rest = name.rpartition("/")[0].partition("/")
            rows.append({"name": name, "app": app, "container": rest, "file": path.name, "size": source.stamp[0],
                         "days": source.parts and sum(map(bool, source.parts)), "pages": cited[name]})
    return 200, {"sources": rows}


def _day(site, query, _body):
    """Lines of one day, the first day when none is named, from line `from` (0) of it; "next" is the `from` of the rest,
    or null. "pages" are the vault's pages that cite the source."""
    vault, name, start = site.vault(query["vault"]), query["name"], query.get("from", "0")
    if not start.isdecimal():
        return 400, {"error": "from"}
    found, start = _open(_names(vault), name), int(start)
    if not found:
        return 404, {"error": "source"}
    path, source = found
    day = query.get("day") or next(iter(source.parts))
    if day not in source.parts:
        return 404, {"error": "day"}
    begin, end, count = source.parts[day]
    stop = min(start + LINES, count)
    with path.open("rb") as fh:
        fh.seek(begin)
        lines = fh.read(end - begin).split(b"\n", stop)[start:stop]
    return 200, {
        "name": name, "title": source.title, "days": [{"day": d, "lines": n} for d, (_, _, n) in source.parts.items()],
        "day": day, "from": start, "lines": [line.decode("utf-8", "replace").removesuffix("\r") for line in lines],
        "next": stop if stop < count else None,
        "pages": [{"key": page.key, "title": page.title, "type": page.type} for page in vault.pages.values()
                  if name in page.sources]}


ROUTES = {("GET", "/api/sources"): _list, ("GET", "/api/source"): _day}
