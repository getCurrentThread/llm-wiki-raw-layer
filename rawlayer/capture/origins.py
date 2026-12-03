# -*- coding: utf-8 -*-
"""Origins: what an app tells the core about each source it reads (Django ModelAdmin-style).

An app subclasses Origin once per origin (<label>/origins.py) and implements read(). What differs between
origins is a hook with a core default; the rules the ledger depends on are core mixins, written and tested once,
that an app combines:

  Origin               a key that was there and is not now -> 'vanished': the origin is suspect and commits
                       nothing this run (SPEC 8.3)
  PendingAbsentMixin   two-phase absent behind a shrink guard (SPEC-CLARIFICATIONS Q10): a key missing from a
                       container that read completely becomes pending, and absent when it is still missing next
                       time; a run that sees too little, or too many new pendings, is suspect and changes nothing
  MultiVersionMixin    the origin is read in one stable pass and diffed as a whole; every version of a key seen in
                       the pass is recorded once (Q3); the app implements read_once() instead of read()

Writing the ledger (OriginRun.record / absent_record, the commit, the manifest) is never a hook, and run() is the
core's: the registry refuses an app that overrides it.

Change determination (SPEC 8) and the container facts (SPEC 9.3) are here too, and name no origin: per container
(process_container), where what differs between origins is one of the hooks above (ok_statuses, day_kinds,
fail_status, on_missing, finish), or, for an origin read as a whole, by the multi-version rule (SPEC 8.2,
SPEC-CLARIFICATIONS Q3; OriginRead, diff_versions). There one pass observes keys in containers, possibly several
times and in several versions, and the diff judges each key's versions together: every version not yet in the
key's history is recorded once (in the order it was first seen), then the version observed last becomes the head.
A key put before and observed nowhere now is vanished when its container was read ok (the origin is suspect), and
its container counted as gone when the container is not there any more (room_gone)."""
import sqlite3
import time
from collections import Counter, defaultdict
from typing import NamedTuple

from . import canon, publicout, state
from .ledger import OriginSpill
from .model import ContainerError
from .publicout import lit

BLOCKING = ("error", "unstable", "skipped")         # origin statuses that mean "not read this run" (exit 75)
HIST_DDL = ("CREATE TABLE IF NOT EXISTS hist(origin TEXT NOT NULL, key TEXT NOT NULL, h TEXT NOT NULL,\n"
            "  PRIMARY KEY(origin, key, h)) WITHOUT ROWID;")


class Guard(NamedTuple):
    """Shrink guard of PendingAbsentMixin: the run is suspect when it observed fewer than min_obs_ratio of the
    keys the origin held, or found more new missing keys than max(max_new_abs, max_new_frac * held)."""
    min_obs_ratio: float = 0.9
    max_new_abs: int = 50
    max_new_frac: float = 0.01


# ---------------------------------------------------------------- one origin's run: the diff per container

class OriginRun:
    def __init__(self, ctx, spec):
        origin = spec.name
        self.ctx = ctx
        self.spec = spec            # the Origin whose hooks decide
        self.origin = origin
        self.spill = OriginSpill(ctx.work_dir, origin)
        self.counts = Counter()
        self.notes = ctx.origin_notes[origin]
        self.containers = {}
        self.pending_add = []
        self.pending_drop = []
        self.status = "ok"
        self.absent_cands = []      # (key, Head, container as-of)
        self.pending_cands = []     # keys
        self.vanished = 0
        self.guard_prev = 0
        self.guard_obs = 0
        # keys a settled container of this run recorded: one record per key per run.
        # shortcut: a key is assumed to stay under one container. One read under two with different values exits 75
        # once (dup_key), then 0 while every run appends a rev (the containers take turns). One that moves unchanged
        # is not recorded and its head keeps the old container: while that is still read, a plain origin calls the
        # key vanished (exit 3 every run) and a two-phase one makes it pending, then absent and put again; once it is
        # gone, nothing reports the key missing, so its deletion is hidden. No app's reader yields either today (keys
        # embed their container, the fetch step refuses a duplicate id, or the origin is diffed whole instead:
        # MultiVersionMixin); track every observed key per run, with its container, if a source ever can.
        self.recorded = set()
        # At genesis no key can sit under another container, so skip the per-key fallback lookup.
        self.origin_has_heads = ctx.state.execute(
            "SELECT 1 FROM heads WHERE origin=? LIMIT 1", (origin,)).fetchone() is not None

    def record(self, ob, rev, h, src):
        ctx = self.ctx
        rec = {"v": 1, "kind": ob.kind, "origin": self.origin, "key": ob.key, "rev": rev, "op": "put",
               "run": ctx.run, "seq": ctx.seq, "src": src, "observed_at_s": ctx.run_start_s,
               "src_asof_s": ob.src_asof_s, "ts_ms": ob.ts_ms, "native": ob.native, "derived": ob.derived,
               "h": h}
        self.spill.add(ob.key, rev, canon.canon(rec))
        self.counts["put"] += 1

    def absent_record(self, key, hd, asof_s):
        ctx = self.ctx
        rec = {"v": 1, "kind": hd.kind, "origin": self.origin, "key": key, "rev": hd.rev + 1, "op": "absent",
               "run": ctx.run, "seq": ctx.seq, "src": hd.src, "observed_at_s": ctx.run_start_s,
               "src_asof_s": asof_s, "ts_ms": None, "native": None, "derived": None, "h": None}
        self.spill.add(key, hd.rev + 1, canon.canon(rec))
        self.counts["absent"] += 1


def process_container(orun: OriginRun, c):
    """Diff one container against state; facts go to orun.containers[c.sid]."""
    ctx = orun.ctx
    spec = orun.spec
    origin = orun.origin

    def done(facts):
        orun.containers[c.sid] = facts
        _merge_notes(orun, c)

    if c.status not in spec.ok_statuses or c.iter_obs is None:
        return done(c.facts_base())
    heads = state.heads_for_src(ctx.state, origin, c.sid)
    orun.spill.begin()
    put_mark = orun.counts["put"]   # a rolled-back container takes its puts out of the manifest count too
    seen = set()
    counted = set()             # SPEC 9.3 counted keys = "observed" for 8.3 (Q10)
    drops = []                  # pending keys seen again; kept only if the room read clean (Q10)
    kinds = defaultdict(list)
    days = Counter()
    recorded = []
    try:
        for ob in c.iter_obs():
            if ob.key in seen:
                raise ContainerError("error", "dup_key")
            seen.add(ob.key)
            if (origin, ob.key) in ctx.denylist:
                c.notes["denied"] += 1
                continue
            try:
                h = canon.record_h(ob.native, ob.derived)
            except (ValueError, TypeError):
                c.notes["value_bad"] += 1
                seen.discard(ob.key)
                continue
            kinds[ob.kind].append(ob.key + "\t" + h)
            counted.add(ob.key)
            if ob.kind in spec.day_kinds:
                days[canon.kst_day(ob.ts_ms)] += 1
            hd = heads.get(ob.key)
            if hd is None and orun.origin_has_heads:
                hd = state.head(ctx.state, origin, ob.key)   # key seen before under another container
            if hd is None or hd.op != "put" or hd.h != h:
                if ob.key in orun.recorded:     # an earlier container recorded it at the same rev this run
                    raise ContainerError("error", "dup_key")
                orun.record(ob, (hd.rev if hd else 0) + 1, h, c.sid)
                recorded.append(ob.key)
            if hd is not None and hd.pending:
                drops.append(ob.key)
    except ContainerError as e:
        orun.spill.rollback()
        orun.counts["put"] = put_mark
        c.status = spec.fail_status(e.status)
        c.notes[e.note] += 1
        return done(c.facts_base())
    except (sqlite3.Error, OSError):
        orun.spill.rollback()
        orun.counts["put"] = put_mark
        c.status = spec.fail_status("error")
        c.notes["read_error"] += 1
        return done(c.facts_base())
    finally:
        if c.cleanup:
            try:
                c.cleanup()
            except Exception:  # noqa: BLE001
                pass
    orun.spill.settle()
    orun.recorded.update(recorded)
    # keys that were there before and are not now
    # Q10: every kind (room, schema, rows) is a key of the room; denylisted keys are outside 8.3; "observed"
    # = counted keys (kinds); a non-clean room (partial included) leaves its pending set untouched.
    live_heads = {k: hd for k, hd in heads.items() if hd.op == "put" and (origin, k) not in ctx.denylist}
    missing = [(k, hd) for k, hd in live_heads.items() if k not in counted]
    spec.on_missing(orun, c, live_heads, counted, missing, drops)
    f = c.facts_base()
    f["kinds"] = {k: {"n": len(v), "digest": canon.facts_digest(v)} for k, v in sorted(kinds.items())}
    if days:
        f["days"] = dict(sorted(days.items()))
    done(f)


def _merge_notes(orun, c):
    for k, v in c.notes.items():
        if v:
            orun.notes[k] += v


def finish_origin(orun: OriginRun):
    """Origin-level decisions (Origin.finish: vanished -> suspect, or the shrink guard and absents)."""
    orun.spec.finish(orun)
    orun.pending_drop = sorted(set(orun.pending_drop))


def origin_manifest(orun: OriginRun):
    return {"status": orun.status,
            "counts": {"put": orun.counts.get("put", 0), "absent": orun.counts.get("absent", 0)},
            "notes": {k: v for k, v in sorted(orun.notes.items()) if v},
            "pending": {"add": orun.pending_add, "drop": orun.pending_drop},
            "containers": orun.containers}


# ---------------------------------------------------------------- origins

class Origin:
    name = None                          # ^[a-z_]+$: the ledger directory and the manifest key
    kinds = frozenset()                  # record kinds this origin writes
    day_kinds = frozenset()              # kinds counted per KST day in the container facts ("days")
    ok_statuses = frozenset({"ok"})      # container statuses whose observations are diffed
    complete_status = "ok"               # a container in this status was read completely
    statuses = frozenset()               # container / origin statuses beyond the core's (registry.CORE_STATUSES)
    state_tables = ()                    # ((table, DDL), ...) state.sqlite tables apply_put maintains
    fail_statuses = frozenset()          # ContainerError statuses a failed container keeps
    fail_default = "error"               # the status of a failed container otherwise

    def __repr__(self):
        return f"<Origin {self.name}>"

    # ---- reading
    def read(self, ctx):
        """-> [model.Container]. An exception here makes the origin 'error' (read_error) for this run."""
        raise NotImplementedError

    def run(self, ctx):
        """Read, diff every container, decide (core; never overridden by an app)."""
        orun = OriginRun(ctx, self)
        try:
            containers = self.read(ctx)
        except Exception as e:  # noqa: BLE001
            orun.status = "error"
            orun.notes["read_error"] += 1
            log_exc(self.name, e)
            return orun
        for c in containers:
            process_container(orun, c)
        finish_origin(orun)
        return orun

    # ---- decisions
    def fail_status(self, status):
        """The status of a container whose read failed with `status` (ContainerError) or 'error' (I/O)."""
        return status if status in self.fail_statuses else self.fail_default

    def on_missing(self, orun, c, live_heads, counted, missing, drops):
        """After a container was diffed: `missing` = [(key, Head)] put before under it and not observed now."""
        if missing:
            orun.vanished += len(missing)
            c.notes["vanished"] += len(missing)

    def finish(self, orun):
        """Origin-level decision after every container."""
        if orun.vanished:
            orun.status = "suspect"
            orun.spill.discard()
            orun.counts = Counter()
            orun.pending_drop = []

    def blocks_run(self, orun):
        """True when this run could not read the origin, or one of its containers (capture exit 75)."""
        return orun.status in BLOCKING or \
            any(isinstance(f, dict) and f.get("status") == "error" for f in orun.containers.values())

    # ---- state.sqlite
    def apply_put(self, cur, rec):
        """Fold one committed put record into this origin's state_tables (replay runs it too)."""

    # ---- the run as a whole
    def estimate_peak(self, inputs):
        """Bytes beyond the core's 1 GiB a run of this origin may add to the data volume."""
        return 0


def log_exc(origin, e):
    publicout.say(lit("origin error"), origin, errno=getattr(e, "errno", None) if isinstance(getattr(e, "errno", None), int) else None)


class PendingAbsentMixin:
    ok_statuses = frozenset({"clean", "partial"})
    statuses = frozenset({"clean", "partial"})
    complete_status = "clean"
    guard = Guard()

    def on_missing(self, orun, c, live_heads, counted, missing, drops):
        # Q10: a container that did not read completely leaves its pending set untouched
        if c.status == self.complete_status:
            orun.pending_drop.extend(drops)
            orun.guard_prev += len(live_heads)
            orun.guard_obs += len(counted)
            for k, hd in missing:
                if hd.pending:
                    orun.absent_cands.append((k, hd, c.asof_s))
                else:
                    orun.pending_cands.append(k)

    def blocks_run(self, orun):
        # container statuses are routine here; the shrink guard judges them
        return orun.status in BLOCKING

    def finish(self, orun):
        g = self.guard
        # a key another container recorded this run moved there: it is neither pending nor absent here (an absent
        # at the put's rev would wedge the ledger)
        orun.absent_cands = [c for c in orun.absent_cands if c[0] not in orun.recorded]
        orun.pending_cands = [k for k in orun.pending_cands if k not in orun.recorded]
        n_new = len(orun.pending_cands) + len(orun.absent_cands)
        prev = orun.guard_prev
        # N_obs == 0 (no container read completely) trips even when N_prev == 0 - containers that never read
        # completely must not pass as ok - unless there is nothing to guard: no container this run and no put of
        # this origin in the ledger (SPEC-CLARIFICATIONS Q12).
        had_puts = orun.ctx.state.execute(
            "SELECT 1 FROM heads WHERE origin=? AND op='put' LIMIT 1", (orun.origin,)).fetchone() is not None
        tripped = (orun.guard_obs == 0 and (prev > 0 or had_puts or bool(orun.containers))) or \
            (prev > 0 and (orun.guard_obs < g.min_obs_ratio * prev or n_new > max(g.max_new_abs, g.max_new_frac * prev)))
        unprintable = sum(1 for k in orun.pending_cands if not publicout.ok_str(k))
        if tripped or unprintable:          # Q10 6-7: no add / absent this run; drops and puts still commit
            orun.status = "suspect"
            if tripped:
                orun.notes["shrink_guard"] += 1
            if unprintable:
                orun.notes["key_unprintable"] += unprintable
        else:
            for k, hd, asof_s in orun.absent_cands:
                orun.absent_record(k, hd, asof_s)
            orun.pending_add = sorted(orun.pending_cands)


# ---------------------------------------------------------------- the multi-version rule

class _Ver:
    __slots__ = ("first", "last", "src", "ob")

    def __init__(self, first, src, ob):
        self.first, self.last, self.src, self.ob = first, first, src, ob


class OriginRead:
    """Everything one pass observed."""

    def __init__(self, origin=None, denylist=frozenset()):
        self.origin = origin
        self.denylist = denylist
        self.seq = 0
        self.keys = {}            # key -> {h: _Ver}, plus the h of the last observation in last_h
        self.last_h = {}
        self.containers = {}      # sid -> facts base {"status": ...}
        self.versions = Counter()  # sid -> distinct (key, h) observed there
        self.seen_pairs = set()
        self.asof = {}
        self.notes = Counter()

    def add(self, ob, sid):
        """One observation, unless the key is denylisted for this origin."""
        if (self.origin, ob.key) in self.denylist:
            self.notes["denied"] += 1
            return
        try:
            h = canon.record_h(ob.native, ob.derived)
        except (ValueError, TypeError):
            self.notes["value_bad"] += 1
            return
        self.seq += 1
        vs = self.keys.get(ob.key)
        if vs is None:
            vs = self.keys[ob.key] = {}
        v = vs.get(h)
        if v is None:
            vs[h] = _Ver(self.seq, sid, ob)
        else:
            v.last, v.src, v.ob = self.seq, sid, ob
        self.last_h[ob.key] = h
        if (sid, ob.key, h) not in self.seen_pairs:
            self.seen_pairs.add((sid, ob.key, h))
            self.versions[sid] += 1


def diff_versions(orun, rd):
    """The multi-version rule: diff one pass (an OriginRead) of an origin read as a whole against state."""
    origin = orun.origin
    day_kinds = orun.spec.day_kinds
    con = orun.ctx.state
    heads = state.heads_for_origin(con, origin)
    hist = state.hist_for_origin(con, origin)
    kinds = {}      # sid -> kind -> [key \t h]
    days = {}
    for key in sorted(rd.keys):
        vs = rd.keys[key]
        rep_h = rd.last_h[key]
        rep = vs[rep_h]
        hd = heads.get(key)
        rev = hd.rev if hd else 0
        cur_h, cur_src, cur_op = (hd.h, hd.src, hd.op) if hd else (None, None, None)
        seen_h = hist.get(key, set())
        for h, v in sorted(((h, v) for h, v in vs.items() if h != rep_h), key=lambda t: t[1].first):
            if h not in seen_h:
                rev += 1
                orun.record(v.ob, rev, h, v.src)
                cur_h, cur_src, cur_op = h, v.src, "put"
        if cur_op != "put" or cur_h != rep_h or cur_src != rep.src:
            rev += 1
            orun.record(rep.ob, rev, rep_h, rep.src)
        kd = kinds.setdefault(rep.src, {})
        kd.setdefault(rep.ob.kind, []).append(key + "\t" + rep_h)
        if rep.ob.kind in day_kinds:
            dd = days.setdefault(rep.src, Counter())
            dd[canon.kst_day(rep.ob.ts_ms)] += 1
    # keys that were there before and are now observed nowhere (Q3)
    gone_containers = set()
    denylist = orun.ctx.denylist
    for key, hd in heads.items():
        if hd.op != "put" or key in rd.keys or (origin, key) in denylist:
            continue
        f = rd.containers.get(hd.src)
        if f is None:
            gone_containers.add(hd.src)
        elif f["status"] == "ok":
            orun.vanished += 1
            orun.notes["vanished"] += 1
    if gone_containers:
        orun.notes["room_gone"] += len(gone_containers)
    for sid, base in sorted(rd.containers.items()):
        f = dict(base)
        kd = kinds.get(sid)
        if kd:
            f["kinds"] = {k: {"n": len(v), "digest": canon.facts_digest(v)} for k, v in sorted(kd.items())}
        if days.get(sid):
            f["days"] = dict(sorted(days[sid].items()))
        if rd.versions.get(sid):
            f["versions"] = rd.versions[sid]
        orun.containers[sid] = f
    finish_origin(orun)


class Unstable(Exception):
    """read_once(): the source changed while it was read; the pass is repeated."""


class MultiVersionMixin:
    attempts = 3
    retry_sleep = 0.5
    state_tables = (("hist", HIST_DDL),)

    def read_once(self, ctx):
        """-> OriginRead of one pass. Raise Unstable when the source moved under the pass; OSError or
        ValueError make the origin 'error' (read_error); anything else stops the capture (exit 1)."""
        raise NotImplementedError

    def run(self, ctx):
        orun = OriginRun(ctx, self)
        rd = None
        try:
            for attempt in range(self.attempts):
                try:
                    rd = self.read_once(ctx)
                    break
                except Unstable:
                    if attempt + 1 < self.attempts:
                        time.sleep(self.retry_sleep)
            if rd is None:
                orun.status = "unstable"
                orun.notes["unstable"] += 1
                return orun
        except (OSError, ValueError):
            orun.status = "error"
            orun.notes["read_error"] += 1
            return orun
        for k, v in rd.notes.items():
            orun.notes[k] += v
        diff_versions(orun, rd)
        return orun

    def apply_put(self, cur, rec):
        cur.execute("INSERT OR IGNORE INTO hist(origin,key,h) VALUES(?,?,?)", (rec["origin"], rec["key"], rec["h"]))
