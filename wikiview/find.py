# -*- coding: utf-8 -*-
"""Ranked search over the pages of one vault. The index is made as an app's (rawlayer/search/fts.py, with a title
column) and a query is compiled, normalized and relaxed as an app's (rawlayer/core/search.py), but for two things:

- index.md and log.md are not searched. They hold a line of every page, so they match words that no page holds together,
  and the query is then never relaxed.
- A page with a word as typed does not come before one with its stem: a title has no particle, and "회의록을" is to find
  the page "회의록 작성 규칙" first.

The index lives in memory only: it takes 0.4 s, and a file would be a second copy of private text to keep current."""
import sqlite3
import threading
from types import SimpleNamespace
from typing import NamedTuple

from lint_structural import FM

from rawlayer.core import search as core
from rawlayer.search import fts

MARK = (chr(0xE010), chr(0xE011))       # around a match in a snippet
WIDTH = 140                             # of a snippet, in characters
SCHEMA = ("CREATE TABLE page(id INTEGER PRIMARY KEY, key TEXT, title TEXT, type TEXT, updated TEXT, path TEXT, "
          "body TEXT, message TEXT, ng TEXT, tng TEXT)")
SHOWN = ("key", "title", "type", "updated", "path")


class Index(NamedTuple):
    con: sqlite3.Connection         # in memory; close it when the index is replaced
    lock: threading.Lock            # held by search(): two threads in one statement of a connection mix their rows


def _hit(row, _tz, marks, width):
    return {**{k: row[k] for k in SHOWN}, "snippet": fts.highlight(row["body"], marks, width, MARK)}


APP = {"table": "page", "query_table": "page", "text_col": "message", "sort_cols": ("updated", "id"),
       "cap_short": False, "hit": _hit}


def build(vault):
    """The Index of the titles and bodies of a vault's pages."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA temp_store=MEMORY")         # a large sort would spill into a file
    fts.register_functions(con)
    con.execute(SCHEMA)
    con.execute(fts.fts_ddl("page", title=True))
    con.execute(fts.title_rank("page_fts"))
    for page in vault.pages.values():
        if page.locked == "log":
            continue
        body = FM.sub("", page.text)
        text = page.title + "\n" + body
        ng = fts.ng_text(text)
        path = page.path.relative_to(vault.root / "wiki").as_posix()
        con.execute("INSERT INTO page VALUES(NULL,?,?,?,?,?,?,?,?,?)", (
            page.key, page.title, page.type, page.updated, path, body, text, ng, fts.title_ng(page.title, ng)))
    con.execute("INSERT INTO page_fts(page_fts) VALUES('rebuild')")
    con.commit()
    return Index(con, threading.Lock())


def search(index, query, type=None, limit=20, literal=False):
    """{"query", "normalized_query"?, "relaxed"?, "total", "rows": [{"key", "title", "type", "updated", "path" (below
    wiki/), "snippet"}], "notes"?}, best page first. type: only pages of that type; literal: the words as typed, no
    stems, no relaxing. The snippet is of the body: a page found by its title alone shows how it begins, unmarked. A
    query the language refuses raises rawlayer.core.search.Fail, its message in args[1]."""
    a = SimpleNamespace(limit=limit, sort="rank", dedup=False, context=0, width=WIDTH)
    where = {"where": ["t.type = ?"], "params": [type]} if type else {"where": [], "params": []}
    q, _typed, normalized, made = core.compile_query(query, literal)
    with index.lock:
        found = core.hits(index.con, APP, a, q, where, None)
        loose = None if found["total"] else core.loosen(normalized or query, literal, made)
        if loose:
            q, normalized, terms = loose
            found = core.hits(index.con, APP, a, q, where, None, terms=terms)
    return core.compact_env({
        "query": query, "normalized_query": normalized, "relaxed": bool(loose), "total": found["total"],
        "rows": found["rows"], "notes": ["no page holds every term, so this is a search for any of them, the pages "
                                         "with most terms first (relaxed)"] if loose else []})
