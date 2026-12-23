# -*- coding: utf-8 -*-
"""One vault as an immutable model: its pages, what they link to and what links to them. Links resolve as
lint_structural.lint resolves them, with one difference: a `[[...]]` in the frontmatter is no link."""
import hashlib
import time
from pathlib import Path
from typing import NamedTuple

import lint_structural as lint

STATES = {"second-brain": "ingest", "dev-brain": "ingest-dev"}      # each vault, and its folder in jobs/
TYPES = {"entities": "entity", "concepts": "concept", "sources": "source", "synthesis": "synthesis",
         "comparisons": "comparison", "queries": "query", "schedules": "schedule", "worklogs": "worklog",
         "digests": "digest"}                                       # folder of wiki/ -> the type of its pages


class Page(NamedTuple):
    key: str            # lint_structural.norm of the path under wiki/: "concepts/x" (lower case)
    path: Path
    type: str           # frontmatter `type`, else the folder's (TYPES), else "other"
    title: str          # frontmatter `title` in one line, else the file's stem
    created: str
    updated: str
    tags: tuple         # tags, related, sources: as written
    related: tuple
    sources: tuple
    links: tuple        # keys of the pages its body links to: no code spans, no repeats, no self, in body order
    broken: tuple       # link targets no page answers, as written, no repeats
    targets: dict       # every other link target of the body, as written (what stands before a # or |) -> key
    text: str           # the whole file, \n line ends
    sha256: str         # of the file's bytes
    locked: str         # "" or why it cannot be edited here: "schedule", "stub", "log" (index, log)
    stamp: tuple = ()   # (size, mtime_ns) of the file: load() reads it again when they differ


class Vault(NamedTuple):
    name: str
    root: Path
    state: Path         # the state folder of its ingest
    pages: dict         # key -> Page, in path order
    names: dict         # full key and bare name -> key, first path wins
    inbound: dict       # key of every page -> keys of the pages that link to it, but for index, log and overview
    version: str        # changes when a page changes


def resolve(vault, target):
    """The key of the page a link target or a `related` name means, or None."""
    return _find(vault.names, target)


def _find(names, target):
    key = lint.norm(target)
    return names.get(key) or names.get(lint.base(key))


def source_roots(vault):
    """The folders a name in `sources` is looked up in: the vault's own, then dev-brain's (second-brain was split off
    it, and some of its sources stayed there)."""
    return list(dict.fromkeys(root / "raw" / "sources" for root in (vault.root, vault.root.parent / "dev-brain")))


def load(name, data, old=None):
    """The Vault `name` below the folder `data`, or LookupError. With `old`, an earlier one, only the files whose size
    or mtime differ are read; `old` itself when there is none. A page another program keeps from being read stays as
    `old` has it, and the next load tries again; PermissionError when `old` lacks it."""
    root = Path(data) / name
    wiki = root / "wiki"
    if name not in STATES or not wiki.is_dir():
        raise LookupError(f"no vault {name!r} in the data folder")
    kept = {page.path: page for page in old.pages.values()} if old else {}
    pages = {}
    for path in sorted(wiki.rglob("*.md")):
        rel = path.relative_to(wiki)
        if any(part.startswith(".") for part in rel.parts):
            continue
        page = kept.get(path)
        try:
            st = path.stat()
            stamp = st.st_size, st.st_mtime_ns
            page = page if page and page.stamp == stamp else _read(path, rel, stamp)
        except FileNotFoundError:       # gone since the walk, or being replaced: the next load sees which
            continue
        except PermissionError:
            if not page:
                raise
        pages[page.key] = page
    if old and pages == old.pages:
        return old
    names = {}
    for key in pages:
        names.setdefault(key, key)
        names.setdefault(lint.base(key), key)
    pages = {key: _linked(page, names) for key, page in pages.items()}
    inbound = {key: [] for key in pages}
    for key, page in pages.items():
        for target in () if lint.base(key) in lint.AGGREGATE else page.links:
            inbound[target].append(key)
    version = hashlib.sha256("".join(f"{p.path}\n{p.sha256}\n" for p in pages.values()).encode()).hexdigest()
    return Vault(name, root, Path(data) / "jobs" / STATES[name], pages, names,
                 {key: tuple(keys) for key, keys in inbound.items()}, version)


def opened(path):
    """The file, open to read. Windows refuses one that is being replaced or held open: tried again for 0.2 s."""
    for _ in range(10):
        try:
            return path.open("rb")
        except PermissionError:
            time.sleep(0.02)
    return path.open("rb")


def _read(path, rel, stamp):
    """The Page of a file, its links still to be resolved."""
    with opened(path) as fh:
        data = fh.read()
    text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    front, key = lint.frontmatter(text), lint.norm(str(rel))

    def line(name):
        value = front.get(name)
        return " ".join(value.split()) if isinstance(value, str) else ""

    def items(name):
        return tuple(lint.as_list(front.get(name)))
    tags = items("tags")
    locked = "schedule" if key.startswith("schedules/") else "stub" if "stub" in tags else \
        "log" if key in ("index", "log") else ""
    return Page(key, path, line("type") or TYPES.get(rel.parts[0].lower(), "other"), line("title") or path.stem,
                line("created"), line("updated"), tags, items("related"), items("sources"), (), (), {}, text,
                hashlib.sha256(data).hexdigest(), locked, stamp)


def _linked(page, names):
    """The page with the links of its body resolved."""
    body = lint.CODE.sub("", lint.FM.sub("", page.text))
    found = {target: _find(names, target) for target in lint.LINK.findall(body)}
    return page._replace(links=tuple(dict.fromkeys(key for key in found.values() if key and key != page.key)),
                         broken=tuple(target for target, key in found.items() if not key),
                         targets={target: key for target, key in found.items() if key})
