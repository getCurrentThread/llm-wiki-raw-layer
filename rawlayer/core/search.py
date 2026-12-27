# -*- coding: utf-8 -*-
"""The search core: an app's index <data_root>/index/<name>.sqlite and its `manage.py search <name>` command, as
functions over the app's APP dict (in <app>/search.py). Nothing here names an app.

THE INDEX IS A PURE FUNCTION OF THE LEDGER: it is folded from the committed records of <data_root>/raw in ledger
order (manifest seq, then the manifest's segment order, then line order) by the same fold for a rebuild and a
catch-up, so both give the same rows. A manifest counts once it and every segment it lists exist under their final
names (a *.part segment: capture is mid-commit, the catch-up stops before it and reports behind); manifests count in
an unbroken run from seq 1, and one that cannot be read stops the run (exit 1). meta holds the stamps (source,
schema_version, tokenizer, extractor_version) and the watermark (head seq, run and sha256 of its manifest file);
other stamps, a watermark the ledger no longer has, a manifest that is not a capture or a catch-up of more than
FULL_REBUILD_RECORDS records rebuild. A rebuild writes <name>.sqlite.new, checks it and swaps it in; a catch-up applies
one manifest per transaction with its watermark. One writer at a time (<name>.lock). A search opens the index
read-only.

Exit codes: 0 ok (0 hits too) | 2 usage, bad query, missing or outdated index | 75 index lock busy | 1 error (also a
committed ledger file the index needs that cannot be read). A failure is a line on stderr; with --json also one
object on stdout, {"error": usage|busy|ledger_defect|error, "message", "rc"}, so stdout always parses.

APP, the app contract ([default]; a key without one is required):
  name                 the app label: the index file, its "source" stamp, the envelope's source
  origin               the origin whose records the index folds
  origins              the origins whose records fold into one index, for an app with several [(origin,)]
  schema               CREATE statements of the content table and its helper tables (no FTS table, no trigger)
  table                the content table; <table>_fts indexes its ng column
  title                <table>_fts also indexes its tng column (fts.title_ng), ranked higher [false]
  schema_version       stamped as 1.<schema_version>; extractor_version: stamped as it is; a change rebuilds
  fold(con, rec, seq, st)  one record into the tables; odd values counted in st["counts"], never raised
  finish(con)          a rebuild's derived rows, once after the last manifest
  derive(con, st)      a catch-up's derived rows, after each manifest
  state()              the fold's own keys of st, besides full and counts [none]
  deleted_count        SQL aggregate over table, the rebuild report's deleted [coalesce(sum(deleted), 0)]
  doc                  the description of `search <name> --help`
  query_table          what a search reads as t [table]
  text_col             what a verified term is checked against: a column of t or an expression over t [message]
  deleted_sql          hides a deleted row unless --include-deleted [t.deleted = 0]
  when                 (column of t, its units per second): what --since/--until compare [(ts_ms, 1000)]
  hide(a)              " AND ..." on the rows of the default neighbours [" AND <deleted_sql>" unless --include-deleted]
  cap_short            a row shorter than the average ranks as one of average length, so the newest of the short rows
                       comes first instead of the shortest (short_cap()) [false]
  sort_cols            the keyset sort key, outermost first: the browse order and the --before/--after cursor
  cursor(value, flag)  a cursor -> its sort key values (a usage() failure when it is malformed)
  context_col          the column --context's neighbours share
  container            the column of collect's containers, which chunk_units takes [context_col]
  neighbours(con, r, n, a)  a hit's --context rows, r among them [the n rows before r in its context_col by the sort
                       key, r, then the n after]
  fields               the keys of a hit row the compact JSON keeps
  shared               the keys of a row's container: a compact row leaves out those its envelope (a context row:
                       its hit) holds with the same value [none]
  also                 the keys of a folded row that --dedup's also names, in this order [date, sender]
  cut                  the keys of a row whose strings --max-text cuts [text]
  place                the key of a row's place in --format lines (a context row without one: its hit's) [none]
  groups               {mode: {col, key, table, label, extra, untitled, fallback}}: the group modes of --mode; a row
                       per col value, under key, labelled from table's label column (also its extra (key, column)
                       pairs); a group with no label takes untitled, else its id, else fallback. A mode the app
                       counts itself: {aggregate(con, a, sql, params, tz)} -> its result, sql the matching rows'
                       FROM ... WHERE
  arguments            [(flag, add_argument keywords)], the app's own options [none]
  check(a)             the app's own usage errors [none]
  filters(a, where, params)  appends the app's WHERE parts on t -> true when they select rows
  summary(a, flt)      the envelope's filters
  hit(r, tz, marks, width)   a row of the envelope; context_row(c, a, tz): a --context row [hit, no marks]
  unit, unit_rows(con, a, query, tz)  the attribute of the whole-unit option (--session, --thread) and its rows [none]
  list(con, a, tz, flt)  the --list rows [none: no --list]
  sender_help, hits_noun, browse_hint  --sender's help [of a sender name], the cursor error's noun [messages], the
                       error of a search with no query and no selection
  chunk_units(con, container)  a container's units for collect (rawlayer/collect.py) [none: collect refuses the app]

The registry refuses an app whose APP lacks a required key (origins may stand for origin), names another app, or
holds a hook that is not callable (contract())."""
import argparse
import calendar
import contextlib
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import unicodedata
import zlib
from collections import Counter
from pathlib import Path

from .. import registry
from ..capture import fsio, paths
from ..cli import wants_json
from ..search import fts as tx, normalize
from . import ledger

LIMIT, WIDTH, MAX_TEXT = 20, 140, 2000          # the defaults of --limit, --width and --max-text
SKIM_WIDTH = 28
LIMIT_NOTE = "rows shown: raise --limit for the rest"
FULL_REBUILD_RECORDS = 200_000                  # a catch-up larger than this rebuilds instead (bulk FTS build)
META_DDL = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID;
CREATE TABLE counts(k TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
"""
BUSY = "the index is being updated by another process (lock busy)"
EXIT_OK, EXIT_ERR, EXIT_USAGE, EXIT_BUSY = 0, 1, 2, 75
NOTES = []                                      # the notes of the search that runs: they go into its envelope


class Fail(Exception):
    """Fail(kind, message, rc): usage (2), busy (75), ledger_defect (1)."""


def usage(msg):
    return Fail("usage", msg, EXIT_USAGE)


def defect(msg):
    return Fail("ledger_defect", "ledger defect: " + msg, EXIT_ERR)


def note(msg):
    NOTES.append(msg)


def complete(app):
    """APP with the default of every key it leaves out (the table above)."""
    out = {"state": dict, "deleted_count": "coalesce(sum(deleted), 0)", "query_table": app.get("table"),
           "text_col": "message", "deleted_sql": "t.deleted = 0", "arguments": (), "check": lambda a: None,
           "unit": None, "sender_help": "substring of the sender name (or an exact user id)", "hits_noun": "messages",
           "shared": (), "also": ("date", "sender"), "cut": ("text",), "place": None, "title": False, "list": None,
           "cap_short": False, "when": ("ts_ms", 1000), **app}
    if "origin" in out:
        out.setdefault("origins", (out["origin"],))
    out.setdefault("container", out.get("context_col"))
    out.setdefault("hide", lambda a: "" if a.include_deleted else " AND " + out["deleted_sql"])
    out.setdefault("neighbours", lambda con, r, n, a: neighbours(con, out, r, n, out["hide"](a)))
    out.setdefault("context_row", lambda c, a, tz: out["hit"](c, tz, [], a.width))
    return out


REQUIRED = ("name", "schema", "table", "schema_version", "extractor_version", "fold", "finish", "derive", "doc",
            "sort_cols", "cursor", "context_col", "fields", "groups", "filters", "summary", "hit", "browse_hint")
HOOKS = ("fold", "finish", "derive", "state", "hide", "cursor", "neighbours", "check", "filters", "summary",
         "hit", "context_row", "unit_rows", "list", "chunk_units")


def contract(app, label):
    """What in app breaks the contract above for the app labelled label -> None when nothing does."""
    if not isinstance(app, dict):
        return "is missing"
    missing = [k for k in REQUIRED if k not in app] + ([] if "origin" in app or "origins" in app else ["origin"])
    if missing:
        return "lacks " + ", ".join(missing)
    if app["name"] != label:
        return "name must be the app label"
    bad = [k for k in HOOKS if app.get(k) is not None and not callable(app[k])]
    return "has " + ", ".join(bad) + " not callable" if bad else None


# ------------------------------------------------------------------------------------------------ ledger

def load_data_root(config, parent=None):
    """data_root of a capture config, as a Path; nothing else in it is read. It must be an existing absolute directory
    inside `parent`, by default the protected data parent (capture.paths.DATA_PARENT), <data_root>/index must not lead
    out of it through a junction (the index holds plaintext), and the ledger must be this app's: else a usage
    failure."""
    if not config:
        raise usage("--config is missing")
    try:
        d = fsio.read_json(config)
    except OSError:
        raise usage("config file unreadable") from None
    except ValueError as e:
        raise usage(f"config file unreadable ({e})") from None
    dr = d.get("data_root") if isinstance(d, dict) else None
    root = Path(dr) if isinstance(dr, str) else None
    if root is None or not root.is_absolute() or not root.is_dir():     # is_absolute() first: Path("") is "."
        raise usage("config: data_root must be an existing absolute directory")
    parent = Path(parent or paths.DATA_PARENT).resolve()
    if not paths.inside(root.resolve(), parent):
        raise usage("config: data_root is outside the protected data parent")
    idx = root / "index"
    if idx.exists(follow_symlinks=False) and not paths.inside(idx.resolve(), parent):
        raise usage("data_root\\index leads outside the protected data parent")
    try:                        # one app, one ledger: never index or search another app's data root
        foreign = ledger.foreign_origins(root / "raw")
    except (OSError, ledger.Corrupt):
        foreign = []            # what cannot be read is the index's to report (a defect)
    if foreign:
        raise usage("config: the data root's ledger belongs to another app")
    return root


def manifests(raw):
    """([(seq, run, path)] of the manifest files in an unbroken run from seq 1, the highest seq on disk)."""
    try:
        names = [p.name for p in (raw / "manifests").iterdir()]
    except OSError:
        return [], 0
    found = sorted((int(m[1]), m[2], raw / "manifests" / m[0]) for m in map(ledger.MAN_RE.fullmatch, names) if m)
    refs = []
    for ref in found:
        if ref[0] != len(refs) + 1:
            break
        refs.append(ref)
    return refs, found[-1][0] if found else 0


def load(ref):
    """(manifest, sha256 of its bytes); a defect when it cannot be read or lacks what the index needs."""
    seq, run, path = ref
    try:
        data = path.read_bytes()
        man = json.loads(data)
    except (OSError, ValueError):
        raise defect(f"manifest {seq} unreadable") from None
    if not isinstance(man, dict) or man.get("seq") != seq or man.get("run") != run \
            or not isinstance(man.get("segments"), list):
        raise defect(f"manifest {seq} malformed")
    for s in man["segments"]:
        g = ledger.SEG_PATH.fullmatch(s["path"]) if isinstance(s, dict) and isinstance(s.get("path"), str) else None
        if g is None or not g[1] == g[2] == s.get("origin"):
            raise defect(f"manifest {seq} malformed segment entry")
    return man, hashlib.sha256(data).hexdigest()


def seg_path(raw, seg):
    return raw.joinpath(*seg["path"].split("/"))


def commit_state(raw, man):
    """ok: every segment is final; mid_commit: one is still *.part (looked for first: capture renames *.part to the
    final name, so a rename between the two checks is never seen as neither); missing otherwise."""
    state = "ok"
    for s in man["segments"]:
        p = seg_path(raw, s)
        if p.with_name(p.name + ".part").exists():
            state = "mid_commit"
        elif not p.exists():
            return "missing"
    return state


def records(raw, man, origins):
    """The records of the manifest's segments of these origins, in ledger order."""
    for s in man["segments"]:
        if s["origin"] not in origins:
            continue
        try:
            with gzip.open(seg_path(raw, s), "rb") as fh:
                for line in fh:
                    yield json.loads(line)
        except (OSError, EOFError, zlib.error, ValueError):
            raise defect(f"segment of manifest {man['seq']} unreadable") from None


# ------------------------------------------------------------------------------------------------ index

def stamp(app):
    return {"source": app["name"], "schema_version": "1." + app["schema_version"], "tokenizer": tx.TOKENIZER_VERSION,
            "extractor_version": app["extractor_version"]}


def index_path(root, app):
    return Path(root) / "index" / (app["name"] + ".sqlite")


@contextlib.contextmanager
def writer_lock(idir, name):
    """<idir>/<name>.lock held without blocking (busy when another writer has it; the OS releases it when we die)."""
    idir.mkdir(parents=True, exist_ok=True)
    fd = os.open(idir / (name + ".lock"), os.O_RDWR | os.O_CREAT)
    try:
        fsio.lock_fd(fd)
    except OSError:
        os.close(fd)
        raise Fail("busy", BUSY, EXIT_BUSY) from None
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            fsio.unlock_fd(fd)
        os.close(fd)


def set_meta(con, **kv):
    for k, v in kv.items():
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, None if v is None else str(v)))


def read_meta(con):
    return dict(con.execute("SELECT k, v FROM meta").fetchall())


def head_of(meta):
    try:
        return int(meta.get("head_seq"))
    except (TypeError, ValueError):
        return None


def watermark_ok(refs, meta, sha=True):
    """The index's head is the ledger's manifest of that seq: the same run id and, with sha, the same bytes."""
    head = head_of(meta)
    if head is None or head < 0 or head > len(refs):
        return False
    if head == 0:
        return True
    _seq, run, path = refs[head - 1]
    if run != meta.get("head_run"):
        return False
    try:
        return not sha or hashlib.sha256(path.read_bytes()).hexdigest() == meta.get("head_sha256")
    except OSError:
        return False


def update(root, app, rebuild=False):
    """Bring the app's index up to the committed ledger -> a report (counts only)."""
    t0 = time.monotonic()
    app = complete(app)
    raw, path = Path(root) / "raw", index_path(root, app)
    with writer_lock(path.parent, app["name"]):
        refs, top = manifests(raw)
        meta = None
        if path.exists():
            with contextlib.suppress(sqlite3.DatabaseError), contextlib.closing(
                    sqlite3.connect(path, timeout=30, isolation_level=None)) as con:
                meta = read_meta(con)       # the first read-write open rolls back a hot journal
        reason = "requested" if rebuild else "missing" if not path.exists() else "unreadable" if meta is None \
            else "version" if any(meta.get(k) != v for k, v in stamp(app).items()) \
            else "ledger_reset" if not watermark_ok(refs, meta) else None
        plan = None if reason else plan_catch_up(raw, refs, head_of(meta), app)
        if plan and plan["reason"]:
            reason = plan["reason"]
        rep = build(raw, refs, path, app, reason) if reason else catch_up(raw, path, app, plan)
        rep.update(source=app["name"], ledger_seq=top, seconds=round(time.monotonic() - t0, 1), behind=rep["seq"] < top)
        if top > len(refs) and not rep["blocked"]:      # a manifest file missing mid-ledger
            rep.update(blocked="defect", blocked_seq=len(refs) + 1)
        return rep


def plan_catch_up(raw, refs, head, app):
    """The manifests after head to apply, or a reason to rebuild instead."""
    todo, blocked, pending = [], None, 0
    for ref in refs[head:]:
        try:
            man, sha = load(ref)
        except Fail:
            blocked = ("defect", ref[0])
            break
        st = commit_state(raw, man)
        if st != "ok":
            blocked = (st if st == "mid_commit" else "defect", ref[0])
            break
        if man.get("type") != "capture":
            return {"reason": "manifest_type"}
        pending += sum(s["records"] for s in man["segments"] if s["origin"] in app["origins"]
                       and type(s.get("records")) is int)
        todo.append((ref, {"seq": man["seq"], "segments": man["segments"]}, sha))   # not the large per-container facts
    if pending > FULL_REBUILD_RECORDS:
        return {"reason": "large_catch_up"}
    return {"reason": None, "todo": todo, "blocked": blocked}


def fold_manifest(con, raw, app, man, seq, st):
    """Fold one manifest's records; its counters go to the counts table and a catch-up derives what they touched.
    -> the number of records."""
    n = 0
    for rec in records(raw, man, app["origins"]):
        app["fold"](con, rec, seq, st)
        n += 1
    for k, c in sorted(st["counts"].items()):
        if c:
            con.execute("INSERT INTO counts(k, n) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET n = n + excluded.n", (k, c))
    st["counts"].clear()
    if not st["full"]:
        app["derive"](con, st)
    return n


def new_state(app, full):
    """The st a fold gets: full (a rebuild), counts (the counters of odd values), and the app's own keys."""
    return {"full": full, "counts": Counter(), **complete(app)["state"]()}


def report(action, reason, seq, applied, n, blocked, **stats):
    return {"action": action, "reason": reason, "seq": seq, "manifests": applied, "records": n,
            "blocked": blocked[0] if blocked else None, "blocked_seq": blocked[1] if blocked else None, **stats}


def catch_up(raw, path, app, plan):
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    for pragma in ("journal_mode=DELETE", "synchronous=NORMAL", "temp_store=MEMORY"):
        con.execute("PRAGMA " + pragma)
    applied = n = 0
    blocked = plan["blocked"]
    try:
        st = new_state(app, False)
        for ref, man, sha in plan["todo"]:
            con.execute("BEGIN IMMEDIATE")
            try:
                n += fold_manifest(con, raw, app, man, ref[0], st)
                set_meta(con, head_seq=ref[0], head_sha256=sha, head_run=ref[1], updated_at=ledger.iso())
                con.execute("COMMIT")
            except BaseException as e:
                con.execute("ROLLBACK")
                if not (isinstance(e, Fail) and e.args[0] == "ledger_defect"):
                    raise
                blocked = ("defect", ref[0])
                break
            applied += 1
        head = head_of(read_meta(con))
        counts = dict(con.execute("SELECT k, n FROM counts ORDER BY k").fetchall())   # no row totals: they scan
    finally:
        con.close()
    return report("updated" if applied else "current", None, head, applied, n, blocked, **counts)


def fts_triggers(table, title=False):
    """The FTS maintenance triggers of table (its ng column, and tng with title), one statement each (executescript
    would commit the transaction)."""
    fts, cols = table + "_fts", "ng, tng" if title else "ng"
    new, old = ("new.ng, new.tng", "old.ng, old.tng") if title else ("new.ng", "old.ng")
    return (f"CREATE TRIGGER {table}_ai AFTER INSERT ON {table} BEGIN\n"
            f"  INSERT INTO {fts}(rowid, {cols}) VALUES (new.id, {new});\nEND;",
            f"CREATE TRIGGER {table}_ad AFTER DELETE ON {table} BEGIN\n"
            f"  INSERT INTO {fts}({fts}, rowid, {cols}) VALUES ('delete', old.id, {old});\nEND;",
            f"CREATE TRIGGER {table}_au AFTER UPDATE OF {cols} ON {table} BEGIN\n"
            f"  INSERT INTO {fts}({fts}, rowid, {cols}) VALUES ('delete', old.id, {old});\n"
            f"  INSERT INTO {fts}(rowid, {cols}) VALUES (new.id, {new});\nEND;")


def build(raw, refs, path, app, reason):
    """A full rebuild into <name>.sqlite.new, checked, then swapped in."""
    tmp = fsio.suffixed(path, ".new")
    for p in (tmp, fsio.suffixed(tmp, "-journal")):
        p.unlink(missing_ok=True)
    con = sqlite3.connect(tmp, isolation_level=None)
    applied = n = 0
    blocked, head, ok = None, (0, "", ""), False
    table, fts = app["table"], app["table"] + "_fts"
    try:
        for pragma in ("journal_mode=OFF", "synchronous=OFF", "temp_store=MEMORY", "cache_size=-200000"):
            con.execute("PRAGMA " + pragma)     # durability is moot: only a checked file is ever swapped in
        con.executescript(META_DDL)
        con.executescript(app["schema"])
        con.execute(tx.fts_ddl(table, title=app["title"]))
        if app["title"]:
            con.execute(tx.title_rank(fts))
        st = new_state(app, True)
        for ref in refs:
            try:
                man, sha = load(ref)
            except Fail:
                blocked = ("defect", ref[0])
                break
            state = commit_state(raw, man)
            if state != "ok":
                blocked = (state if state == "mid_commit" else "defect", ref[0])
                break
            con.execute("BEGIN")
            n += fold_manifest(con, raw, app, man, ref[0], st)      # a defect inside a segment aborts the build
            con.execute("COMMIT")
            head, applied = (ref[0], sha, ref[1]), applied + 1
        con.execute("BEGIN")
        app["finish"](con)
        con.execute(f"INSERT INTO {fts}({fts}) VALUES('rebuild')")
        for stmt in fts_triggers(table, app["title"]):
            con.execute(stmt)
        now = ledger.iso()
        set_meta(con, **stamp(app), head_seq=head[0], head_sha256=head[1], head_run=head[2], built_at=now,
                 updated_at=now, build_reason=reason)
        con.execute("COMMIT")
        con.execute(f"INSERT INTO {fts}({fts}, rank) VALUES('integrity-check', 1)")     # against the content table
        if con.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("new index failed quick_check")
        con.execute("PRAGMA journal_mode=DELETE")
        rows, deleted = con.execute(f"SELECT count(*), {app['deleted_count']} FROM {table}").fetchone()
        stats = {"rows": rows, "deleted": deleted, **dict(con.execute("SELECT k, n FROM counts ORDER BY k"))}
        ok = True
    finally:
        con.close()
        if not ok:
            tmp.unlink(missing_ok=True)
    # the settle rolled a hot one back; the file is replaced anyway
    fsio.suffixed(path, "-journal").unlink(missing_ok=True)
    try:
        fsio.replace_retry(tmp, path)       # Windows: a search may hold the old file open for a moment
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("index file is held open by another process (a running search?); retry") from None
    return report("rebuilt", reason, head[0], applied, n, blocked, **stats)


def index(app, argv):
    """The index step capture runs: --config CFG [--rebuild] [--json] -> one line of counts (a busy lock and a
    failure are reports too); exit 75 busy, 1 failed or stopped at a defect."""
    p = parser("manage.py index")
    p.add_argument("--config", required=True, help="config file (only data_root is read)")
    p.add_argument("--rebuild", action="store_true", help="rebuild from the whole ledger")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    root, name, rc = load_data_root(a.config), app["name"], 0
    try:
        r = update(root, app, rebuild=a.rebuild)
        rc = EXIT_ERR if r["blocked"] == "defect" else EXIT_OK
    except Fail as e:                   # the lock, or a defect inside a segment a rebuild reads
        busy = e.args[0] == "busy"
        r = {"source": name, "action": "busy" if busy else "failed",
             "reason": "another index update holds the lock" if busy else "a committed ledger file cannot be read"}
        rc = EXIT_BUSY if busy else EXIT_ERR
    except Exception as e:  # noqa: BLE001
        r, rc = {"source": name, "action": "failed", "reason": f"error {type(e).__name__}: {e}"}, EXIT_ERR
        print(f"search: {name}: error {type(e).__name__}: {e}", file=sys.stderr)
    if a.json:
        print(dumps({name: r}))
        return rc
    parts = [f"{name}: {r['action']}"] + ([f"reason={r['reason']}"] if r.get("reason") else [])
    parts += [f"{k}={r[k]}" for k in ("seq", "ledger_seq", "manifests", "records", "rows", "deleted", "seconds") if k in r]
    if r.get("blocked") == "mid_commit":
        parts.append(f"behind: manifest {r['blocked_seq']} is still being committed by capture")
    elif r.get("blocked") == "defect":
        parts.append(f"STOPPED: manifest {r['blocked_seq']} or one of its segments cannot be read")
    elif r.get("behind"):
        parts.append("behind")
    print(" ".join(parts))
    return rc


def main(argv):
    """The selected app's ["index", ...] (capture's index step) or ["search", <name>, ...] (manage.py search) -> the
    exit code. An app without a search.py has no index: its index step says so and passes."""
    mods = list(registry.search_modules().values())
    if mods:
        (mod,) = mods                   # one app per process
        return run(mod.APP, argv)
    if argv[0] == "index":
        print("{}" if wants_json(argv) else "index: the app has no search source")
        return EXIT_OK
    print(f"search: {argv[1]} has no search index", file=sys.stderr)
    if wants_json(argv):
        print(dumps({"error": "usage", "message": f"{argv[1]} has no search index", "rc": EXIT_USAGE}))
    return EXIT_USAGE


def setup_stdio():
    """UTF-8 console streams (a Windows console defaults to cp949 here): a command calls it, never an import."""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(encoding="utf-8", errors="replace")


def run(app, argv):
    """index(app, argv[1:]) or search(app, argv[2:]) -> the exit code; a failure is a line on stderr and, with --json,
    an error object on stdout (stdout always parses)."""
    setup_stdio()
    NOTES.clear()
    app = complete(app)

    def fail(kind, msg, rc, shown=None):
        print(f"search: {msg}", file=sys.stderr)
        if wants_json(argv):
            print(dumps({"error": kind, "message": shown or msg, "rc": rc}))
        return rc
    try:
        return index(app, argv[1:]) if argv[0] == "index" else search(app, argv[2:])
    except SystemExit as e:             # --help
        return e.code if isinstance(e.code, int) else EXIT_USAGE
    except Fail as e:
        return fail(*e.args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        if is_locked(e):                # a query statement waited out an index write
            return fail("busy", BUSY, EXIT_BUSY)
        # the exception's text may quote data: stdout names its type only
        return fail("error", f"error {type(e).__name__}: {e}", EXIT_ERR, f"error {type(e).__name__}")


# ------------------------------------------------------------------------------------------------ reading

def open_ro(path):
    con = sqlite3.connect(fsio.ro_uri(path, immutable=False), uri=True, timeout=15)
    con.execute("PRAGMA query_only=1")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA mmap_size=2147418112")      # SQLite's maximum: the re-check reads whole texts without a copy
    return con


def is_locked(e):
    """A read that waited out open_ro's timeout behind an index write: busy, not damaged."""
    return isinstance(e, sqlite3.OperationalError) and ("locked" in str(e) or "busy" in str(e))


def open_search(root, app):
    """(read-only connection, meta, freshness {seq, ledger_seq, stale}); the ledger's head is read from its file
    names only (the run id tells a reset ledger apart)."""
    name, path = app["name"], index_path(root, app)
    hint = f"when the owner asks, run: python -s -B manage.py capture {name}"
    if not path.exists():
        raise usage(f"no {name} index yet -- {hint}")
    con = open_ro(path)
    try:
        meta = read_meta(con)
    except sqlite3.DatabaseError as e:      # also a hot journal left by an index run that died
        con.close()
        if is_locked(e):
            raise Fail("busy", BUSY, EXIT_BUSY) from None
        raise usage(f"the {name} index cannot be read (damaged, or left mid-update by an index run that died) -- "
                    f"{hint} --rebuild-index if that does not help") from None
    if any(meta.get(k) != v for k, v in stamp(app).items()):
        con.close()
        raise usage(f"the {name} index was built by another version (schema/tokenizer/extractor) -- {hint} "
                    f"--rebuild-index")
    con.row_factory = sqlite3.Row
    tx.register_functions(con)
    refs, top = manifests(Path(root) / "raw")
    head = head_of(meta)
    stale = head is None or head != top or not watermark_ok(refs, meta, sha=False)
    return con, meta, {"seq": head, "ledger_seq": top, "stale": stale}


def stale_note(app, fresh):
    """The note of a search (or a collect) on an index that is not at the ledger's head; None when it is."""
    if not fresh["stale"]:
        return None
    seq, led = fresh["seq"], fresh["ledger_seq"]
    return (f"the {app['name']} index {'is behind' if seq is not None and seq < led else 'does not match'} the ledger "
            f"(index seq {seq}, ledger seq {led}): the newest captures may be missing or misstated here -- say so; "
            f"capture runs only when the owner asks")


# ------------------------------------------------------------------------------------------------ time

TZ_RE = re.compile(r"^(?:UTC|Z|([+-])([0-9]{1,2}):?([0-9]{2}))$", re.I)
DUR_RE = re.compile(r"^([0-9]{1,9})\s*([mhdw])$", re.I)     # nine digits: its milliseconds fit an int64
UNIT_S = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_tz(s):
    """--tz -> its offset in seconds."""
    m = TZ_RE.fullmatch((s or "").strip())
    if not m:
        raise usage(f"--tz {s!r}: use an offset like +09:00 (or UTC)")
    if m[1] is None:
        return 0
    hh, mm = int(m[2]), int(m[3])
    if hh > 14 or mm > 59:
        raise usage(f"--tz {s!r}: offset out of range")
    return (-1 if m[1] == "-" else 1) * (hh * 3600 + mm * 60)


def tz_label(off):
    return f"{'-' if off < 0 else '+'}{abs(off) // 3600:02d}:{abs(off) % 3600 // 60:02d}"


def parse_when(s, tz, end=False):
    """Unix seconds of --since/--until: YYYY, YYYY-MM, YYYY-MM-DD, 'YYYY-MM-DD HH:MM' (also with T) at offset tz, or a
    duration back from now (30m, 12h, 3d, 2w); with end, the LAST second of that period (--until is inclusive)."""
    v = (s or "").strip()
    m = DUR_RE.fullmatch(v)
    if m:
        return int(time.time() - int(m[1]) * UNIT_S[m[2].lower()])
    for fmt, unit in (("%Y-%m-%d %H:%M", "min"), ("%Y-%m-%dT%H:%M", "min"), ("%Y-%m-%d", "d"), ("%Y-%m", "m"),
                      ("%Y", "y")):
        try:
            d = dt.datetime.strptime(v, fmt)
        except ValueError:
            continue
        start = (d - dt.datetime(1970, 1, 1)) // dt.timedelta(seconds=1) - tz
        days = {"y": 365 + calendar.isleap(d.year), "m": calendar.monthrange(d.year, d.month)[1], "d": 1}
        return start + (days[unit] * 86400 if unit in days else 60) - 1 if end else start
    raise usage(f"cannot parse date {s!r}; use YYYY-MM-DD, YYYY-MM, YYYY, 'YYYY-MM-DD HH:MM' or 3d/12h/30m/2w")


def fmt_ts(ts, tz, fmt="%Y-%m-%d %H:%M"):
    if ts is None or ts <= 0:
        return "?"
    try:        # not fromtimestamp: Windows' gmtime ends at year 3000
        return (dt.datetime(1970, 1, 1) + dt.timedelta(seconds=ts + tz)).strftime(fmt)
    except OverflowError:
        return "?"


def day_span(first, last, tz):
    return {"first": fmt_ts(first, tz, "%Y-%m-%d") if first else "", "last": fmt_ts(last, tz, "%Y-%m-%d") if last else ""}


# ------------------------------------------------------------------------------------------------ text

def clean(s):
    """A str SQLite can store (a lone surrogate from a JSON \\ud800 escape becomes U+FFFD)."""
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def text_of(v):
    """clean(v), or '' for anything that is not a str."""
    return clean(v) if isinstance(v, str) else ""


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_record(rec, origin):
    """Whether a fold can read rec as a ledger record of this origin: its op, and a rev SQLite can store."""
    return isinstance(rec, dict) and rec.get("origin") == origin and rec.get("op") in ledger.OPS \
        and is_int(rec.get("rev")) and 0 < rec["rev"] < I63


def flat(text):
    return " ".join((text or "").split())


def clip(text, width):
    """Cut to at most width terminal cells (a wide character takes two), with an ellipsis when cut."""
    wide = [2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text]
    if sum(wide) <= width:
        return text
    keep = used = 0
    for w in wide:
        if used + w > max(1, width - 1):
            break
        keep, used = keep + 1, used + w
    return text[:keep].rstrip() + "…"


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


def like(col, value):
    return f"{col} LIKE ? ESCAPE '\\'", [tx.like_pattern(value)]


def like_any(where, params, col, values, alt="", arg=str):
    """AND to where/params: any of values a substring of col, or with alt (an "<id col>=?") arg(value) exactly."""
    ors = []
    for value in values:
        sql, ps = like(col, value)
        ors.append(f"({sql} OR {alt})" if alt else sql)
        params += ps + [arg(value)] if alt else ps
    if ors:
        where.append("(" + " OR ".join(ors) + ")")


# ------------------------------------------------------------------------------------------------ arguments

def parser(prog, **kw):
    """argparse that raises a usage failure instead of exiting (the caller owns the exit code)."""
    p = argparse.ArgumentParser(prog=prog, formatter_class=argparse.RawDescriptionHelpFormatter, **kw)

    def error(message):
        # argparse reads a query that starts with '-' as an option (a mistyped --option keeps its plain message)
        if (message.startswith("unrecognized arguments:")
                and any(w.startswith("-") and not w.startswith("--") for w in message.split(":", 1)[1].split())) \
                or message.startswith("argument -q/--query: expected one argument"):
            message += "; a query that starts with '-' is read as an option: put a positive term first, quote the " \
                       "term ('\"-word\"') to search for the text itself, or pass the query after -- or as -q=QUERY"
        raise usage(message)
    p.error = error
    return p


def search_parser(app):
    """`search <name>`'s arguments: the shared ones, --in and --list (an app that lists), the app's own, then the
    cursors."""
    p = parser("manage.py search " + app["name"], description=app["doc"], epilog=EPILOG)
    add = p.add_argument
    add("--config", help="config file, only data_root is read (manage.py passes the app's own)")
    add("--data", help=argparse.SUPPRESS)       # the viewer's: the data parent when it shows another folder
    add("query", nargs="?", default=None, metavar="QUERY",
        help="search terms: words AND-ed, \"exact phrase\", a OR b, -exclude, prefix*")
    add("-q", "--query", dest="query_opt", default=None, metavar="QUERY", help="the query as an option")
    add("--sender", help=app["sender_help"])
    add("--since", metavar="DATE", help="YYYY-MM-DD, YYYY-MM, YYYY, 'YYYY-MM-DD HH:MM' or 3d/12h")
    add("--until", metavar="DATE", help="inclusive: 2024-10 ends with the last second of October")
    add("--tz", default="+09:00",
        help="fixed UTC offset for dates, months and display (default +09:00); one with a minus: --tz=-05:00")
    add("--mode", choices=("hits", "count", "timeline", *app["groups"]), default="hits",
        help="hits: the matching messages (default); count: their number; timeline: their number per month; "
             "senders, places (the rooms, channels, labels, pages or projects) and any other: their number "
             "per group (a row each with its first and last date, most first)")
    add("--context", type=int, default=0, metavar="N", help="N messages before and after each hit")
    add("--limit", type=int, default=LIMIT, help=f"rows (default {LIMIT}); timeline: newest N months")
    add("--width", type=int, default=WIDTH, help=f"snippet width in characters (default {WIDTH})")
    add("--sort", choices=("rank", "newest", "oldest"), default="rank",
        help="order of a query's hits: best match first (default), or by date")
    add("--fields", metavar="A,B",
        help="keep only these keys of each row (and of its context rows), e.g. date,room,text; all: every "
             "key and the whole envelope (default: the keys a row is read by, empty values left out)")
    add("--dedup", action="store_true",
        help="fold the rows whose text is the same (the same notice posted in several places) into the "
             "first of them, which lists the others in also")
    add("--max-text", type=int, default=MAX_TEXT, metavar="N",
        help="cut a row's text, tools and recipients at N characters, marking the row cut: true "
             f"(default {MAX_TEXT}; 0 = whole texts)")
    add("--include-deleted", action="store_true", help="also show deleted messages (hidden by default)")
    output_options(p)
    add("--json", action="store_true", help="a failure is one object on stdout too (the result always is one)")
    add("--literal", action="store_true",
        help="match the terms as typed: no Korean particle/ending stripping, no verb forms, no relaxing "
             "a query that matched nothing")
    add("--in", dest="places", action="append", default=[], metavar="NAME",
        help="only the rooms, channels, labels, pages or projects whose name holds this, or the one "
             "with this exact id (repeat for several)")
    if app["list"]:
        add("--list", action="store_true",
            help="the rooms, channels, pages or sessions by message count, most first (with --in: the matching ones)")
    for flag, kw in app["arguments"]:
        add(flag, **kw)
    add("--before", metavar="CURSOR", help="browse: the page older than this cursor (a cursor is printed with each page)")
    add("--after", metavar="CURSOR", help="browse: the page newer than this cursor")
    return p


EPILOG = """output (--json): one object -- "rows" the hits or group rows (cut at --limit), "total" all matches,
"notes" remarks (strings), "index" {seq, ledger_seq, stale}, "normalized_query" the rewritten query, "relaxed" true
when a zero-hit search retried its terms OR-ed; on a non-zero exit code {"error", "message", "rc"}.
Without --fields the object is compact: a hit row holds the keys to read it by (date, place, sender, text, the id
that --thread / --session / --page-text takes), a key whose value is empty or false is left out of the row and of
the envelope (no "deleted": not deleted; no "relaxed": false; no "notes": none), a row does not repeat the channel,
page or session the envelope names (nor a context row its hit's), and "snippet" comes only where a query matched in a
text longer than --width. --fields all prints every key (the other ids, cursors, ts_ms, flags) and the whole envelope.
--format lines prints the rows as text, one line per row, instead of the object."""


def output_options(parser):
    parser.add_argument("--format", choices=("json", "lines", "skim"), default="json",
                        help="lines: date | place | sender | snippet. skim: numbered date, app and short snippet "
                             f"({SKIM_WIDTH} characters plus marks). Use --limit 5 for a first look")
    parser.add_argument("--pick", type=row_numbers, metavar="N[,N...]",
                        help="keep numbered results from the same query, filters, sort and limit (1-based)")


def row_numbers(value):
    parts = value.split(",")
    if not all(n.isdecimal() and 0 < int(n) <= MAX_ROWS for n in parts):
        raise argparse.ArgumentTypeError("expected positive row numbers, e.g. 1,3")
    return {int(n) for n in parts}


def pick_rows(rows, numbers, notes):
    if not numbers:
        return rows
    if max(numbers) > len(rows):
        notes.append(f"--pick exceeded the {len(rows)} available rows; check --limit")
    return [r for i, r in enumerate(rows, 1) if i in numbers]


MAX_ROWS = 10 ** 9          # SQLite binds an int64: a larger number is a usage error, not an OverflowError


def check_numbers(a):
    if a.limit < 0 or (a.limit == 0 and a.mode != "timeline"):
        raise usage("--limit must be at least 1 (0 = no limit is allowed with --mode timeline only)")
    if a.context < 0:
        raise usage("--context must not be negative")
    if max(a.limit, a.context) > MAX_ROWS:
        raise usage(f"--limit and --context must be at most {MAX_ROWS}")
    if a.width < 20:
        raise usage("--width must be at least 20")
    if a.max_text < 0:
        raise usage("--max-text must not be negative (0 = whole texts)")


I63 = 2 ** 63


def cursor_parts(value, flag, form, n, ints, valid=lambda rest: True, range_text=None):
    """A --before/--after cursor cut at '.' into n parts (the last keeps further dots): the first ints as ints of at
    most 19 digits after an optional '-', the rest as they are and accepted by valid."""
    parts = (value or "").split(".", n - 1)
    digits = [p.removeprefix("-") for p in parts[:ints]]
    if len(parts) != n or not all(len(p) <= 19 and p.isascii() and p.isdecimal() for p in digits) \
            or not valid(parts[ints:]):
        raise usage(f"{flag}: expected {form}")
    if any(not -I63 <= int(p) < I63 for p in parts[:ints]):
        raise usage(f"{flag}: {range_text or 'expected ' + form}")
    return tuple(int(p) for p in parts[:ints]) + tuple(parts[ints:])


# ------------------------------------------------------------------------------------------------ queries

def compile_query(query, literal=False):
    """(q, exact, normalized, made): the query to run, the query as typed when normalization changed it, the
    normalized query string, and the terms the rewrite made, {term: the typed one}. The typed query is compiled first,
    so its errors are the ones reported; a rewrite the compiler refuses is retried without the added alternatives."""
    try:
        typed = tx.build_fts_query(query)
    except tx.QueryError as e:
        raise usage(f"bad query: {e}") from None
    if literal:
        return typed, None, None, {}
    canonical = normalize.canonical(query)
    for expand in (True, False):
        made = {}           # the terms the rewrite made keep bridging a space, as the typed ones they came from do
        nq = normalize.rewrite(query, expand, made)
        if nq == canonical:
            break
        try:
            return tx.build_fts_query(nq, made), typed, nq, made
        except tx.QueryError:
            continue
    return typed, None, None, {}


def loosen(query, literal, made):
    """(q, query string, [a Query per typed term]) with the terms OR-ed, for a hits search that matched nothing; None
    when there is none."""
    loose = None if literal else normalize.relax(query)
    if loose:
        try:
            return (tx.build_fts_query(loose, made), loose,
                    [tx.build_fts_query(t, made) for t in normalize.typed_terms(loose, made)])
        except tx.QueryError:
            pass
    return None


def filters(app, a, tz):
    """{where, params, since, until, selector}: --since/--until, the hidden deleted rows, then the app's own."""
    where, params, (col, scale) = [], [], app["when"]
    since = parse_when(a.since, tz) if a.since else None
    until = parse_when(a.until, tz, end=True) if a.until else None
    if since is not None or until is not None:
        where.append(f"t.{col} > 0")
    if since is not None:
        where.append(f"t.{col} >= ?")
        params.append(since * scale)
    if until is not None:                   # its last unit: --until is inclusive
        where.append(f"t.{col} <= ?")
        params.append(until * scale + scale - 1)
    if not a.include_deleted:
        where.append(app["deleted_sql"])
    own = app["filters"](a, where, params)
    return {"where": where, "params": params, "since": since, "until": until,
            "selector": bool(a.sender or since is not None or until is not None or own)}


def summary(a, flt):
    """The filters every app echoes in the envelope."""
    return {"sender": a.sender, "since": flt["since"], "until": flt["until"], "include_deleted": bool(a.include_deleted)}


def body(app, q, flt, extra_where=(), extra_params=()):
    """(FROM ... WHERE ..., params) of the rows matching q (None: every row) and the filters."""
    if q is not None:
        frm, where, params = tx.sql_parts(q, app["query_table"], app["table"] + "_fts", text_col=app["text_col"])
    else:
        frm, where, params = f"{app['query_table']} t", [], []
    where = [*where, *flt["where"], *extra_where]
    return f"FROM {frm} WHERE " + (" AND ".join(where) or "1"), [*params, *flt["params"], *extra_params]


def short_cap(con, app, q):
    """FTS5's rank for a row of average length that holds each phrase of q once: bm25's length and frequency parts
    cancel out there, which leaves the sum of the phrases' idf."""
    fts, rows = app["table"] + "_fts", con.execute(f"SELECT coalesce(max(id), 0) FROM {app['table']}").fetchone()[0]
    held = [con.execute(f"SELECT count(*) FROM {fts} WHERE {fts} MATCH ?", (phrase,)).fetchone()[0]
            for phrase in re.findall(r'"[^"]+"\*?', q.fts) if tx.BRIDGED not in phrase]    # bm25 counts it without its NOT
    return -sum(max(math.log((rows - n + 0.5) / (n + 0.5)), 1e-6) for n in held)


def ranked(con, app, q, flt, n, sort="rank", terms=()):
    """The ids of the best n rows matching q (by how many of terms, a Query each, a row matches; then rank, then
    recency; or by date). Matches whose text still needs a check (a literal term) are sorted first and checked in
    that order until n pass: the check reads a row's whole text, so checking every match before the sort costs seconds
    on long texts."""
    cols, fts, op = app["sort_cols"], app["table"] + "_fts", []
    if sort != "rank":
        order = ", ".join(f"t.{c}" + (" DESC" if sort == "newest" else "") for c in cols)
    else:
        rank = [f"{fts}.rank"] if q.fts else []
        if rank and app["cap_short"] and " OR " not in q.fts:
            rank, op = [f"max({fts}.rank, ?)"], [short_cap(con, app, q)]
        order = ", ".join(rank + [f"t.{c} DESC" for c in cols])
        if terms:
            held = [body(app, term, {"where": [], "params": []}) for term in terms]
            order = " + ".join(f"(t.id IN (SELECT t.id {sql}))" for sql, _ in held) + " DESC, " + order
            op = [p for _, ps in held for p in ps] + op
    if q.fts and (q.verify or q.weak or q.alt or q.exclude):
        inner, ip = body(app, q._replace(verify=[], weak=[], alt=(), exclude=[]), flt)
        _frm, checks, cp = tx.sql_parts(q._replace(fts="", exclude_fts=""), app["query_table"], fts,
                                        text_col=app["text_col"])
        # LIMIT -1 keeps SQLite from flattening the subquery, CROSS JOIN from reordering it: its order is kept
        sql = (f"SELECT t.id FROM (SELECT t.id AS id {inner} ORDER BY {order} LIMIT -1) o "
               f"CROSS JOIN {app['query_table']} t ON t.id = o.id WHERE {' AND '.join(checks)} LIMIT ?")
        return [r[0] for r in con.execute(sql, ip + op + cp + [n])]
    sql, params = body(app, q, flt)
    return [r[0] for r in con.execute(f"SELECT t.id {sql} ORDER BY {order} LIMIT ?", params + op + [n])]


def rows_by_id(con, app, ids):
    got = {}
    for i in range(0, len(ids), 500):           # below SQLite's bound-parameter limit
        part = ids[i:i + 500]
        got.update((r["id"], r) for r in con.execute(
            f"SELECT t.* FROM {app['query_table']} t WHERE t.id IN ({','.join('?' * len(part))})", part))
    return [got[i] for i in ids if i in got]


def containers(con, app):
    """The containers of the index, which collect renders."""
    return [r[0] for r in con.execute(f"SELECT DISTINCT {app['container']} FROM {app['query_table']}")]


def neighbours(con, app, r, n, hide):
    """The n rows before r in its context column by the sort key, r, then the n after (hide: " AND ..." on t)."""
    cols, marks = ", ".join(app["sort_cols"]), ", ".join("?" for _ in app["sort_cols"])
    near = (f"SELECT t.* FROM {app['query_table']} t WHERE t.{app['context_col']}=? AND ({cols}) %s ({marks}){hide} "
            f"ORDER BY %s LIMIT ?")
    args = [r[app["context_col"]], *(r[c] for c in app["sort_cols"]), n]
    before = con.execute(near % ("<", ", ".join(f"t.{c} DESC" for c in app["sort_cols"])), args).fetchall()
    after = con.execute(near % (">", ", ".join(f"t.{c}" for c in app["sort_cols"])), args).fetchall()
    return [*reversed(before), r, *after]


def hits(con, app, a, q, flt, tz, exact=None, terms=()):
    """The best --limit rows matching q (with --dedup DEDUP_READ times as many, which search() folds and cuts); with
    exact (the query as typed, whose rows are a subset of q's), the rows matching it come first; terms: ranked()'s."""
    sql, params = body(app, q, flt)
    total = con.execute(f"SELECT count(*) {sql}", params).fetchone()[0]
    limit = a.limit * DEDUP_READ if a.dedup else a.limit
    if exact is None or a.sort != "rank":
        ids = ranked(con, app, q, flt, limit, a.sort, terms)
    else:
        first = ranked(con, app, exact, flt, limit)
        seen = set(first)
        ids = (first + [i for i in ranked(con, app, q, flt, limit + len(first)) if i not in seen])[:limit]
    out = []
    for r in rows_by_id(con, app, ids):
        h = app["hit"](r, tz, q.marks, a.width)
        if a.context:
            h["context"] = [{**app["context_row"](c, a, tz), "hit": c["id"] == r["id"]}
                            for c in app["neighbours"](con, r, a.context, a)]
        out.append(h)
    return {"mode": "hits", "total": total, "rows": out}


def browse(con, app, a, q, flt, cursor, tz):
    """A page of rows by date: the newest, or the one before/after a cursor."""
    sql, params = body(app, q, flt)
    total = con.execute(f"SELECT count(*) {sql}", params).fetchone()[0]
    cols = app["sort_cols"]
    extra, xp, desc = [], [], True
    if cursor:
        direction, *xp = cursor
        desc = direction == "before"
        extra = [f"({', '.join(f't.{c}' for c in cols)}) {'<' if desc else '>'} ({', '.join('?' for _ in cols)})"]
    sql, params = body(app, q, flt, extra, xp)
    order = ", ".join(f"t.{c} {'DESC' if desc else 'ASC'}" for c in cols)
    rows = con.execute(f"SELECT t.* {sql} ORDER BY {order} LIMIT ?", params + [a.limit + 1]).fetchall()
    more = len(rows) > a.limit
    rows = rows[:a.limit][::-1] if desc else rows[:a.limit]
    out = [app["hit"](r, tz, q.marks if q else [], a.width) for r in rows]
    page = {"before": out[0]["cursor"] if out else None, "after": out[-1]["cursor"] if out else None,
            "more_older": more if desc else None, "more_newer": more if not desc else None}
    return {"mode": "browse", "total": total, "rows": out, "page": page}


def clip_buckets(rows, limit):
    """The newest limit rows of an ascending series (limit 0: all) -> (kept, how many older ones were dropped)."""
    cut = len(rows) - limit if 0 < limit < len(rows) else 0
    return rows[cut:], cut


def aggregate(con, app, a, q, flt, tz):
    """--mode count, timeline (per month) or a group mode (per group, most first)."""
    sql, params = body(app, q, flt)
    if a.mode == "count":
        return {"mode": "count", "total": con.execute(f"SELECT count(*) {sql}", params).fetchone()[0], "rows": []}
    if a.mode == "timeline":    # one pass: rows without a date fall in the NULL bucket, counted in the total only
        rows = con.execute(f"SELECT CASE WHEN t.ts > 0 THEN strftime('%Y-%m', t.ts + {tz}, 'unixepoch') END AS bucket, "
                           f"count(*) AS n {sql} GROUP BY bucket ORDER BY bucket", params).fetchall()
        kept, cut = clip_buckets([{"bucket": r["bucket"], "n": r["n"]} for r in rows if r["bucket"] is not None],
                                 a.limit)
        return {"mode": "timeline", "total": sum(r["n"] for r in rows), "rows": kept, "omitted_buckets": cut}
    g = app["groups"][a.mode]
    if "aggregate" in g:
        return g["aggregate"](con, a, sql, params, tz)
    # the total is the sum over every group (the window runs before LIMIT): one pass over the matches
    rows = con.execute(f"SELECT {g['col']} AS gid, count(*) AS n, MIN(CASE WHEN t.ts > 0 THEN t.ts END) AS f, "
                       f"MAX(CASE WHEN t.ts > 0 THEN t.ts END) AS l, sum(count(*)) OVER () AS total {sql} "
                       f"GROUP BY {g['col']} ORDER BY n DESC, gid LIMIT ?", params + [a.limit]).fetchall()
    out = []
    for r in rows:
        extra = g.get("extra", ())
        found = con.execute(f"SELECT {', '.join([g['label'], *(c for _, c in extra)])} FROM {g['table']} "
                            f"WHERE {g['key']}=?", (r["gid"],)).fetchone() if g.get("table") else None
        label = (found[0] if found else None) or g.get("untitled") or r["gid"] or g.get("fallback", r["gid"])
        out.append({g["key"]: r["gid"], "label": label, **{k: found[c] if found else "" for k, c in extra},
                    "n": r["n"], **day_span(r["f"], r["l"], tz)})
    return {"mode": a.mode, "total": rows[0]["total"] if rows else 0, "rows": out}


def unit_note(a, query, flag, attrs):
    """The note of a whole-unit retrieval (flag) given a query or a selection it does not apply: a shared one, a
    --mode other than hits, or one of the app's own attrs."""
    if query or a.mode != "hits" or any(getattr(a, x) for x in ("sender", "since", "until", "before", "after", *attrs)):
        note(f"query and selection filters are not applied to {flag}")


# ------------------------------------------------------------------------------------------------ search

def search(app, argv):
    """`manage.py search <name> --config CFG [QUERY] [options]`: prints the envelope (or --format lines)."""
    a = search_parser(app).parse_args(argv)
    root = load_data_root(a.config, a.data)
    tz = parse_tz(a.tz)
    check_numbers(a)
    if a.format == "skim":
        a.width = min(a.width, SKIM_WIDTH)
    if a.query is not None and a.query_opt is not None:
        raise usage("give the query once: either QUERY or -q")
    query = a.query if a.query is not None else a.query_opt
    query = query if query is not None and query.strip() else None
    if a.before and a.after:
        raise usage("give --before or --after, not both")
    app["check"](a)
    unit = app["unit"] is not None and getattr(a, app["unit"]) is not None
    cursor = None
    if not unit and (a.before or a.after):
        flag = "--before" if a.before else "--after"
        cursor = (flag[2:],) + app["cursor"](a.before or a.after, flag)
    q = exact = normalized = None
    made, relaxed = {}, False
    if query is not None and not unit:
        q, exact, normalized, made = compile_query(query, a.literal)
    con, meta, fresh = open_search(root, app)
    try:
        if msg := stale_note(app, fresh):
            note(msg)
        flt = filters(app, a, tz)
        if unit:
            res = app["unit_rows"](con, a, query, tz)
        elif app["list"] and a.list:
            res = app["list"](con, a, tz, flt)
        else:
            if q is None and not flt["selector"]:
                raise usage(app["browse_hint"])
            if cursor and a.mode != "hits":
                raise usage(f"--before/--after page through {app['hits_noun']} (--mode hits) only")
            if q is not None and q.weak:
                note(f"{', '.join(q.weak)}: a single character cannot use the n-gram index; falling back to a "
                     f"slower substring scan")
            elif q is not None and not q.fts:
                note(("an alternative of the OR cannot" if q.alt else "no term could")
                     + " use the index, so this is a full scan")
            if a.mode == "hits" and (q is None or cursor):
                res = browse(con, app, a, q, flt, cursor, tz)
            elif a.mode == "hits":
                res = hits(con, app, a, q, flt, tz, exact)
                lo = loosen(normalized or query, a.literal, made) if not res["total"] else None
                if lo:
                    (q, normalized, terms), relaxed = lo, True
                    res = hits(con, app, a, q, flt, tz, terms=terms)
                    note("no row matched every term, so these rows match any of them"
                         + (", the ones with most terms first" if a.sort == "rank" else "") + " (relaxed)")
            else:
                res = aggregate(con, app, a, q, flt, tz)
        if not res["total"]:
            note(f"nothing matched: not proof of absence (index seq {fresh['seq']} of ledger seq "
                 f"{fresh['ledger_seq']}) -- widen the terms or drop a filter before concluding")
        folded = a.dedup and dedup(res["rows"], app["also"])    # whole texts: two that differ past --max-text differ
        if a.dedup and res["mode"] == "hits":
            del res["rows"][a.limit:]
            folded = sum(len(r.get("also", ())) for r in res["rows"])
        shown = len(res["rows"]) + folded
        res["rows"] = pick_rows(res["rows"], a.pick, NOTES)
        if a.max_text and (cut := cut_texts(res["rows"], a.max_text, app["cut"])):
            note(f"{cut} text(s) longer than --max-text {a.max_text} were cut there (cut: true); "
                 f"--max-text 0 prints them whole")
        if res["mode"] == "hits" and res["total"] > shown and not a.pick and a.format != "skim":
            note(f"{shown} of {res['total']} {LIMIT_NOTE}")
        if folded:
            note(f"{folded} row(s) with the text of an earlier row were folded into it (also)")
        if a.fields and a.fields != "all":
            keep_fields(res["rows"], {f.strip() for f in a.fields.split(",")})
        # "window" is always false (the dense search that set it is gone): the envelope keeps its keys
        env = {"source": app["name"], "mode": res["mode"], "query": query, "normalized_query": normalized,
               "relaxed": relaxed, "window": False, "filters": app["summary"](a, flt), "tz": tz_label(tz),
               **{k: v for k, v in res.items() if k != "mode"}, "updated_at": meta.get("updated_at"),
               "index": fresh, "notes": NOTES}
        if a.fields is None and a.format == "json":
            compact_rows(env["rows"], app["fields"], a.width if q is not None else 0, env, app["shared"])
            env = compact_env(env)
        print(dumps(env) if a.format == "json" else lines(env, a.width, (app["place"],), a.format == "skim", a.pick))
    finally:
        con.close()
    return 0


# ------------------------------------------------------------------------------------------------ output

DEDUP_MIN = 20          # shorter texts ("네", "확인했습니다") are separate events, not copies of a notice
DEDUP_READ = 4          # rows --dedup reads per row of --limit: a notice posted in a few places leaves no gap
MARKS = ("snippet", "cut", "hit", "root", "context", "also")    # what a mode adds to a hit row
QUIET = ("normalized_query", "relaxed", "window", "filters", "notes")   # in the envelope only when they say something


def cut_texts(rows, n, keys):
    """Cut the strings under keys of rows (and of their context rows) longer than n + 1 characters to n + "…" (one of
    n + 1 would lose a character and save none), marking the row cut: true -> how many were cut."""
    cut = 0
    for row in rows:
        for k in keys:
            if isinstance(row.get(k), str) and len(row[k]) > n + 1:
                row[k], row["cut"] = row[k][:n] + "…", True
                cut += 1
        cut += cut_texts(row["context"] if isinstance(row.get("context"), list) else (), n, keys)
    return cut


def dedup(rows, also):
    """--dedup: fold each row whose text (its whitespace and leading @mentions aside) is that of an earlier row into
    that row, which names it in "also" by the keys also -> how many were folded."""
    first, out = {}, []
    for row in rows:
        text = " ".join(str(row.get("text") or "").split())
        text = text[len(re.match(r"(?:@\S+(?: |$))*", text).group()):]
        if len(text) >= DEDUP_MIN and text in first:
            first[text].setdefault("also", []).append({k: row[k] for k in also if k in row})
            continue
        first.setdefault(text, row)
        out.append(row)
    folded = len(rows) - len(out)
    rows[:] = out
    return folded


def keep_fields(rows, fields):
    """--fields: only these keys of each row; its context rows are cut the same way, and also stays."""
    for i, row in enumerate(rows):
        rows[i] = {k: v for k, v in row.items() if k in fields or k in ("context", "also")}
        if isinstance(rows[i].get("context"), list):
            keep_fields(rows[i]["context"], fields)


def compact_rows(rows, fields, width, of, shared):
    """The JSON rows without --fields: a hit row (one with a text) keeps the app's fields and the marks a mode adds,
    minus every empty value, the shared keys that of (the envelope; for a context row, its hit) holds alike, and a
    snippet that repeats its text (a whole text of at most width characters, or any text when no query ran: width
    0). Group, list and timeline rows stay as they are."""
    for i, row in enumerate(rows):
        if "text" not in row:
            continue
        if isinstance(row.get("context"), list):
            compact_rows(row["context"], fields, width, row, shared)
        size = len(row["text"] or "") + len(row.get("tools") or "")
        repeats = size and (not width or (size <= width and not row.get("cut")))
        rows[i] = {k: v for k, v in row.items() if v and (not fields or k in fields or k in MARKS)
                   and not (k == "snippet" and repeats) and not (k in shared and of.get(k) == v)}


def compact_env(env):
    """The JSON envelope without --fields: no echo of the call (source, tz), no build time; the rewritten query, the
    flags, the filters and the notes only when they say something."""
    out = {k: v for k, v in env.items() if k not in ("source", "tz", "updated_at")}
    if "filters" in out:                # search all's envelope has none
        out["filters"] = {k: v for k, v in out["filters"].items() if v}
    return {k: v for k, v in out.items() if v or k not in QUIET}


def lines(env, width=WIDTH, place=(), skim=False, pick=None):
    """--format lines: a "#" line of totals and flags (and, for search all, one per app with its notes), the notes, the
    page, then one line per row: date | [app] | the first place key the row (a context row: else its hit) holds |
    sender or role | snippet (a group or timeline row: [app] | label | n); context rows indented under their hit, the
    hit itself marked ">". The snippet is the last column: a " | " inside it is not escaped."""
    def tags(e):
        stale = (e.get("index") or {}).get("stale")
        return "".join(f" {k}" for k in ("relaxed", "window") if e.get(k)) + (" stale" if stale else "") \
            + (f" error: {e['message']}" if e.get("error") else "")

    def line(r, of=None):               # of: the hit a context row belongs to (it may not name its app or place)
        own = r if "app" in r else of or {}
        app = [own["app"]] if "app" in own else []
        if "n" in r and "date" not in r:
            cols = [*app, r.get("label") or r.get("bucket"), r["n"]]
        else:
            where = next((x[k] for x in (r, of or {}) for k in place if x.get(k)), "")
            cols = [r.get("date"), *app, where, r.get("sender") or r.get("role"),
                    r.get("snippet") or clip(flat(r.get("text")), width)]
        return " | ".join(flat(str(c or "")) for c in cols)     # a line break in any value would split the row

    rows, apps = env.get("rows") or [], env.get("apps") or {}
    mode = env.get("mode") or next((e["mode"] for e in apps.values() if e.get("mode")), "hits")
    out = [f"# {env.get('source')} {mode} total={env.get('total')} shown={len(rows)}{tags(env)}"]
    for app, e in apps.items():
        out.append(f"# {app}" + (f" total={e['total']}" if "total" in e else "") + tags(e))
        out += [f"# note [{app}]: {n}" for n in e.get("notes") or []
                if not (skim and n.endswith(LIMIT_NOTE))]
    out += [f"# note: {n}" for n in env.get("notes") or []]
    if env.get("page"):
        out.append("# page " + json.dumps(env["page"], ensure_ascii=False))
    out = [flat(h) for h in out]        # a note, an error or an app name may hold a line break too
    numbers = sorted(pick) if pick else range(1, len(rows) + 1)
    for i, r in zip(numbers, rows):
        if skim and "n" not in r:
            text = r.get("snippet") or flat(r.get("text"))
            if not r.get("snippet") and len(text) > width:
                text = text[:width] + "…"
            day = (r.get("date") or "?").split(" ", 1)[0].replace("-", "")
            out.append(flat(f"{i} {day} {r.get('app', '')} {text}"))
        else:
            out.append((f"{i} " if skim else "") + line(r))
        out.extend(("> " if c.get("hit") else "  ") + line(c, r) for c in r.get("context") or [])
    return "\n".join(out)
