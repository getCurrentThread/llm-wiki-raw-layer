# -*- coding: utf-8 -*-
"""The query half of an app's search.py: an app subclasses SearchDriver for its row model (its facts as class
attributes, its row shape as the hit/context/... hooks) and names an instance DRIVER (DRIVER = <App>Search(SPEC)); a
search.py without one supplies add_arguments(p) and run(a) itself. The base owns the shared arguments, the run() skeleton and the JSON envelope,
the hits/browse/aggregate queries and filters, and the group rows of the aggregate modes; an app adds its own
dispatch (mattermost's --thread) through check_args/extra_result. The index and search steps (main) are at the end."""
import argparse
import json
import re
import sqlite3
import sys
from typing import NamedTuple

from .. import registry
from ..management.base import wants_json
from . import fts
from . import index
from . import normalize
from .index import Busy, LedgerDefect, UsageError

WINDOW_TERM_ROWS = 2000              # a term in more rows than this is too common to pair across rows


class Filters:
    """WHERE parts every source shares: --since/--until on the range column and --include-deleted. A source's
    subclass appends its label filters after super().__init__() and widens selector/summary."""
    range_col = "ts_ms"              # t.<col> the time window filters (kakaotalk: ts, in seconds)
    range_scale = 1000               # what a parsed --since/--until (seconds) multiplies by (a seconds column: 1)
    until_pad = 999                  # an inclusive --until: its second's last ms (a seconds column: 0)
    deleted_sql = "t.deleted = 0"    # what hides deleted rows unless --include-deleted

    def __init__(self, a, tz):
        self.where, self.params = [], []
        self.since = index.parse_when(a.since, tz) if a.since else None
        self.until = index.parse_when(a.until, tz, end=True) if a.until else None
        col = f"t.{self.range_col}"
        if self.since is not None or self.until is not None:
            self.where.append(f"{col} > 0")
        if self.since is not None:
            self.where.append(f"{col} >= ?")
            self.params.append(self.since * self.range_scale)
        if self.until is not None:
            self.where.append(f"{col} <= ?")
            self.params.append(self.until * self.range_scale + self.until_pad)
        if not a.include_deleted:
            self.where.append(self.deleted_sql)
        self.selector = bool(a.sender or self.since is not None or self.until is not None)

    @staticmethod
    def like_any(where, params, col, values, alt="", arg=str):
        """AND to where/params: any of `values` a substring of col (wildcards escaped), each one also matching
        `alt` (an "<id col>=?" bound to arg(value)) when given. Nothing when values is empty."""
        ors = []
        for value in values:
            sql, ps = index.like(col, value)
            ors.append(f"({sql} OR {alt})" if alt else sql)
            params += ps + [arg(value)] if alt else ps
        if ors:
            where.append("(" + " OR ".join(ors) + ")")

    def summary(self, a):
        return {"sender": a.sender, "since": self.since, "until": self.until,
                "include_deleted": bool(a.include_deleted)}


THREAD_HELP = ("the whole thread containing this message: the root, then every reply in time order (query and "
               "selection filters do not apply)")        # --thread of the sources whose messages form threads


class Group(NamedTuple):
    """One aggregate mode (--mode senders / places / ...): what its rows group by, and how a group is named."""
    col: str                         # the grouping column of the hits query, e.g. "t.author_id"
    key: str                         # the group's id field in a JSON row, e.g. "author_id"
    table: str = ""                  # the table that names a group ("" = the id is its own label)
    label: str = ""                  # its label column
    id_col: str = ""                 # its id column (default: key)
    extra: tuple = ()                # more columns of it shown on the row, as (JSON key, column) pairs
    fallback: tuple = (None,)        # an empty label becomes the first of these that is not empty (None: the id)
    keep_empty: bool = False         # an existing row's empty label stays; the fallback is for a missing row only


class SearchDriver:
    """Base of an app's search command. Class attributes are the source's facts; the rest is hooks."""
    name = ""                        # the source name: headers, the JSON envelope's "source"
    table = ""                       # the content table (aliased t)
    fts_table = ""                   # its FTS5 shadow table
    sort_cols = ()                   # the keyset sort key, outermost first; the cursor joins a row's values
    group_modes = {}                 # mode -> Group; the aggregate modes of --mode, after hits / count / timeline
    sender_help = "substring of the sender name (or an exact user id)"       # what --sender matches here
    context_col = ""                 # --context shows the neighbours of a hit in this column (a session, a thread)
    fields = ()                      # the keys of a hit row that the JSON shows without --fields (compact_rows)
    text_col = "message"             # what a verified term is checked against, as the n-grams see it: a column
                                     # of t, or a parenthesised SQL expression over t
    Filters = Filters                # the WHERE parts of --since / --until / --include-deleted; an app subclasses it
    place_flag = ""                  # the argparse attr of --in, the source's place filter: its rooms, channels, labels,
                                     # pages or projects under one name in every app ("" when it has none)
    list_flag = ""                   # the argparse attr of --list, "" when the source has no list mode
    hits_noun = "messages"           # "--before/--after page through <noun> (--mode hits) only"
    browse_hint = ""                 # the usage error when neither a query nor a selector is given
    # dense retrieval (dense.py); a source without container_col has no embeddings and --hybrid falls back
    key_col = ""                     # the stable record key column: survives an index rebuild (never id)
    key_select = ""                  # what filtered_keys() reads for rec_key() when key_col alone does not do
    container_col = ""               # what a chunk never crosses: the room / channel / page / mail column
    container_src = ""               # a table keyed by container_col whose seq marks a label change ('' none)
    chunk_gap_s = None               # chat: seconds of silence that start a new chunk; documents: None

    def __init__(self, spec):
        self.spec = spec             # the module's SourceIndex (open_search/warn_if_stale stamp against it)

    @property
    def modes(self):
        """The --mode choices: hits, count, timeline, then the source's group modes."""
        return ("hits", "count", "timeline", *self.group_modes)

    # ---- arguments and validation
    def add_arguments(self, p):
        """The search subcommand's arguments: the shared ones, the place filter and the list (one name and one help
        text in every source), the source's own (arguments()), then the cursors."""
        index.add_search_arguments(p, self.modes, sender_help=self.sender_help)
        if self.place_flag:
            if "places" not in self.group_modes:         # one name in every app: `search all --mode places`
                raise registry.RegistryError(f"{self.name}: a source with --in counts by it as --mode places")
            p.add_argument("--in", dest=self.place_flag, action="append", default=[], metavar="NAME",
                           help="only the rooms, channels, labels, pages or projects whose name holds this, or the one "
                                "with this exact id (repeat for several)")
        if self.list_flag:
            p.add_argument("--list", dest=self.list_flag, action="store_true",
                           help="the rooms, channels, pages or sessions by message count, most first (with --in: the "
                                "matching ones)")
        self.arguments(p)
        p.add_argument("--before", metavar="CURSOR",
                       help="browse: the page older than this cursor (a cursor is printed with each page)")
        p.add_argument("--after", metavar="CURSOR", help="browse: the page newer than this cursor")

    def arguments(self, p):
        """The source's own flags (its other filters and extra modes)."""

    def check_args(self, a):
        """The app's own incompatibilities (UsageError) and its extra dispatch mode: None, or a name
        extra_result() handles (mattermost: 'thread')."""
        return None

    def parse_cursor(self, s, flag, before=True):
        """The keyset cursor of --before/--after -> the row's sort key values (index.parse_cursor's
        ts.n.row form; a source whose sort key is not all ints overrides)."""
        return index.parse_cursor(s, flag, before=before)

    # ---- the hooks a row model implements
    def filters(self, a, tz):
        return self.Filters(a, tz)

    def hit(self, r, tz, marks, width):
        raise NotImplementedError

    def context(self, con, r, n, a, tz):
        """n rows before and after a hit (--context) within its context_col by the sort key, the hit itself marked
        (a source whose neighbours are not a window of its sort key writes its own)."""
        hide = "" if a.include_deleted else " AND " + self.Filters.deleted_sql
        return [{**self.hit(c, tz, [], a.width), "hit": c["id"] == r["id"]} for c in self.neighbours(con, r, n, hide)]

    def neighbours(self, con, r, n, hide):
        """The n rows before r within its context_col by the sort key, r, then the n after; `hide` is an
        " AND ..." clause on the content table (alias t)."""
        cols, marks = ", ".join(self.sort_cols), ", ".join("?" for _ in self.sort_cols)
        near = (f"SELECT t.* FROM {self.table} t WHERE t.{self.context_col}=? AND ({cols}) %s ({marks}){hide} "
                f"ORDER BY %s LIMIT ?")
        args = [r[self.context_col], *(r[c] for c in self.sort_cols), n]
        before = con.execute(near % ("<", ", ".join(f"t.{c} DESC" for c in self.sort_cols)), args).fetchall()
        after = con.execute(near % (">", ", ".join(f"t.{c}" for c in self.sort_cols)), args).fetchall()
        return [*reversed(before), r, *after]

    def text_of(self, r, marks=None, width=None):
        """A row's text: highlighted (marks, width) or flattened, or its placeholder when it has none."""
        if marks is None:
            return index.flat(r["message"]) or self.placeholder(r)
        return fts.highlight(r["message"], marks, width) if r["message"] else self.placeholder(r)

    def placeholder(self, r):
        raise NotImplementedError

    def group_row(self, con, r, mode, tz):
        """One --mode senders/places row of a (gid, n, first, last) group, named from its Group's table."""
        g, gid = self.group_modes[mode], r["gid"]
        found = con.execute(f"SELECT {', '.join([g.label, *(c for _, c in g.extra)])} FROM {g.table} "
                            f"WHERE {g.id_col or g.key}=?", (gid,)).fetchone() if g.table else None
        label = found[0] if found else None
        if label is None or (not label and not g.keep_empty):
            for label in (gid if f is None else f for f in g.fallback):
                if label:
                    break
        return {g.key: gid, "label": label, **{k: found[c] if found else "" for k, c in g.extra}, "n": r["n"],
                **index.day_span(r["f"], r["l"], tz)}

    def list_all(self, con, a, tz):
        """The --list mode."""
        raise NotImplementedError

    def extra_result(self, con, a, extra, query, tz):
        """The mode check_args() named."""
        raise NotImplementedError

    def unit_note(self, a, query, flag, attrs):
        """The note of a whole-unit retrieval (flag: --session, --thread, ...) given a query or selection it ignores:
        the shared ones, a --mode other than hits, or one of the source's own `attrs`."""
        if query or a.mode != "hits" or any(getattr(a, x) for x in ("sender", "since", "until", "before", "after",
                                                                     *attrs)):
            index.note(f"query and selection filters are not applied to {flag}")

    # ---- the dense retrieval hooks (dense.py)
    def rec_key(self, r):
        """A row's stable key (a str) -- what the sidecar stores."""
        return r[self.key_col]

    def key_where(self, keys):
        """(sql, params) selecting the rows t with these stable keys."""
        return f"t.{self.key_col} IN ({','.join('?' * len(keys))})", list(keys)

    def changed_containers(self, con, seq):
        """Containers with a row folded after ledger seq `seq` (every container for 0), or whose label changed."""
        sql, params = f"SELECT DISTINCT {self.container_col} FROM {self.table} WHERE seq > ?", [seq]
        if self.container_src:
            sql += f" UNION SELECT {self.container_col} FROM {self.container_src} WHERE seq > ?"
            params.append(seq)
        return [r[0] for r in con.execute(sql, params)]

    def chunk_units(self, con, container):
        """(label, [(rec_key, ts_s, text, brk)]) of one container in reading order, by one query with a stable
        tie-break: no deleted, system or empty rows; chat text as "<sender>: <message>"; brk=True (a heading) starts a
        new chunk."""
        raise NotImplementedError

    # ---- the shared queries
    def compile(self, query, literal=False):
        """(q, exact, normalized, made): the compiled query to run, the query as typed when normalization changed it
        (else None), the normalized query string (else None), and the terms the rewrite made (the compiler's
        bridged). The typed query is compiled first, so its errors are the ones reported; a rewrite the compiler
        refuses (a literal term next to the OR it added) is retried without the added alternatives."""
        try:
            typed = fts.build_fts_query(query)
        except fts.QueryError as e:
            raise UsageError(f"bad query: {e}") from None
        if literal:
            return typed, None, None, ()
        canonical = normalize.canonical(query)
        for expand in (True, False):
            made = set()    # the terms the rewrite made keep bridging a space, as the typed ones they came from do
            nq = normalize.rewrite(query, expand, made)
            if nq == canonical:
                break
            try:
                return fts.build_fts_query(nq, made), typed, nq, made
            except fts.QueryError:
                continue
        return typed, None, None, ()

    def loosen(self, query, literal, made=()):
        """(q, query string) with the terms OR-ed, for a hits search that matched nothing; None when there is none.
        made: compile()'s, when query is its normalized query."""
        loose = None if literal else normalize.relax(query)
        if loose:
            try:
                return fts.build_fts_query(loose, made), loose
            except fts.QueryError:
                pass
        return None

    def cursor(self, r):
        """A row's keyset cursor: its sort key values, "."-joined."""
        return ".".join(str(r[c]) for c in self.sort_cols)

    def body(self, q, flt, extra_where=(), extra_params=()):
        if q is not None:
            frm, where, params = fts.sql_parts(q, self.table, self.fts_table, text_col=self.text_col)
        else:
            frm, where, params = f"{self.table} t", [], []
        where = list(where) + flt.where + list(extra_where)
        params = list(params) + flt.params + list(extra_params)
        return f"FROM {frm} WHERE " + (" AND ".join(where) or "1"), params

    def order(self, q, sort="rank"):
        if sort != "rank":              # --sort newest/oldest: the sort key alone
            return ", ".join(f"t.{c}" + (" DESC" if sort == "newest" else "") for c in self.sort_cols)
        return (f"{self.fts_table}.rank, " if q.fts else "") + ", ".join(f"t.{c} DESC" for c in self.sort_cols)

    def ranked(self, con, q, flt, n, sort="rank"):
        """One retriever's ranked candidates: the ids of the best n rows matching q (rank, then recency; or by
        date). When the index's matches still need their text checked (a literal, a two-character or an excluded
        term), they are sorted first and checked in that order until n pass: the check reads a row's whole text,
        so checking every match before the sort costs seconds on long texts."""
        order = self.order(q, sort)
        if q.fts and (q.verify or q.weak or q.alt or q.exclude):
            inner, ip = self.body(q._replace(verify=[], weak=[], alt=(), exclude=[]), flt)
            _frm, checks, cp = fts.sql_parts(q._replace(fts="", exclude_fts=""), self.table, self.fts_table,
                                             text_col=self.text_col)
            # LIMIT -1 keeps SQLite from flattening the subquery, CROSS JOIN from reordering it: its order is kept
            sql = (f"SELECT t.id FROM (SELECT t.id AS id {inner} ORDER BY {order} LIMIT -1) o "
                   f"CROSS JOIN {self.table} t ON t.id = o.id WHERE {' AND '.join(checks)} LIMIT ?")
            return [r[0] for r in con.execute(sql, ip + cp + [n])]
        body, params = self.body(q, flt)
        return [r[0] for r in con.execute(f"SELECT t.id {body} ORDER BY {order} LIMIT ?", params + [n])]

    def rows_by_id(self, con, ids):
        """The rows with these ids, in that order."""
        got = {}
        for i in range(0, len(ids), 500):           # below SQLite's bound-parameter limit
            part = ids[i:i + 500]
            got.update((r["id"], r) for r in con.execute(
                f"SELECT t.* FROM {self.table} t WHERE t.id IN ({','.join('?' * len(part))})", part))
        return [got[i] for i in ids if i in got]

    def rows_by_key(self, con, keys, q, flt):
        """{rec_key: row} of the rows with these stable keys that pass the filters and q's excluded terms."""
        frm, where, params = fts.sql_parts(q._replace(fts="", verify=[], weak=[], alt=()), self.table, self.fts_table,
                                            text_col=self.text_col)
        keys, out = list(keys), {}
        for i in range(0, len(keys), 400):
            kw, kp = self.key_where(keys[i:i + 400])
            for r in con.execute(f"SELECT t.* FROM {frm} WHERE " + " AND ".join(where + flt.where + [kw]),
                                 params + flt.params + kp):
                out[self.rec_key(r)] = r
        return out

    def filtered_keys(self, con, q, flt, n):
        """The stable keys of the rows that pass the filters and q's excluded terms, or None when more than n do
        (only key_select, or else key_col, is read)."""
        body, params = self.body(q._replace(fts="", verify=[], weak=[], alt=()), flt)
        sel = self.key_select or f"t.{self.key_col} AS {self.key_col}"
        keys = [self.rec_key(r) for r in con.execute(f"SELECT {sel} {body} LIMIT ?", params + [n + 1])]
        return None if len(keys) > n else keys

    def hits(self, con, a, q, flt, tz, exact=None):
        """The best --limit rows matching q; with `exact` (the query as typed, before normalization: its rows are
        a subset of q's), the rows matching the typed terms come first."""
        body, params = self.body(q, flt)
        total = con.execute(f"SELECT count(*) {body}", params).fetchone()[0]
        if exact is None or a.sort != "rank":
            ids = self.ranked(con, q, flt, a.limit, a.sort)
        else:
            first = self.ranked(con, exact, flt, a.limit)
            seen = set(first)
            ids = (first + [i for i in self.ranked(con, q, flt, a.limit + len(first)) if i not in seen])[:a.limit]
        rows = self.rows_by_id(con, ids)
        out = []
        for r in rows:
            h = self.hit(r, tz, q.marks, a.width)
            if a.context:
                h["context"] = self.context(con, r, a.context, a, tz)
            out.append(h)
        return {"mode": "hits", "total": total, "rows": out}

    def window_hits(self, con, a, query, q, flt, data_root):
        """For a --hybrid query no single row matched: (total, anchors) of the windows -- the dense sidecar's chunks,
        each a stretch of one container -- whose rows (those passing the filters and q's exclusions) together hold
        every positive term; the tightest first (fewest rows between the ones holding the terms), then the newest.
        Each is named by its row holding the most terms (its anchor). None when there is none: no sidecar, an OR,
        fewer than two terms, or a term in more than WINDOW_TERM_ROWS rows."""
        from . import dense  # noqa: PLC0415 -- its http/email imports would cost every plain search ~35 ms
        terms = fts._split_terms(query)
        pos = [normalize._show("AND", p, t) for op, p, t in terms if op == "AND"]
        neg = [normalize._show(op, p, t) for op, p, t in terms if op == "NOT"]
        path = dense.sidecar_path(data_root, self.name)
        if any(op == "OR" for op, _, _ in terms) or len(pos) < 2 or not self.container_col or not path.exists():
            return None
        sets = []
        for term in pos:
            qt = self.compile(" ".join([term] + neg))[0]
            body, params = self.body(qt, flt)
            keys = {self.rec_key(r) for r in con.execute(f"SELECT t.* {body} LIMIT ?", params + [WINDOW_TERM_ROWS + 1])}
            if not keys or len(keys) > WINDOW_TERM_ROWS:
                return None
            sets.append(keys)
        try:
            side = index.open_ro(path)
            try:
                chunks = None
                for keys in sets:
                    got = set()
                    for part in dense._parts(keys):
                        got.update(r[0] for r in side.execute(
                            f"SELECT chunk_id FROM chunk_rec WHERE rec_key IN ({dense._in(len(part))})", part))
                    chunks = got if chunks is None else chunks & got
                    if not chunks:
                        return None
                members, newest = {}, {}
                for part in dense._parts(chunks):
                    for cid, key in side.execute(f"SELECT chunk_id, rec_key FROM chunk_rec WHERE chunk_id IN "
                                                 f"({dense._in(len(part))}) ORDER BY chunk_id, ord", part):
                        members.setdefault(cid, []).append(key)
                    newest.update(side.execute(f"SELECT id, ts_hi FROM chunks WHERE id IN ({dense._in(len(part))})",
                                               part))
            finally:
                side.close()
        except (sqlite3.Error, OSError):
            return None
        rows = self.rows_by_key(con, {k for ks in members.values() for k in ks}, q, flt)
        found, seen = [], set()
        for cid, keys in members.items():
            keys = [k for k in keys if k in rows]
            held = [{i for i, s in enumerate(sets) if k in s} for k in keys]
            if set().union(*held) != set(range(len(sets))):
                continue                    # a row holding a term is filtered out or excluded
            # the fewest rows that hold every term between them (two pointers over the reading order)
            span, need, have, lo = len(keys), len(sets), {}, 0
            for hi, h in enumerate(held):
                for i in h:
                    have[i] = have.get(i, 0) + 1
                while len(have) == need:
                    span = min(span, hi - lo + 1)
                    for i in held[lo]:
                        have[i] -= 1
                        if not have[i]:
                            del have[i]
                    lo += 1
            hit_keys = frozenset(k for k, h in zip(keys, held) if h)
            if hit_keys in seen:            # overlapping chunks: the same rows hold the terms
                continue
            seen.add(hit_keys)
            anchor = max(range(len(keys)), key=lambda n: (len(held[n]), -n))
            found.append((span, -newest.get(cid, 0), cid, keys, anchor))
        if not found:
            return None
        found.sort()
        return len(found), [rows[keys[anchor]] for _span, _ts, _cid, keys, anchor in found[:a.limit]]

    def browse(self, con, a, q, flt, cursor, tz):
        body, params = self.body(q, flt)
        total = con.execute(f"SELECT count(*) {body}", params).fetchone()[0]
        extra, xp, desc = [], [], True
        if cursor:
            direction, *key = cursor
            desc = direction == "before"
            cols = ", ".join(f"t.{c}" for c in self.sort_cols)
            ph = ", ".join("?" for _ in self.sort_cols)
            extra = [f"({cols}) < ({ph})" if desc else f"({cols}) > ({ph})"]
            xp = key
        body2, params2 = self.body(q, flt, extra, xp)
        d = "DESC" if desc else "ASC"
        order = ", ".join(f"t.{c} {d}" for c in self.sort_cols)
        rows = con.execute(f"SELECT t.* {body2} ORDER BY {order} LIMIT ?", params2 + [a.limit + 1]).fetchall()
        more = len(rows) > a.limit
        rows = rows[:a.limit]
        if desc:
            rows.reverse()
        marks = q.marks if q else []
        out = [self.hit(r, tz, marks, a.width) for r in rows]
        page = {"before": out[0]["cursor"] if out else None, "after": out[-1]["cursor"] if out else None,
                "more_older": more if desc else None, "more_newer": more if not desc else None}
        return {"mode": "browse", "total": total, "rows": out, "page": page}

    def aggregate(self, con, a, q, flt, tz):
        body, params = self.body(q, flt)
        if a.mode == "count":
            total = con.execute(f"SELECT count(*) {body}", params).fetchone()[0]
            return {"mode": "count", "total": total, "rows": []}
        if a.mode == "timeline":    # one pass: rows without a date fall in the NULL bucket, counted in the total only
            rows = con.execute(f"SELECT CASE WHEN t.ts > 0 THEN {index.month_sql('t.ts', tz)} END AS bucket, "
                               f"count(*) AS n {body} GROUP BY bucket ORDER BY bucket", params).fetchall()
            total = sum(r["n"] for r in rows)
            rows = [r for r in rows if r["bucket"] is not None]
            kept, omitted = index.clip_buckets([{"bucket": r["bucket"], "n": r["n"]} for r in rows], a.limit)
            return {"mode": "timeline", "total": total, "rows": kept, "omitted_buckets": omitted}
        col = self.group_modes[a.mode].col
        # the total is the sum over every group (the window runs before LIMIT): one pass over the matches
        rows = con.execute(f"SELECT {col} AS gid, count(*) AS n, MIN(CASE WHEN t.ts > 0 THEN t.ts END) AS f, "
                           f"MAX(CASE WHEN t.ts > 0 THEN t.ts END) AS l, sum(count(*)) OVER () AS total {body} "
                           f"GROUP BY {col} ORDER BY n DESC, gid LIMIT ?", params + [a.limit]).fetchall()
        total = rows[0]["total"] if rows else (0 if a.limit > 0 else
                                               con.execute(f"SELECT count(*) {body}", params).fetchone()[0])
        return {"mode": a.mode, "total": total, "rows": [self.group_row(con, r, a.mode, tz) for r in rows]}

    # ---- entry point (what the module-level run() delegates to)
    def run(self, a):
        index._NOTES = []                           # stdout is one object, the notes inside it
        try:
            return self._run(a)
        finally:
            index._NOTES = None

    def _run(self, a):
        data_root = index.load_data_root(a.config)
        tz = index.parse_tz(a.tz)
        index.check_numbers(a)
        query = index.query_text(a)
        if a.before and a.after:
            raise UsageError("give --before or --after, not both")
        extra = self.check_args(a)
        cursor = None
        if extra is None:
            if a.before:
                cursor = ("before",) + self.parse_cursor(a.before, "--before", before=True)
            elif a.after:
                cursor = ("after",) + self.parse_cursor(a.after, "--after", before=False)
        if a.hybrid and (a.mode != "hits" or query is None or cursor or extra is not None
                         or (self.list_flag and getattr(a, self.list_flag))):
            raise UsageError("--hybrid ranks hits: give a query, with --mode hits and no --before/--after")
        if a.hybrid and a.sort != "rank":
            raise UsageError("--sort orders keyword hits by date: not with --hybrid, which ranks them")
        q = exact = normalized = None
        made = ()
        relaxed = window = False
        if query is not None and extra is None:
            q, exact, normalized, made = self.compile(query, a.literal)
        con, meta, fresh = index.open_search(data_root, self.spec)
        try:
            index.warn_if_stale(self.spec, fresh)
            flt = self.filters(a, tz)
            if extra is not None:
                res = self.extra_result(con, a, extra, query, tz)
            elif self.list_flag and getattr(a, self.list_flag):
                res = self.list_all(con, a, tz)
            else:
                if q is None and not flt.selector:
                    raise UsageError(self.browse_hint)
                if cursor and a.mode != "hits":
                    raise UsageError(f"--before/--after page through {self.hits_noun} (--mode hits) only")
                if q is not None:
                    if q.weak:
                        index.note(f"{', '.join(q.weak)}: a single character cannot use the n-gram index; "
                                    f"falling back to a slower substring scan")
                    elif not q.fts:
                        index.note("no term could use the index, so this is a full scan")
                if a.mode == "hits" and (q is None or cursor):
                    res = self.browse(con, a, q, flt, cursor, tz)
                elif a.mode == "hits":
                    res, hy = None, None
                    if a.hybrid:
                        from . import dense  # noqa: PLC0415
                        body, params = self.body(q, flt)
                        # its keyword list is the windows', or relaxes, as plain hits do
                        none = not con.execute(f"SELECT 1 {body} LIMIT 1", params).fetchone()
                        win = self.window_hits(con, a, query, q, flt, data_root) if none and not a.literal else None
                        lo = self.loosen(normalized or query, a.literal, made) if none and not win else None
                        if lo:
                            (q, normalized), exact, relaxed = lo, None, True
                        res, hy = dense.hybrid(self, con, a, query, q, exact, flt, tz, data_root, fresh, relaxed,
                                               kw_rows=win[1][:dense.KW_N] if win else None,
                                               total=win[0] if win else None)
                        if win and res is not None:
                            window = True
                        if res is None:
                            index.note(f"--hybrid unavailable ({hy['reason']}): keyword hits only")
                        elif hy["stale"]:
                            index.note(f"the embeddings are behind the index: what changed since rank by keyword "
                                        f"only until `manage.py embed {self.name}` runs")
                    if res is None:
                        res = self.hits(con, a, q, flt, tz, exact)
                        lo = self.loosen(normalized or query, a.literal, made) if not res["total"] and not relaxed else None
                        if lo:
                            (q, normalized), relaxed = lo, True
                            res = self.hits(con, a, q, flt, tz)
                    if relaxed:
                        index.note("no row matched every term, so these rows match any of them (relaxed)")
                    if window:
                        index.note("no row held every term, so the keyword list is the rows of stretches of one "
                                    "conversation or page that hold them all between them (window)")
                    if hy is not None:
                        res["hybrid"] = hy
                else:
                    res = self.aggregate(con, a, q, flt, tz)
            shown = len(res["rows"])
            if not res["total"]:
                index.note(f"nothing matched: not proof of absence (index seq {fresh['seq']} of ledger seq "
                           f"{fresh['ledger_seq']}) -- widen the terms or drop a filter before concluding")
            folded = a.dedup and dedup(res["rows"])     # the whole texts: two that differ past --max-text differ
            if a.max_text and (cut := cut_texts(res["rows"], a.max_text)):
                index.note(f"{cut} text(s) longer than --max-text {a.max_text} were cut there (cut: true); "
                           f"--max-text 0 prints them whole")
            if res["mode"] == "hits" and res["total"] > shown:
                index.note(f"{shown} of {res['total']} rows shown: raise --limit for the rest")
            if folded:
                index.note(f"{folded} row(s) with the text of an earlier row were folded into it (also)")
            if a.fields and a.fields != "all":
                keep_fields(res["rows"], {f.strip() for f in a.fields.split(",")})
            env = {"source": self.name, "mode": res["mode"], "query": query, "normalized_query": normalized,
                   "relaxed": relaxed, "window": window, "filters": flt.summary(a), "tz": index.tz_label(tz)}
            env.update({k: v for k, v in res.items() if k != "mode"})
            env.update(updated_at=meta.get("updated_at"),
                       index={"seq": fresh["seq"], "ledger_seq": fresh["ledger_seq"], "stale": fresh["stale"]},
                       notes=index._NOTES)
            if a.fields is None and a.format == "json":
                compact_rows(env["rows"], self.fields, a.width if q is not None else 0, env)
                env = compact_env(env)
            print(lines(env, a.width) if a.format == "lines" else index.dumps(env))
        finally:
            con.close()
        return index.EXIT_OK


def cut_texts(rows, n):
    """Cut the "text", "tools" and "recipients" of rows (and of their "context" rows) longer than n + 1 characters
    to n + "…" (one of n + 1 would lose a character and save none), setting "cut": true on that row; -> how many
    texts were cut."""
    cut = 0
    for row in rows:
        for k in ("text", "tools", "recipients"):
            if isinstance(row.get(k), str) and len(row[k]) > n + 1:
                row[k], row["cut"] = row[k][:n] + "…", True
                cut += 1
        cut += cut_texts(row["context"] if isinstance(row.get("context"), list) else (), n)
    return cut


DEDUP_MIN = 20                  # shorter texts ("네", "확인했습니다") are separate events, not copies of a notice
ALSO_KEYS = ("app", "date", "room", "channel", "team", "guild", "sender")


def dedup(rows):
    """--dedup: fold each row whose text (its whitespace and leading @mentions aside) is that of an earlier row
    into that row, which names it in "also" (where and when it was posted too); -> how many were folded."""
    first, out = {}, []
    for row in rows:
        text = " ".join(str(row.get("text") or "").split())
        text = text[len(re.match(r"(?:@\S+(?: |$))*", text).group()):]
        if len(text) >= DEDUP_MIN and text in first:
            first[text].setdefault("also", []).append({k: row[k] for k in ALSO_KEYS if k in row})
            continue
        first.setdefault(text, row)
        out.append(row)
    folded = len(rows) - len(out)
    rows[:] = out
    return folded


def keep_fields(rows, fields):
    """--fields: drop every key of the rows not in `fields`; their "context" rows stay, cut the same way, and so
    does --dedup's "also"."""
    for i, row in enumerate(rows):
        rows[i] = {k: v for k, v in row.items() if k in fields or k in ("context", "also")}
        if isinstance(rows[i].get("context"), list):
            keep_fields(rows[i]["context"], fields)


MARKS = ("snippet", "cut", "hit", "root", "sources", "context", "also", "app")      # what a mode adds to a hit row
# the container a row shares with what is above it: the envelope of a whole unit, the hit of a context row
SHARED = ("room", "channel", "team", "guild", "page_title", "page_id", "subject", "thread_id", "project", "session_id")
ECHO = ("source", "tz", "updated_at")                               # what the caller chose, and the index's build time
QUIET = ("normalized_query", "relaxed", "window", "filters", "notes")       # in the envelope only when they say something


def compact_rows(rows, fields, width, of):
    """The JSON rows without --fields: a hit row (one with "text") keeps the app's `fields` and the marks a mode
    adds, minus every empty value (false, null, 0, "", []), the container that `of` (the envelope; for a context
    row, its hit) already names, and the snippet that repeats its text: of a whole text of at most `width`
    characters, or of any text when no query ran (`width` 0: it is the text's head). Group, list and timeline rows
    stay as they are."""
    for i, row in enumerate(rows):
        if "text" not in row:
            continue
        if isinstance(row.get("context"), list):
            compact_rows(row["context"], fields, width, row)
        body = len(row["text"] or "") + len(row.get("tools") or "")
        repeats = body and (not width or (body <= width and not row.get("cut")))
        rows[i] = {k: v for k, v in row.items()
                   if v and (not fields or k in fields or k in MARKS) and not (k == "snippet" and repeats)
                   and not (k in SHARED and of.get(k) == v)}


def compact_env(env):
    """The JSON envelope without --fields: no echo of the call (source, tz) and no build time of the index; the
    rewritten query, the flags, the filters and the notes only when they say something; of "hybrid" whether it ran,
    why not, and stale when true. Everything else (total, rows, index, page, a mode's own keys) stays."""
    out = {k: v for k, v in env.items() if k not in ECHO}
    if "filters" in out:
        out["filters"] = {k: v for k, v in out["filters"].items() if v}
    if "hybrid" in out:
        out["hybrid"] = {k: v for k, v in out["hybrid"].items()
                         if k in ("available", "reason") or (k == "stale" and v)}
    return {k: v for k, v in out.items() if v or k not in QUIET}


PLACE_KEYS = ("room", "channel", "page_title", "subject", "project")    # where a row is from, by app


def lines(env, width=140):
    """--format lines: the envelope as text -- a "#" line of totals and flags (one per app of `search all`), the
    notes, then one line per row: date | [app] | room/channel/page/subject/project | sender | snippet (a group or
    timeline row: [app] | label | n); context rows indented under their hit, the hit itself marked ">". The
    snippet is the last column: a " | " inside it is not escaped."""
    def tags(e):
        ix = e.get("index") or {}
        return "".join(f" {k}" for k in ("relaxed", "window") if e.get(k)) + (" stale" if ix.get("stale") else "") \
            + (f" error: {e['message']}" if e.get("error") else "")

    def place(r):
        return next((r[k] for k in PLACE_KEYS if r.get(k)), "")

    def line(r, of=None):                   # of: the hit a context row belongs to (it may not name its app or place)
        own = r if "app" in r else of or {}
        app = [own["app"]] if "app" in own else []
        if "n" in r and "date" not in r:
            cols = [*app, r.get("label") or r.get("bucket"), r["n"]]
        else:
            text = r.get("snippet") or index.clip(index.flat(r.get("text")), width)
            cols = [r.get("date"), *app, place(r) or place(of or {}), r.get("sender") or r.get("role"), text]
        return " | ".join(index.flat(str(c or "")) for c in cols)     # a line break in any value would split the row

    rows = env.get("rows") or []
    apps = env.get("apps") or {}
    mode = env.get("mode") or next((e["mode"] for e in apps.values() if e.get("mode")), "hits")
    out = [f"# {env.get('source')} {mode} total={env.get('total')} shown={len(rows)}{tags(env)}"]
    for app, e in apps.items():
        out.append(f"# {app}" + (f" total={e['total']}" if "total" in e else "") + tags(e))
        out.extend(f"# note [{app}]: {n}" for n in e.get("notes") or [])
    out.extend(f"# note: {n}" for n in env.get("notes") or [])
    if env.get("page"):
        out.append("# page " + json.dumps(env["page"], ensure_ascii=False))
    out = [index.flat(h) for h in out]      # a note, an error or an app name may hold a line break too
    for r in rows:
        out.append(line(r))
        if isinstance(r.get("context"), list):
            out.extend(("> " if c.get("hit") else "  ") + line(c, r) for c in r["context"])
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ steps

_SEVERITY = {0: 0, 2: 1, 75: 2, 1: 3}

_EPILOG = """output (--json): one object -- "rows" the hits or group rows (cut at --limit), "total" all matches,
"notes" remarks (strings), "index" {seq, ledger_seq, stale}, "normalized_query" the rewritten query, "relaxed" true
when a zero-hit search retried its terms OR-ed; on a non-zero exit code {"error", "message", "rc"}.
Without --fields the object is compact: a hit row holds the keys to read it by (date, place, sender, text, the id
that --thread / --session / --page-text takes), a key whose value is empty or false is left out of the row and of
the envelope (no "deleted": not deleted; no "relaxed": false; no "notes": none), a row does not repeat the channel,
page or session the envelope names (nor a context row its hit's), and "snippet" comes only where a query matched in a
text longer than --width. --fields all prints every key (the other ids, cursors, ts_ms, flags) and the whole envelope.
--format lines prints the rows as text, one line per row, instead of the object."""


def _parser(mods):
    ap = index.Parser(prog="manage.py", description="Full-text search over the raw ledger, one index per app.")
    sub = ap.add_subparsers(dest="command", required=True, metavar="{index,search}")
    ix = sub.add_parser("index", help="build or catch up the search indexes")
    ix.add_argument("--config", required=True, help="config file (only data_root is read)")
    # one app per process, so its one index; several installed apps (the core tests' toy apps) index one by one
    ix.add_argument("--source", choices=tuple(mods) + ("all",), default="all", help=argparse.SUPPRESS)
    ix.add_argument("--rebuild", action="store_true", help="rebuild from the whole ledger")
    ix.add_argument("--json", action="store_true")
    se = sub.add_parser("search", help="search one app's index")
    by_label = se.add_subparsers(dest="source", required=True, metavar="{" + ",".join(mods) + "}")
    for name, mod in mods.items():
        p = by_label.add_parser(name, description=(mod.__doc__ or "").split("\n\n")[0], epilog=_EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
        _driver(mod).add_arguments(p)
    return ap


def _driver(mod):
    """What parses and runs a search of the app: its DRIVER, or the module itself (add_arguments(p), run(a))."""
    return getattr(mod, "DRIVER", mod)


def _worst(a, b):
    return a if _SEVERITY.get(a, 3) >= _SEVERITY.get(b, 3) else b


def _fmt_report(name, r):
    parts = [f"{name}: {r['action']}"]
    if r.get("reason"):
        parts.append(f"reason={r['reason']}")
    for k in ("seq", "ledger_seq", "manifests", "records", "rows", "deleted", "seconds"):
        if k in r:
            parts.append(f"{k}={r[k]}")
    if r.get("blocked") == "mid_commit":
        parts.append(f"behind: manifest {r['blocked_seq']} is still being committed by capture")
    elif r.get("blocked") == "defect":
        parts.append(f"STOPPED: manifest {r['blocked_seq']} or one of its segments cannot be read")
    elif r.get("behind"):
        parts.append("behind")
    return " ".join(parts)


def cmd_index(a, mods):
    data_root = index.load_data_root(a.config)
    names = tuple(mods) if a.source == "all" else (a.source,)
    reports, rc = {}, index.EXIT_OK
    if not names and not a.json:
        print("index: the app has no search source")
    for name in names:
        mod = mods[name]
        try:
            r = index.update(data_root, mod.SPEC, rebuild=a.rebuild)
        except Busy:
            r = {"source": name, "action": "busy", "reason": "another index update holds the lock"}
            rc = _worst(rc, index.EXIT_BUSY)
        except LedgerDefect:
            r = {"source": name, "action": "failed", "reason": "a committed ledger file cannot be read"}
            rc = _worst(rc, index.EXIT_ERR)
        except Exception as e:  # noqa: BLE001 -- one source's failure must not keep the other from catching up
            r = {"source": name, "action": "failed", "reason": f"error {type(e).__name__}: {e}"}
            print(f"search: {name}: error {type(e).__name__}: {e}", file=sys.stderr)
            rc = _worst(rc, index.EXIT_ERR)
        if r.get("blocked") == "defect":
            rc = _worst(rc, index.EXIT_ERR)
        reports[name] = r
    if a.json:
        print(index.dumps(reports))
    else:
        for name, r in reports.items():
            print(_fmt_report(name, r))
    return rc


def main(argv=None):
    """The index and search steps, run in-process: `manage.py capture` runs `index` as its index step and
    `manage.py search` runs `search` (rawlayer.management.commands.capture, .search); not a command surface.

      index <app>     --config CFG [--rebuild] [--json]
                      bring <data_root>/index/<app>.sqlite up to the committed ledger (incremental; a full rebuild
                      when the index is missing, outdated, or the ledger was reset)
      search <app>    --config CFG [QUERY] ...    search the app's index (<app>/search.py; --help for its options)

    The selected app's search.py is its source (rawlayer.registry); an app without one has no index. A data root
    whose ledger belongs to another app is refused (exit 2). Exit codes: 0 ok (0 hits included) |
    2 usage, bad query, missing or outdated index | 75 index lock busy | 1 unexpected error (also: a committed
    ledger file the index needs cannot be read). A failure is a line on stderr; with --json it is also one object
    on stdout, {"error": usage|busy|ledger_defect|error, "message", "rc"}, so stdout always parses."""
    index.setup_stdio()
    argv = sys.argv[1:] if argv is None else argv
    busy = "the index is being updated by another process (lock busy)"

    def fail(kind, msg, rc, shown=None):
        print(f"search: {msg}", file=sys.stderr)
        if wants_json(argv):
            print(index.dumps({"error": kind, "message": shown or msg, "rc": rc}))
        return rc
    try:
        mods = dict(registry.search_modules())
        a = _parser(mods).parse_args(argv)
        if a.command == "index":
            return cmd_index(a, mods)
        return _driver(mods[a.source]).run(a)
    except SystemExit as e:                 # --help
        return e.code if isinstance(e.code, int) else index.EXIT_USAGE
    except UsageError as e:
        return fail("usage", str(e), index.EXIT_USAGE)
    except Busy:
        return fail("busy", busy, index.EXIT_BUSY)
    except LedgerDefect as e:
        return fail("ledger_defect", f"ledger defect: {e}", index.EXIT_ERR)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        if index.is_locked(e):         # a query statement waited out an index write
            return fail("busy", busy, index.EXIT_BUSY)
        # the exception's text may quote data: stdout names its type only
        return fail("error", f"error {type(e).__name__}: {e}", index.EXIT_ERR, f"error {type(e).__name__}")
