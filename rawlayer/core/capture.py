# -*- coding: utf-8 -*-
"""The capture core: "manage.py capture <app>" and the ledger half of "manage.py check <app>" for an app whose
origins.py declares ORIGINS as data, {origin name: Policy}. The ledger it appends to: rawlayer/core/ledger.py.

A run locks raw/.state/run.lock (held: "capture busy", 75), clears raw/.work, recovers a crashed commit and brings
state.sqlite up to the ledger; refuses a data root that fails the precheck (2); skips a run that would leave less than
HARD_FLOOR free ("capture skipped disk_floor=yes", 75). Then, origin by origin in ORIGINS order (--origins: some of
them): the app's fetch step when the origin is its archive, <p>_sync is on and the fetch step did not start this
capture (RAWLAYER_ARCHIVE_READY=1); one pass of the origin's reader; the diff of the pass against state. Last, one
commit of every origin's records, also when nothing changed, and the lines "capture done run= seq= put= absent=
suspect=" and per origin "  <origin> status= put= absent=". Console lines and manifests go through publicout.

The diff. A row is (kind, key, native, derived, ts_ms); its version h = canon.record_h(native, derived). A key in
denylist.json is skipped (note denied), so is a row whose value has no canonical JSON (value_bad). Then:
  versions   the origin is read whole in one stable pass (a reader that raises Unstable is read again: 3 passes,
             else the origin is unstable). Every version of a key the pass saw that its hist lacks is put once, in
             the order first seen; then the version seen last is the head, put unless the head already is that h
             under that source (the container it was seen in last, or the one its row names). A key put before and
             seen nowhere is vanished when its container read ok (the origin is suspect and commits nothing), and
             the container is gone (room_gone) when the pass has no such container. Facts of a container: kinds and
             days of the keys whose head names it, versions = how many distinct (key, h) were seen there.
  otherwise  container by container, in the order the reader lists them (all listed before any is read): a key
             whose h differs from its head's, or that has none, is put at rev + 1; a key repeated in its container,
             or recorded by an earlier container of the run, fails the container (dup_key). A container whose rows
             fail (Failed, OSError, sqlite3.Error) adds no record. Facts of a container: kinds and days of all its
             keys. Without guard, a key put under a container that read ok and missing from it is vanished: the
             origin is suspect and commits nothing.
  guard      (never with versions) a missing key is pending first, and absent when it is still missing from its
             container read completely ("clean", not "partial") at a later run; a pending key seen again is dropped.
             A run that observed less than min_obs_ratio of the keys its clean containers held, found more new
             missing keys than max(max_new_abs, max_new_frac * held), or a pending key publicout cannot print, is
             suspect: no key turns pending or absent; its puts and drops still commit.

Exit codes: 0 ok | 3 an origin suspect | 75 busy, skipped, or an origin (without guard: or one of its containers)
not read this run, after the commit | 2 refused: config, precheck, --origins, another app's ledger | 1 error:
"ledger corrupt", or "error <Type> [errno=N] at <file>:<line>" on stderr.

What an app declares per origin (ORIGINS = {name: Policy}: [a-z_]+, its ledger folder; processing and commit order):
  read(ctx)      the containers of one pass: dicts {sid, status, asof, rows, facts, cleanup}. sid:
                 canon.source_id(relpath); status: "ok" ("clean" or "partial" with guard) when its rows are diffed,
                 else why not; asof: the source's mtime (s), each record's src_asof_s as its row is read; rows:
                 iterable of (kind, key, native, derived, ts_ms), with versions optionally + src: the sid of an
                 earlier container of the pass its record names instead (a copy keeps the source it was first
                 seen in); facts: more manifest facts (tables, wal) [none];
                 cleanup(): run after its rows [none]. A reader may set status, asof and facts while its rows are
                 read. ctx: cfg, inputs (InputSet), state (state.sqlite: read only), work_dir (raw/.work/<run>),
                 notes (the origin's Counter of note words), scratch (a dict the run's origins share). A read that
                 raises OSError or ValueError (without versions: any Exception, printed "origin error <origin>")
                 leaves the origin error (read_error), nothing of it committed.
  kinds          the record kinds it writes
  day_kinds      kinds counted per KST day in the facts [none]
  versions       read whole, every version kept (above) [False]
  guard          Guard(min_obs_ratio, max_new_abs, max_new_frac): pending and absent behind the guard [None]
  fail           the statuses a failed container may keep (Failed(status, note)); other failures take the first
                 [("error",)]
  tables         ((name, DDL, put(cursor, record)), ...): state.sqlite tables every committed put goes through,
                 replay too [none]
  peak(inputs)   bytes a run may add to the data volume beyond the core's 1 GiB [0]"""
import hashlib
import importlib
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
import types
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path
from typing import Callable, NamedTuple

from .. import registry
from ..capture import canon, fsio, paths, publicout
from ..capture.config import Config, ConfigError, InputSet
from ..capture.publicout import lit
from . import ledger

ATTEMPTS, RETRY_SLEEP = 3, 0.5
HARD_FLOOR = 10 * 1024 ** 3                         # free bytes a run must leave on the data volume
BLOCKING = ("error", "unstable", "skipped")        # origin statuses of an origin not read this run
EXIT_OK, EXIT_ERR, EXIT_CFG, EXIT_SUSPECT, EXIT_BUSY = 0, 1, 2, 3, 75
HEAD = "SELECT rev, op, h, src, kind, pending FROM heads WHERE origin=? AND key=?"
# INDEXED BY: without statistics SQLite plans a scan of the primary key's (origin=?) range for this, every time
UNDER = "SELECT key, rev, op, h, src, kind, pending FROM heads INDEXED BY heads_src WHERE origin=? AND src=?"


class Guard(NamedTuple):
    min_obs_ratio: float = 0.9
    max_new_abs: int = 50
    max_new_frac: float = 0.01


class Policy(NamedTuple):
    read: Callable
    kinds: tuple
    day_kinds: tuple = ()
    versions: bool = False
    guard: Guard = None
    fail: tuple = ("error",)
    tables: tuple = ()
    peak: Callable = None


class Failed(Exception):
    """A reader gives up on its container while its rows are read: Failed(status, note)."""

    def __init__(self, status, note):
        super().__init__(note)
        self.status, self.note = status, note


class Unstable(Exception):
    """The source moved under a pass of an origin with versions: the pass is read again."""


class Busy(Exception):
    """Another process holds run.lock."""


# ---------------------------------------------------------------- what a policy implies

def read_ok(pol):
    """The container statuses whose rows are diffed; the first means read completely."""
    return ("clean", "partial") if pol.guard else ("ok",)


def statuses(pol):
    """The statuses its manifests may hold beyond the core's."""
    return tuple(s for s in dict.fromkeys(read_ok(pol) + tuple(pol.fail)) if s not in registry.CORE_STATUSES)


def tables(pol):
    """[(name, DDL)] of its state.sqlite tables."""
    return ([ledger.HIST] if pol.versions else []) + [(t, ddl) for t, ddl, _put in pol.tables]


def contract(pol):
    """Why a policy breaks the core's contract, or None."""
    if not isinstance(pol, Policy) or not callable(pol.read) or not pol.kinds:
        return "a Policy with read and kinds"
    if not set(pol.day_kinds) <= set(pol.kinds):
        return "day_kinds outside kinds"
    if pol.versions and pol.guard is not None:
        return "a guard with versions"
    if not pol.fail or not all(isinstance(t, tuple) and len(t) == 3 and callable(t[2]) for t in pol.tables):
        return "fail or tables"
    return None


def failed(pol, status):
    return status if status in pol.fail else pol.fail[0]


def stable(path, read):
    """The containers of read(data), data being the bytes of the file at path; Unstable when they changed by the end."""
    before = fsio.read_shared(path)
    yield from read(before)
    if fsio.read_shared(path) != before:
        raise Unstable()


def size(root, *patterns):
    """Bytes of the files below root that match the glob patterns (a peak)."""
    return sum(p.stat().st_size for pattern in patterns for p in Path(root).glob(pattern) if p.is_file())


# ---------------------------------------------------------------- the diff

def record(base, origin, key, rev, h, sid, kind, native, derived, ts_ms, asof):
    return key, rev, canon.canon({**base, "kind": kind, "origin": origin, "key": key, "rev": rev, "op": "put",
                                  "src": sid, "src_asof_s": asof, "ts_ms": ts_ms, "native": native,
                                  "derived": derived, "h": h})


def facts(status, extra, rows, days=None, versions=0, always=False):
    """A container's manifest facts: status, its reader's facts, kinds {kind: {n, digest}} of its (kind, key, h)
    rows (always: also when there is none), days {KST day: n} and versions."""
    f = {"status": status, **(extra or {})}
    kinds = defaultdict(list)
    for kind, key, h in rows:
        kinds[kind].append(key + "\t" + h)
    if kinds or always:
        f["kinds"] = {k: {"n": len(v), "digest": canon.facts_digest(v)} for k, v in sorted(kinds.items())}
    if days:
        f["days"] = dict(sorted(days.items()))
    if versions:
        f["versions"] = versions
    return f


def gather(con, origin, pol, found, notes, denied):
    """One pass of an origin with versions. A row is hashed as it is read; its body is kept only when its key
    changed earlier in the pass, the row names another container or it is not the head as it stands (h, container,
    kind), so memory follows what changed. -> containers {sid: (status, facts)}, seen {key: KST day of its last
    row, or None}, vers {key: {h: (first sighting, source, body)}} of the changed keys, last {key: h of its last
    row}, versions {sid: distinct (key, h)}."""
    p = {"containers": {}, "seen": {}, "vers": {}, "last": {}, "versions": Counter()}
    seen, vers, last, nver, pairs, i = p["seen"], p["vers"], p["last"], p["versions"], {}, 0
    has_heads = con.execute("SELECT 1 FROM heads WHERE origin=? LIMIT 1", (origin,)).fetchone() is not None
    for c in found:
        sid, local = c["sid"], None
        for kind, key, native, derived, ts_ms, *named in (c.get("rows") or ()) if c["status"] == "ok" else ():
            src = named[0] if named else sid
            if (origin, key) in denied:
                notes["denied"] += 1
                continue
            try:
                h = canon.record_h(native, derived)
            except (ValueError, TypeError):
                notes["value_bad"] += 1
                continue
            i += 1
            first = key not in seen
            seen[key] = canon.kst_day(ts_ms) if kind in pol.day_kinds else None
            vs = vers.get(key)
            if vs is None:
                if local is None:       # the heads under this container, read once it has a row to look up
                    local = {k: tuple(v) for k, *v in con.execute(UNDER, (origin, sid))}
                hd = local.get(key)
                if hd is None and has_heads:
                    hd = con.execute(HEAD, (origin, key)).fetchone()
                if hd is not None and src == sid and hd[1:5] == ("put", h, sid, kind):
                    nver[sid] += first              # the head as it stands; seen before only here, as it is
                    continue
                vs = vers[key] = {}
                pairs[key] = set() if first else {(hd[3], hd[2])}     # its earlier rows were the head
            if (sid, h) not in pairs[key]:
                pairs[key].add((sid, h))
                nver[sid] += 1
            vs[h] = (vs[h][0] if h in vs else i, src, (kind, native, derived, ts_ms, c["asof"]))
            last[key] = h
        if c.get("cleanup"):
            c["cleanup"]()
        p["containers"][sid] = (c["status"], c.get("facts"))
    return p


def diff_versions(con, origin, pol, p, notes, denied, base, sp):
    """The pass against state -> (status, container facts); its records go to sp unless the origin is suspect."""
    vanished, gone = 0, set()
    for key, src in con.execute("SELECT key, src FROM heads WHERE origin=? AND op='put'", (origin,)):
        if key in p["seen"] or (origin, key) in denied:
            continue
        st = p["containers"].get(src)
        if st is None:
            gone.add(src)
        elif st[0] == "ok":
            vanished += 1
    notes["vanished"] += vanished
    notes["room_gone"] += len(gone)
    seen, vers, last = p["seen"], p["vers"], p["last"]
    if not vanished:
        in_hist = "SELECT 1 FROM hist WHERE origin=? AND key=? AND h=?"
        for key in sorted(vers):
            vs, top, lines = vers[key], last[key], []
            rev, op, cur_h, cur_src = (con.execute(HEAD, (origin, key)).fetchone() or (0, None, None, None))[:4]
            for h, (_i, sid, ob) in sorted(((h, v) for h, v in vs.items() if h != top), key=lambda t: t[1][0]):
                if con.execute(in_hist, (origin, key, h)).fetchone() is None:
                    rev, op, cur_h, cur_src = rev + 1, "put", h, sid
                    lines.append(record(base, origin, key, rev, h, sid, *ob))
            _i, sid, ob = vs[top]
            if op != "put" or cur_h != top or cur_src != sid:
                lines.append(record(base, origin, key, rev + 1, top, sid, *ob))
            ledger.spill_add(sp, lines)
    # facts: a key last seen as its head stands is read back from heads, container by container
    reps = defaultdict(list)
    for key, vs in vers.items():
        _i, sid, ob = vs[last[key]]
        reps[sid].append((ob[0], key, last[key]))

    def one(sid, rows):
        status, extra = p["containers"][sid]
        days = Counter(seen[key] for kind, key, _h in rows if kind in pol.day_kinds)
        return facts(status, extra, rows, days, p["versions"][sid])
    out = {}
    q = "SELECT src, kind, key, h FROM heads WHERE origin=? AND op='put' ORDER BY src"
    for src, group in groupby(con.execute(q, (origin,)), key=lambda r: r[0]):
        if src in p["containers"]:
            out[src] = one(src, [(k, key, h) for _s, k, key, h in group if key in seen and key not in vers]
                           + reps.pop(src, []))
    for sid in p["containers"]:
        if sid not in out:
            out[sid] = one(sid, reps.pop(sid, []))
    return ("suspect" if vanished else "ok"), {sid: out[sid] for sid in sorted(out)}


def per_container(con, origin, pol, found, notes, denied, base, sp):
    """The containers of an origin without versions against state, one by one -> (status, container facts, put,
    absent, pending add, pending drop); its records go to sp unless the origin is suspect without guard."""
    has_heads = con.execute("SELECT 1 FROM heads WHERE origin=? LIMIT 1", (origin,)).fetchone() is not None
    out, recorded, put = {}, set(), 0
    vanished = held = observed = 0
    absent, pending, drops = [], [], []
    for c in found:
        sid = c["sid"]
        if c["status"] not in read_ok(pol) or c.get("rows") is None:
            out[sid] = facts(c["status"], c.get("facts"), ())
            continue
        heads = {k: tuple(v) for k, *v in con.execute(UNDER, (origin, sid))}
        lines, keys, seen, counted, again, rows, days = [], [], set(), set(), [], [], Counter()
        try:
            for kind, key, native, derived, ts_ms in c["rows"]:
                if key in seen:
                    raise Failed("error", "dup_key")
                seen.add(key)
                if (origin, key) in denied:
                    notes["denied"] += 1
                    continue
                try:
                    h = canon.record_h(native, derived)
                except (ValueError, TypeError):
                    notes["value_bad"] += 1
                    seen.discard(key)
                    continue
                rows.append((kind, key, h))
                counted.add(key)
                if kind in pol.day_kinds:
                    days[canon.kst_day(ts_ms)] += 1
                hd = heads.get(key)
                if hd is None and has_heads:
                    hd = con.execute(HEAD, (origin, key)).fetchone()     # seen before under another container
                if hd is None or hd[1] != "put" or hd[2] != h:
                    if key in recorded:         # an earlier container recorded it at the same rev this run
                        raise Failed("error", "dup_key")
                    lines.append(record(base, origin, key, (hd[0] if hd else 0) + 1, h, sid, kind, native, derived,
                                        ts_ms, c["asof"]))
                    keys.append(key)
                if hd is not None and hd[5]:
                    again.append(key)
        except Failed as e:
            out[sid] = facts(failed(pol, e.status), c.get("facts"), ())
            notes[e.note] += 1
            continue
        except (sqlite3.Error, OSError):
            out[sid] = facts(failed(pol, "error"), c.get("facts"), ())
            notes["read_error"] += 1
            continue
        finally:
            if c.get("cleanup"):
                try:
                    c["cleanup"]()
                except Exception:  # noqa: BLE001 -- the container's outcome stands
                    pass
        ledger.spill_add(sp, lines)
        put += len(lines)
        recorded.update(keys)
        live = {k: hd for k, hd in heads.items() if hd[1] == "put" and (origin, k) not in denied}
        missing = [(k, hd) for k, hd in live.items() if k not in counted]
        if pol.guard is None:
            vanished += len(missing)
            notes["vanished"] += len(missing)
        elif c["status"] == read_ok(pol)[0]:         # a partial container leaves its pending keys as they are
            drops += again
            held += len(live)
            observed += len(counted)
            for k, hd in missing:
                if hd[5]:
                    absent.append((k, hd, c["asof"]))
                else:
                    pending.append(k)
        out[sid] = facts(c["status"], c.get("facts"), rows, days, always=True)
    if pol.guard is None:
        if vanished:
            ledger.spill_drop(sp)
            return "suspect", out, 0, 0, [], []
        return "ok", out, put, 0, [], []
    g = pol.guard
    # a key another container recorded this run moved there: neither pending nor absent here
    absent = [a for a in absent if a[0] not in recorded]
    pending = [k for k in pending if k not in recorded]
    new = len(pending) + len(absent)
    had = con.execute("SELECT 1 FROM heads WHERE origin=? AND op='put' LIMIT 1", (origin,)).fetchone() is not None
    # nothing observed trips even with nothing held, unless there is nothing to guard: no container and no put
    tripped = (observed == 0 and (held > 0 or had or bool(out))) or \
        (held > 0 and (observed < g.min_obs_ratio * held or new > max(g.max_new_abs, g.max_new_frac * held)))
    unprintable = sum(1 for k in pending if not publicout.ok_str(k))
    drops = sorted(set(drops))
    if tripped or unprintable:          # no pending and no absent this run; its puts and drops still commit
        notes["shrink_guard"] += int(tripped)
        notes["key_unprintable"] += unprintable
        return "suspect", out, put, 0, [], drops
    ledger.spill_add(sp, [(k, hd[0] + 1, canon.canon({
        **base, "kind": hd[4], "origin": origin, "key": k, "rev": hd[0] + 1, "op": "absent", "src": hd[3],
        "src_asof_s": asof, "ts_ms": None, "native": None, "derived": None, "h": None})) for k, hd, asof in absent])
    return "ok", out, put, len(absent), sorted(pending), drops


# ---------------------------------------------------------------- the code that runs (the manifest's impl)

_SHA = re.compile(r"^[0-9a-f]{40}$")


def work_tree(project):
    """The directory (a Path) holding .git at or above the project directory (None when there is none): a project
    may be one folder of a larger repository, or the repository itself."""
    here = Path(os.path.abspath(project))      # abspath: ".." folded without following links (resolve() would)
    for d in (here, *here.parents):
        if (d / ".git").exists():
            return d
    return None


def code_paths():
    """The project paths (git pathspecs) whose changes make the running code dirty: the framework, the apps' shared
    appkit/archive.py (their origins sync through it) and appkit/images.py (it makes records), config/ (the settings) and the selected app's folder (another
    app's change is not this ledger's code). With no app selected (the core tests' toy apps), the whole project
    directory."""
    app = registry.selected()
    if app is None:
        return ["."]
    return ["manage.py", "rawlayer", "tests/__init__.py", "tests/core", "appkit/archive.py", "appkit/images.py", "config",
            app]


def repo_info():
    """(git_head, dirty) of the code that runs; dirty looks at code_paths() of the project directory only (another
    folder of the same repository, or another app, is not this code). Under SYSTEM git refuses a repo owned by
    another user unless safe.directory names its work tree; if git still fails, HEAD is read from .git directly
    and dirty is reported as true
    (unknown is never reported as clean). --no-optional-locks: `status` must not refresh the index (a write
    outside the data root, and as SYSTEM a SYSTEM-owned index.lock in the user's repo). One `status` gives both:
    --branch adds the "# branch.oid <sha>" header, and every line that is not a "#" header is a change."""
    repo = paths.REPO
    top = work_tree(repo) or repo
    git = ["git", "--no-optional-locks", "-c", "safe.directory=" + str(top).replace("\\", "/"), "-C", str(repo)]
    import subprocess  # noqa: PLC0415 -- a search imports this module (for ORIGINS), never runs git
    try:
        st = subprocess.run(git + ["status", "--porcelain=v2", "--branch", "--", *code_paths()],
                            capture_output=True, text=True, timeout=60)
        lines = st.stdout.splitlines()
        head = next((ln[len("# branch.oid "):] for ln in lines if ln.startswith("# branch.oid ")), "")
        if st.returncode == 0 and _SHA.fullmatch(head):
            return head, any(not ln.startswith("#") for ln in lines)
    except (OSError, subprocess.SubprocessError):
        pass
    return _head_from_files(repo), True


def _head_from_files(repo):
    """HEAD sha from the .git files of the work tree at or above `repo` (worktree-aware: .git may be a 'gitdir:'
    file; refs may be packed)."""
    try:
        top = work_tree(repo)
        if top is None:
            return None
        g = top / ".git"
        # normpath, not resolve(): the ".." of a relative gitdir / commondir is folded without following links
        if g.is_file():
            g = Path(os.path.normpath(top / g.read_text(encoding="utf-8").strip()[len("gitdir:"):].strip()))
        common = g
        if (g / "commondir").exists():
            common = Path(os.path.normpath(g / (g / "commondir").read_text(encoding="utf-8").strip()))
        head = (g / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref = head[len("ref: "):]
            for d in (g, common):
                p = d.joinpath(*ref.split("/"))
                if p.exists():
                    head = p.read_text(encoding="utf-8").strip()
                    break
            else:
                head = None
                with (common / "packed-refs").open(encoding="utf-8") as fh:
                    for ln in fh:
                        if ln.rstrip("\n").endswith(" " + ref):
                            head = ln.split(" ", 1)[0]
        return head if head and _SHA.fullmatch(head) else None
    except (OSError, ValueError):
        return None


def pycryptodome_version():
    try:
        import Crypto  # noqa: PLC0415
        return Crypto.__version__
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- the run

def lock(raw):
    """raw/.state/run.lock locked without blocking -> its descriptor; Busy when another process holds it."""
    fd = os.open(Path(raw, ".state", "run.lock"), os.O_RDWR | os.O_CREAT)
    try:
        fsio.lock_fd(fd)
    except OSError:
        os.close(fd)
        raise Busy() from None
    return fd


def unlock(fd):
    try:
        fsio.unlock_fd(fd)
    except OSError:
        pass
    os.close(fd)


def session(raw):
    """Lock, clear .work, recover a crashed commit, bring state up to the ledger -> (lock, state)."""
    for d in ("", "ledger", "manifests", ".state", ".work"):
        Path(raw, d).mkdir(parents=True, exist_ok=True)
    fd = lock(raw)
    try:
        fsio.clear_dir(Path(raw, ".work"))
        ledger.recover(raw)
        return fd, ledger.state(raw)
    except BaseException:
        unlock(fd)
        raise


def fetch(app, ctx):
    """The app's fetch step into its archive (while <p>_sync is on and the fetch step did not start this capture);
    a fetch that reports errors stops the read (ValueError), so nothing half-fetched is diffed."""
    if getattr(ctx.cfg, app.archive + "_sync") and os.environ.get("RAWLAYER_ARCHIVE_READY") != "1":
        from ..capture import precheck  # noqa: PLC0415 -- a search imports this module, never prechecks
        precheck.prechecked(getattr(ctx.inputs, app.archive + "_archive"))
        if importlib.import_module(app.name + ".fetch").sync_config(ctx.cfg).get("errors"):
            raise ValueError("collection_incomplete")


def run_origin(app, origin, pol, ctx, base, denied):
    """One origin: its reader's pass and the diff -> (manifest entry, spill of its records)."""
    con, sp = ctx["state"], ledger.spill(ctx["work_dir"], origin)
    put = absent = 0
    add, drop, out = [], [], {}
    retry = (Unstable,) if pol.versions else ()
    caught = (OSError, ValueError) if pol.versions else Exception
    for attempt in range(ATTEMPTS):
        notes = Counter()
        rd = types.SimpleNamespace(**ctx, notes=notes)
        try:
            if app.archive is not None and origin == app.archive + "_archive":
                fetch(app, rd)
            found = pol.read(rd)
            got = gather(con, origin, pol, found, notes, denied) if pol.versions else list(found)
        except retry:
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_SLEEP)
            continue
        except caught as e:
            if pol.versions:
                notes = Counter()               # what the pass noted goes with it
            else:
                en = getattr(e, "errno", None)
                publicout.say(lit("origin error"), origin, errno=en if isinstance(en, int) else None)
            notes["read_error"] += 1
            status = "error"
            break
        if pol.versions:
            status, out = diff_versions(con, origin, pol, got, notes, denied, base, sp)
            put = sp["n"]
        else:
            status, out, put, absent, add, drop = per_container(con, origin, pol, got, notes, denied, base, sp)
        break
    else:
        status, notes = "unstable", Counter(unstable=1)
    return {"status": status, "counts": {"put": put, "absent": absent},
            "notes": {k: v for k, v in sorted(notes.items()) if v}, "pending": {"add": add, "drop": drop},
            "containers": out}, sp


def blocks(pol, doc):
    """True when the run could not read the origin or (without guard) one of its containers: exit 75."""
    return doc["status"] in BLOCKING or \
        (pol.guard is None and any(f.get("status") == "error" for f in doc["containers"].values()))


def capture(cfg, origins, skip_precheck=False):
    raw = cfg.raw
    try:
        fd, con = session(raw)
    except Busy:
        publicout.say(lit("capture busy"))
        return EXIT_BUSY
    try:
        if not skip_precheck:
            from ..capture import precheck  # noqa: PLC0415 -- a search imports this module, never prechecks
            precheck.prechecked(cfg.data_root)
        run = ledger.new_run_id()
        t0 = time.time()
        work = Path(raw, ".work", run)
        fsio.setup_process(work)                    # TMP and TEMP below raw/.work, no heap in crash dumps
        inputs = InputSet(cfg)
        pols = {o: registry.origin(o) for o in registry.origin_order() if o in origins}
        free = shutil.disk_usage(cfg.data_root).free
        if free - (sum(p.peak(inputs) for p in pols.values() if p.peak) + 1024 ** 3) < HARD_FLOOR:
            publicout.say(lit("capture skipped"), disk_floor=True)
            return EXIT_BUSY
        ledger.catch_up(con, raw, facts=True)     # the v 2 entries below are written against the facts table
        mans = ledger.manifests(raw)
        seq = len(mans) + 1
        if ledger.head_seq(con) != len(mans) or ledger.facts_seq(con) != len(mans):
            raise RuntimeError("state behind ledger")
        base = {"v": 1, "run": run, "seq": seq, "observed_at_s": int(t0)}
        denied, app = ledger.denylist(raw), registry.get().apps[0]
        ctx = {"cfg": cfg, "inputs": inputs, "state": con, "work_dir": work, "scratch": {}}
        docs, spills = {}, []
        con.execute("BEGIN")            # one read transaction: state.sqlite is locked once, not per lookup
        try:
            for origin, pol in pols.items():
                docs[origin], sp = run_origin(app, origin, pol, ctx, base, denied)
                spills.append(sp)
        finally:
            con.execute("ROLLBACK")
        prev = hashlib.sha256(Path(mans[-1][2]).read_bytes()).hexdigest() if mans else None
        head, dirty = repo_info()
        man = {"v": ledger.V, "type": "capture", "seq": seq, "run": run, "prev_sha256": prev,
               "started_at": ledger.iso(t0), "finished_at": None, "input_set": "live",
               "impl": {"name": cfg.impl, "git_head": head, "dirty": dirty, "python": sys.version.split()[0],
                        "pycryptodome": pycryptodome_version()},
               "segments": [], "origins": {o: ledger.slim(d, ledger.held(con, o)) for o, d in docs.items()}}
        ledger.commit(raw, con, man, spills)
        suspect = [o for o, d in docs.items() if d["status"] == "suspect"]
        publicout.say(lit("capture done"), run=run, seq=seq, put=sum(d["counts"]["put"] for d in docs.values()),
                      absent=sum(d["counts"]["absent"] for d in docs.values()), suspect=len(suspect))
        for o, d in docs.items():
            publicout.say(lit(" "), o, status=d["status"], put=d["counts"]["put"], absent=d["counts"]["absent"])
        if suspect:
            return EXIT_SUSPECT
        return EXIT_BUSY if any(blocks(pols[o], d) for o, d in docs.items()) else EXIT_OK
    finally:
        fsio.clear_dir(Path(raw, ".work"))
        con.close()
        unlock(fd)


def replay(cfg, check_only):
    """seal, then a state folded from the ledger alone against state.sqlite; without check_only a state that differs
    is replaced by it. 0 when both hold (or the state was replaced)."""
    raw = cfg.raw
    fd, con = session(raw)
    tmp = Path(raw, ".work", "replay-state.sqlite")
    try:
        bad = ledger.seal(raw)              # first: a missing segment would stop the fold below
        publicout.say(lit("seal"), prev_chain=bad.get("prev_chain", 0), segment_missing=bad.get("segment_missing", 0),
                      segment_mismatch=bad.get("segment_mismatch", 0))
        if bad:
            return EXIT_ERR
        ledger.rebuild(raw, tmp).close()
        n = sum(ledger.compare(con, tmp).values())
        publicout.say(lit("replay"), check=check_only, differing_rows=n, head_seq=ledger.head_seq(con))
        if not check_only and n:
            con.close()
            dst = Path(raw, ".state", "state.sqlite")
            tmp.replace(dst)
            con = ledger.open_state(dst)
        return EXIT_OK if (n == 0 or not check_only) else EXIT_ERR
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
        con.close()
        unlock(fd)


def main(command, config, origins=None, check=False):
    """capture, or replay (check: compare only), of the selected app; origins is --origins as given."""
    try:
        cfg = Config(config)
        installed = registry.origin_order()
        origins = list(installed) if origins is None else [o for o in origins.split(",") if o]
        if any(o not in installed for o in origins):
            raise ConfigError("unknown origin")
        if not origins:
            raise ConfigError("the app has no origin")
        if ledger.foreign_origins(cfg.raw):
            raise ConfigError("ledger belongs to another app")
        if command == "capture":
            return capture(cfg, origins)
        if command == "replay":
            return replay(cfg, check)
    except ConfigError:
        publicout.say(lit("refused: precondition or configuration"))
        return EXIT_CFG
    except Busy:
        publicout.say(lit("busy"))
        return EXIT_BUSY
    except ledger.Corrupt:
        publicout.say(lit("ledger corrupt"))
        return EXIT_ERR
    except Exception as e:  # noqa: BLE001 -- the type, errno and place in the code only: a message can hold private text
        en, last = getattr(e, "errno", None), traceback.extract_tb(e.__traceback__)[-1]
        place = f" at {os.path.basename(last.filename)}:{last.lineno}" if last.filename.endswith(".py") else ""
        print("error " + type(e).__name__ + (f" errno={en}" if isinstance(en, int) else "") + place, file=sys.stderr)
        return EXIT_ERR
    return EXIT_ERR
