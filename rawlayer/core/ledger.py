# -*- coding: utf-8 -*-
"""The ledger under <data_root>/raw, as the capture core writes and reads it (rawlayer/core/capture.py).

  manifests/<seq:08d>-<run>.json   one per capture run, seq 1..n without a gap or a repeat; JSON with sorted keys,
                                   indent 1, ASCII (publicout.render_json): v 2, type "capture", seq, run, prev_sha256
                                   (sha256 of the previous manifest's bytes, null for seq 1), started_at, finished_at,
                                   input_set "live" (an old one may say T1 or T2), impl {name, git_head, dirty, python,
                                   pycryptodome}, segments [{path, origin, sha256, bytes, records}] in ORIGINS order,
                                   origins {origin: {status, counts {put, absent}, notes, pending {add, drop},
                                   changed {sid: facts}, left [sid], held}}: the containers whose facts differ from
                                   the fold so far (new or changed; their facts whole), those the fold held that the
                                   run did not list (sorted) and how many it holds after. v 1 (until 2026-12-06):
                                   containers {sid: facts} instead, every container the run listed
  ledger/<origin>/<year>/seg-<seq:08d>-<origin>-<part:03d>.jsonl.gz
                                   the run's records of one origin, a canonical JSON object a line (canon.canon),
                                   sorted by key then rev; gzip level 6, mtime 0, no file name; a new part once the
                                   lines pass PART_LIMIT bytes; read-only once committed
  .state/state.sqlite              the fold of the manifests: meta (head_seq), heads (the newest record of each
                                   (origin, key) and its pending seq), hist (every h put, when an origin keeps
                                   versions), facts (each origin's container facts as canonical JSON, and in the row
                                   ('', '') the seq they are folded to) and the tables the origins declare
  .state/inflight.json             the commit in progress: {run, seq, parts, manifest_part}
  denylist.json                    {"keys": [{origin, key}]}: keys capture never records

A record: v 1, kind, origin, key, rev (1, 2, ... per key), op (put | absent | purged), run, seq, src (its container's
id), observed_at_s, src_asof_s, ts_ms, native, derived, h (canon.record_h of native and derived; null unless put).

Container facts. An origin's at seq s are the fold of the manifests 1..s that name it: a v 1 entry states them whole,
a v 2 entry changes them, a manifest without the origin (--origins) leaves them; a v 2 entry that does not fit the
fold, or another v, is Corrupt. A capture reads them from the facts table to write its v 2 entries. A state folded from
seq 1 (new or replayed) has the table; one that older code wrote gets it at the next capture, folded from the
manifests once; facts behind head_seq (older code captured since) are folded on from the manifests.

Invariants. Nothing committed is ever rewritten. A commit writes inflight.json naming its parts, then each segment as
a .part file (fsynced), then the manifest as a .part; renaming the manifest COMMITS; then the parts get their names
and turn read-only, the run is folded into state.sqlite and inflight.json goes. After a crash at any point recover()
gives the previous commit or the new one: it finishes a commit whose manifest has its name and otherwise removes
what inflight.json names, and nothing else. seal() checks the hash chain from the files alone. state.sqlite is a
cache: fold() of every manifest onto an empty state gives it back (replay), and a damaged one is set aside and
refolded (catch_up() of every manifest onto an empty state). A manifest or a record the fold cannot take is Corrupt
(exit 1)."""
import datetime as dt
import gzip
import hashlib
import heapq
import json
import os
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path

from .. import registry
from ..capture import fsio, publicout
from ..capture.publicout import lit

INPUT_SETS = ("live", "T1", "T2")
OPS = ("put", "absent", "purged")
V = 2                                   # the manifest version capture writes; 1: an older manifest
PART_LIMIT = 256 * 1024 * 1024          # line bytes of one segment part
SPILL_LIMIT = 192 * 1024 * 1024         # line bytes of a run's records held in memory before a sorted run file
MAN_RE = re.compile(r"^([0-9]{8})-([0-9]{13}-[0-9a-f]{4})\.json$")
SEG_PATH = re.compile(r"^ledger/([a-z_]+)/[0-9]{4}/seg-[0-9]{8}-([a-z_]+)-[0-9]{3}\.jsonl\.gz$")
ISO = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS heads(
  origin TEXT NOT NULL, key TEXT NOT NULL, rev INTEGER NOT NULL, op TEXT NOT NULL,
  h TEXT, src TEXT, kind TEXT, pending INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(origin, key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS heads_src ON heads(origin, src);
"""
HIST = ("hist", "CREATE TABLE IF NOT EXISTS hist(origin TEXT NOT NULL, key TEXT NOT NULL, h TEXT NOT NULL,\n"
                "  PRIMARY KEY(origin, key, h)) WITHOUT ROWID;")
FACTS = ("CREATE TABLE IF NOT EXISTS facts(origin TEXT NOT NULL, sid TEXT NOT NULL, f TEXT NOT NULL,"
         " PRIMARY KEY(origin, sid)) WITHOUT ROWID")
SIDECARS = ("-journal", "-wal", "-shm")     # a hot journal next to a new file would be rolled into it
CRASH = None        # tests: called with the name of each commit step


class Corrupt(Exception):
    """The ledger breaks a rule capture or the fold depends on (exit 1)."""


class StateDamaged(Exception):
    """state.sqlite is not a database or is malformed, still after it was set aside once (exit 1)."""


def step(name):
    if CRASH is not None:
        CRASH(name)


def iso(ts=None):
    return dt.datetime.fromtimestamp(time.time() if ts is None else ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id():
    import secrets  # noqa: PLC0415 -- a search imports this module, never starts a run
    return f"{int(time.time() * 1000):013d}-{secrets.token_hex(2)}"


# ---------------------------------------------------------------- reading

def manifests(raw):
    """[(seq, run, path)] in seq order; a seq missing from 1..max, or repeated, is Corrupt."""
    d = Path(raw, "manifests")
    out = sorted((int(m[1]), m[2], d / m[0]) for m in map(MAN_RE.fullmatch, os.listdir(d) if d.is_dir() else ()) if m)
    seqs = [s for s, _r, _p in out]
    if set(range(1, max(seqs, default=0) + 1)) - set(seqs) or len(set(seqs)) != len(seqs):
        raise Corrupt("manifest seq gap")
    return out


def read_manifest(path):
    return json.loads(Path(path).read_bytes())


def records(raw, man):
    for s in man.get("segments", []):
        with gzip.open(Path(raw, *s["path"].split("/")), "rb") as fh:
            for line in fh:
                yield json.loads(line)


def denylist(raw):
    """{(origin, key)} of denylist.json (empty without one)."""
    p = Path(raw, "denylist.json")
    if not p.exists():
        return frozenset()
    with p.open(encoding="utf-8") as fh:
        return frozenset((e["origin"], e["key"]) for e in json.load(fh).get("keys", []))


def _int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _strs(x):
    return isinstance(x, list) and all(isinstance(v, str) for v in x)


def manifest_ok(m):
    """True when a parsed manifest of v 1 or 2 has every field the fold reads, of the right type, for the selected
    app: an origin it does not have (retired) holds no segment and no container."""
    names, statuses = registry.origin_order(), registry.statuses()
    if not isinstance(m, dict) or not _int(m.get("v")) or m["v"] not in (1, V) or not _int(m.get("seq")) \
            or not isinstance(m.get("run"), str) or m.get("input_set") not in INPUT_SETS \
            or not isinstance(m.get("finished_at"), str) or not ISO.fullmatch(m["finished_at"]):
        return False
    segs, origins = m.get("segments"), m.get("origins")
    if not isinstance(segs, list) or not isinstance(origins, dict):
        return False
    for s in segs:
        if not isinstance(s, dict) or not isinstance(s.get("path"), str) or not isinstance(s.get("sha256"), str) \
                or not _int(s.get("records")) or not _int(s.get("bytes")):
            return False
        g = SEG_PATH.fullmatch(s["path"])
        if g is None or not g.group(1) == g.group(2) == s.get("origin") or s["origin"] not in names:
            return False
    for o, doc in origins.items():
        if not isinstance(doc, dict) or doc.get("status") not in statuses:
            return False
        counts, pend = doc.get("counts"), doc.get("pending")
        stated = doc.get("changed" if m["v"] == V else "containers")
        if not isinstance(counts, dict) or not all(_int(v) for v in counts.values()) \
                or not isinstance(pend, dict) or not _strs(pend.get("add")) or not _strs(pend.get("drop")) \
                or not isinstance(doc.get("notes"), dict) or not isinstance(stated, dict) \
                or not all(isinstance(f, dict) and f.get("status") in statuses for f in stated.values()):
            return False
        if m["v"] == V and ("containers" in doc or not _strs(doc.get("left")) or not _int(doc.get("held"))
                            or doc["held"] < 0):
            return False
        if o not in names and (stated or doc.get("held")):
            return False
    return True


def foreign_origins(raw):
    """The origins the newest manifest names that the selected app does not have (sorted; [] without a manifest):
    another app's ledger. Only names are compared; a newest manifest that is not JSON is Corrupt."""
    d = Path(raw, "manifests")
    try:
        found = [n for n in os.listdir(d) if MAN_RE.fullmatch(n)]
    except FileNotFoundError:
        return []
    if not found:
        return []
    try:
        m = json.loads((d / max(found)).read_bytes())
    except ValueError:
        raise Corrupt("manifest") from None
    named = {o for o, doc in m["origins"].items()
             if not isinstance(doc, dict) or doc.get("containers") or doc.get("changed") or doc.get("held")} \
        if isinstance(m, dict) and isinstance(m.get("origins"), dict) else set()     # a retired origin is not foreign
    if isinstance(m, dict) and isinstance(m.get("segments"), list):
        named |= {s.get("origin") for s in m["segments"] if isinstance(s, dict) and isinstance(s.get("origin"), str)}
    return sorted(named - set(registry.origin_order()))


def seal(raw):
    """{defect: count} of the hash chain, from the files alone (empty when sound): each manifest's prev_sha256 is the
    sha256 of the bytes of the one before, and each segment has the size and sha256 its manifest gives. A manifest
    that is not JSON is the fold's to report."""
    bad, prev = Counter(), None
    for _seq, _run, path in manifests(raw):
        data = Path(path).read_bytes()
        try:
            m = json.loads(data)
            linked = m.get("prev_sha256")
            segs = [(Path(raw, *s["path"].split("/")), s) for s in m.get("segments", [])]
        except (ValueError, TypeError, KeyError, AttributeError):
            prev = data
            continue
        if linked != (hashlib.sha256(prev).hexdigest() if prev is not None else None):
            bad["prev_chain"] += 1
        for p, s in segs:
            if not p.is_file():
                bad["segment_missing"] += 1
            elif p.stat().st_size != s.get("bytes") or fsio.sha256_file(p) != s.get("sha256"):
                bad["segment_mismatch"] += 1
        prev = data
    return {k: v for k, v in bad.items() if v}


# ---------------------------------------------------------------- recovery

def _named(raw, rel, under):
    """The path an inflight.json entry names, or None unless it is a .part strictly below under. An entry may be
    raw-relative with '/' (what commit writes), data-root-relative ('raw\\ledger\\...') or absolute."""
    if not isinstance(rel, str) or not rel.endswith(".part") or "\x00" in rel:
        return None
    # os.path on the text: normpath folds '..' (a Path keeps it), normcase compares case-blind
    if os.path.isabs(rel):
        p = os.path.normpath(rel)
    else:
        parts = re.split(r"[\\/]", rel)
        if len(parts) > 1 and parts[0].lower() == "raw":
            parts = parts[1:]
        p = os.path.normpath(os.path.join(raw, *parts))
    base = os.path.normcase(os.path.normpath(under)) + os.sep
    return Path(p) if os.path.normcase(p).startswith(base) else None


def _unpart(part):
    """The committed path of a .part path (a bare '.part' names its folder, as the old text cut did)."""
    name = part.name[:-len(".part")]
    return part.with_name(name) if name else part.parent


def recover(raw):
    """Finish or discard the commit inflight.json describes: when its manifest has its name, rename and protect the
    parts it names; otherwise remove them and the manifest's part. Any other .part is evidence and stays.
    Returns "none", "finished" or "discarded"."""
    raw = Path(raw)
    inflight = raw / ".state" / "inflight.json"
    fsio.remove_file(fsio.suffixed(inflight, ".tmp"))      # a torn atomic_write; inflight.json itself is whole
    if not inflight.exists():
        return "none"
    with inflight.open(encoding="utf-8") as fh:
        inf = json.load(fh)
    man_part = _named(raw, inf.get("manifest_part"), raw / "manifests")
    parts = [_named(raw, rel, raw / "ledger") for rel in inf.get("parts") or []]
    if man_part is None or None in parts or not isinstance(inf.get("seq"), int):
        raise Corrupt("inflight.json")
    man = _unpart(man_part)
    if man.exists():
        if not manifest_ok(read_manifest(man)):
            raise Corrupt("manifest")
        for p in parts:
            final = _unpart(p)
            if p.exists():
                fsio.replace_retry(p, final)
            if final.exists():
                fsio.make_readonly(final)       # a crash may fall between the rename and the chmod
        result = "finished"
    else:
        for p in parts:
            fsio.remove_file(p)
        fsio.remove_file(man_part)
        result = "discarded"
    fsio.remove_file(inflight)
    return result


# ---------------------------------------------------------------- the run's records and the commit

def spill(work, origin):
    """An origin's records of one run: lines 'key NUL rev NUL record' (no key holds a NUL, so their text order is
    (key, rev) order), held in memory and written to sorted run files under work past SPILL_LIMIT bytes."""
    return {"work": Path(work), "origin": origin, "buf": [], "bytes": 0, "files": [], "n": 0}


def spill_add(sp, lines):
    """Add [(key, rev, canonical record)]; a buffer past SPILL_LIMIT goes to a sorted run file."""
    for key, rev, line in lines:
        s = f"{key}\x00{rev:010d}\x00{line}"
        sp["buf"].append(s)
        sp["bytes"] += len(s)
    sp["n"] += len(lines)
    if sp["bytes"] >= SPILL_LIMIT:
        sp["buf"].sort()
        p = sp["work"] / f"spill-{sp['origin']}-{len(sp['files']):04d}.txt"
        with p.open("w", encoding="utf-8", newline="\n") as fh:
            fh.writelines(s + "\n" for s in sp["buf"])
        sp["files"].append(p)
        sp["buf"], sp["bytes"] = [], 0


def spill_drop(sp):
    for p in sp["files"]:
        fsio.remove_file(p)
    sp.update(buf=[], bytes=0, files=[], n=0)


def spill_lines(sp):
    """The record lines in (key, rev) order."""
    sp["buf"].sort()
    files = [p.open(encoding="utf-8", newline="\n") for p in sp["files"]]
    try:
        for s in heapq.merge(*[(ln.rstrip("\n") for ln in f) for f in files], sp["buf"]):
            yield s.split("\x00", 2)[2]
    finally:
        for f in files:
            f.close()


class _Tee:
    """A .part file as GzipFile's fileobj: bytes are hashed and counted on their way to it."""

    def __init__(self, fh):
        self.fh, self.sha, self.size = fh, hashlib.sha256(), 0

    def write(self, data):
        self.sha.update(data)
        self.size += len(data)
        return self.fh.write(data)


def write_segments(raw, sp, seq, year, note_part):
    """The spill's lines as gzip .part files of ledger/<origin>/<year>/ -> [{path, part, origin, records, bytes,
    sha256}]; note_part(rel) runs before each part is created."""
    if not sp["n"]:
        return []
    origin = sp["origin"]
    d = Path(raw, "ledger", origin, f"{year:04d}")
    d.mkdir(parents=True, exist_ok=True)
    infos, out = [], {}

    def close():
        out["gz"].close()
        out["fh"].flush()
        os.fsync(out["fh"].fileno())
        out["fh"].close()
        infos[-1].update(bytes=out["tee"].size, sha256=out["tee"].sha.hexdigest())

    def open_next():
        name = f"seg-{seq:08d}-{origin}-{len(infos):03d}.jsonl.gz"
        rel = f"ledger/{origin}/{year:04d}/{name}"
        note_part(rel + ".part")
        fh = (d / (name + ".part")).open("wb")
        tee = _Tee(fh)
        out.update(fh=fh, tee=tee, used=0,
                   gz=gzip.GzipFile(filename="", mode="wb", fileobj=tee, compresslevel=6, mtime=0))
        infos.append({"path": rel, "part": d / (name + ".part"), "origin": origin, "records": 0})

    open_next()
    for line in spill_lines(sp):
        b = (line + "\n").encode("ascii")
        if out["used"] and out["used"] + len(b) > PART_LIMIT:
            close()
            open_next()
        out["gz"].write(b)
        out["used"] += len(b)
        infos[-1]["records"] += 1
    close()
    for info in infos:
        if info["part"].stat().st_size != info["bytes"]:     # the file is not the bytes that were hashed
            raise OSError("segment size")
    return infos


def commit(raw, con, man, spills):
    """Append the run: inflight.json, the segments of each spill (in the given order) and the manifest as .part files,
    the manifest renamed into place (COMMIT), the parts renamed and made read-only, the fold, inflight.json removed.
    man is the manifest without segments and finished_at; returns its path."""
    raw = Path(raw)
    seq, run = man["seq"], man["run"]
    inflight = raw / ".state" / "inflight.json"
    name = f"{seq:08d}-{run}.json"
    final = raw / "manifests" / name
    part = final.with_name(name + ".part")
    inf = {"run": run, "seq": seq, "parts": [], "manifest_part": f"manifests/{name}.part"}

    def note_part(rel):
        inf["parts"].append(rel)
        fsio.atomic_write(inflight, json.dumps(inf).encode("ascii"))

    fsio.atomic_write(inflight, json.dumps(inf).encode("ascii"))
    step("inflight")
    year = int(man["started_at"][:4])
    parts = []
    for sp in spills:
        infos = write_segments(raw, sp, seq, year, note_part)
        spill_drop(sp)
        parts += infos
        if infos:
            step("segment")
    man["segments"] = [{k: i[k] for k in ("path", "origin", "sha256", "bytes", "records")} for i in parts]
    man["finished_at"] = iso()
    data = publicout.render_json(man)
    fsio.fsync_write(part, data)
    step("manifest_part")
    fsio.replace_retry(part, final)                           # COMMIT
    step("commit")
    for i in parts:
        done = _unpart(i["part"])
        fsio.replace_retry(i["part"], done)
        step("renamed")
        fsio.make_readonly(done)
        step("finalize_one")
    catch_up(con, raw)                  # the run's records, then its container facts
    step("state")
    fsio.remove_file(inflight)
    return final


# ---------------------------------------------------------------- state.sqlite

def open_state(path):
    """state.sqlite with the core schema and the tables of the selected app's origins."""
    con = sqlite3.connect(path, isolation_level=None)          # explicit BEGIN/COMMIT only
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA temp_store=MEMORY")
        con.executescript("BEGIN;\n" + SCHEMA + "".join(ddl + "\n" for _t, ddl in registry.state_tables()) + "COMMIT;\n")
    except BaseException:
        con.close()                 # a damaged file must not stay open: it is set aside next
        raise
    return con


def head_seq(con):
    r = con.execute("SELECT v FROM meta WHERE k='head_seq'").fetchone()
    return int(r[0]) if r else 0


def _record_ok(rec, seq):
    """The fields the fold binds, of the types SQLite stores: a record of another shape is Corrupt, never a SQLite
    error that could pass for a damaged state file."""
    return isinstance(rec, dict) and rec.get("op") in OPS and rec.get("seq") == seq \
        and all(isinstance(rec.get(k), str) for k in ("origin", "key", "kind")) \
        and all(_int(rec.get(k)) for k in ("rev", "seq")) \
        and all(rec.get(k) is None or isinstance(rec.get(k), str) for k in ("h", "src"))


def fold(con, raw, man):
    """Fold one committed manifest into state in one transaction: each record becomes its key's head (its rev must be
    the head's + 1); a put goes into hist (an origin with versions) and through the origin's tables; then the
    manifest's pending add and drop, then head_seq. An origin without a policy (retired) folds into heads alone."""
    seq, policies = man["seq"], registry.get().by_name
    if head_seq(con) != seq - 1:
        raise Corrupt("state not at seq-1")
    cur = con.cursor()
    cur.execute("BEGIN")
    try:
        for rec in records(raw, man):
            if not _record_ok(rec, seq):
                raise Corrupt("record")
            o, k, rev = rec["origin"], rec["key"], rec["rev"]
            r = cur.execute("SELECT rev FROM heads WHERE origin=? AND key=?", (o, k)).fetchone()
            if rev != (r[0] if r else 0) + 1:
                raise Corrupt("rev not contiguous")
            cur.execute("INSERT OR REPLACE INTO heads(origin,key,rev,op,h,src,kind,pending) VALUES(?,?,?,?,?,?,?,0)",
                        (o, k, rev, rec["op"], rec["h"], rec["src"], rec["kind"]))
            pol = policies.get(o)
            if rec["op"] == "put" and pol is not None:
                if pol.versions:
                    cur.execute("INSERT OR IGNORE INTO hist(origin,key,h) VALUES(?,?,?)", (o, k, rec["h"]))
                for _t, _ddl, put in pol.tables:
                    put(cur, rec)
        for o, p in (man.get("origins") or {}).items():
            pend = p.get("pending") or {}
            for k in pend.get("add", []):
                cur.execute("UPDATE heads SET pending=? WHERE origin=? AND key=?", (seq, o, k))
            for k in pend.get("drop", []):
                cur.execute("UPDATE heads SET pending=0 WHERE origin=? AND key=?", (o, k))
        cur.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('head_seq',?)", (str(seq),))
        cur.execute("COMMIT")
    except BaseException:
        cur.execute("ROLLBACK")
        raise


def _text(facts):
    """A container's facts as the facts table holds them: canonical JSON."""
    return json.dumps(facts, sort_keys=True, separators=(",", ":"))


def has_facts(con):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='facts'").fetchone() is not None


def facts_seq(con):
    """The seq the facts table is folded to (0: none, or no table)."""
    r = con.execute("SELECT f FROM facts WHERE origin='' AND sid=''").fetchone() if has_facts(con) else None
    return int(r[0]) if r else 0


def held(con, origin):
    """{sid: canonical JSON of its facts} of the containers the fold holds for an origin."""
    return dict(con.execute("SELECT sid, f FROM facts WHERE origin=?", (origin,)))


def slim(doc, before):
    """An origin's v 2 entry from its entry with every container the run listed (containers) and before, the fold so
    far (held())."""
    now = doc["containers"]
    out = {k: v for k, v in doc.items() if k != "containers"}
    out.update(changed={sid: f for sid, f in now.items() if before.get(sid) != _text(f)},
               left=sorted(set(before) - set(now)), held=len(now))
    return out


def add_facts(acc, man, load):
    """One manifest's container facts into acc {origin: [{sid: facts}, whole, touched sids]}: a v 1 entry replaces an
    origin's (whole), a v 2 entry changes the facts load(origin) gave; Corrupt when it does not fit them."""
    for o, doc in man["origins"].items():
        if man["v"] == 1:
            acc[o] = [dict(doc["containers"]), True, set()]
            continue
        if o not in acc:
            acc[o] = load(o)
        facts, _whole, touched = acc[o]
        left, changed = doc["left"], doc["changed"]
        if len(set(left)) != len(left) or not facts.keys() >= set(left) or not changed.keys().isdisjoint(left):
            raise Corrupt("manifest facts")
        for sid in left:
            del facts[sid]
        facts.update(changed)
        touched.update(left, changed)
        if len(facts) != doc["held"]:
            raise Corrupt("manifest facts")


def write_facts(con, acc, seq, fresh):
    """acc (add_facts) into the facts table and seq as the seq it is folded to, in one transaction; fresh: the table
    is emptied first."""
    cur = con.cursor()
    cur.execute("BEGIN")
    try:
        if fresh:
            cur.execute("DELETE FROM facts")
        for o, (facts, whole, touched) in acc.items():
            if whole:
                cur.execute("DELETE FROM facts WHERE origin=?", (o,))
                rows = facts.items()
            else:
                cur.executemany("DELETE FROM facts WHERE origin=? AND sid=?",
                                [(o, s) for s in touched if s not in facts])
                rows = [(s, facts[s]) for s in touched if s in facts]
            cur.executemany("INSERT OR REPLACE INTO facts(origin, sid, f) VALUES(?,?,?)",
                            [(o, s, _text(f)) for s, f in rows])
        if seq:
            cur.execute("INSERT OR REPLACE INTO facts(origin, sid, f) VALUES('', '', ?)", (str(seq),))
        cur.execute("COMMIT")
    except BaseException:
        cur.execute("ROLLBACK")
        raise


def catch_up(con, raw, facts=False):
    """Fold the manifests state has not seen; returns how many. The facts table follows them when state has one, is
    new (head_seq 0) or facts is set (capture: a state older code wrote gets one): from the seq it holds, or from the
    first manifest when it holds none or one past head_seq. A state older code wrote is otherwise left as it is, so
    check only reads it."""
    have, n = head_seq(con), 0
    if facts or not have:
        con.execute(FACTS)
    track = has_facts(con)
    done = facts_seq(con) if track else have
    fresh = track and not 0 < done <= have
    done = 0 if fresh else done
    acc, last = {}, done

    def load(origin):
        return [{}, True, set()] if fresh else [held(con, origin), False, set()]
    for seq, _run, path in manifests(raw):
        if seq <= done:
            continue
        man = read_manifest(path)
        if not manifest_ok(man):
            raise Corrupt("manifest")
        if seq > have:
            fold(con, raw, man)
            n += 1
        if track:
            add_facts(acc, man, load)
            last = seq
    if track and (fresh or last != done):
        write_facts(con, acc, last, fresh)
    return n


def _damage(e):
    code = getattr(e, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in (11, 26)     # SQLITE_CORRUPT, SQLITE_NOTADB


def state(raw):
    """state.sqlite opened, checked and caught up. A damaged file (SQLite says not a database or malformed, or
    quick_check is not ok) is set aside as state.sqlite.bad-<run> and refolded, once; busy, I/O and constraint errors
    are not damage."""
    path = Path(raw, ".state", "state.sqlite")
    for attempt in (0, 1):
        con = None
        try:
            try:
                con = open_state(path)
                if con.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise StateDamaged()
                catch_up(con, raw)
            except sqlite3.DatabaseError as e:
                if not _damage(e):
                    raise
                raise StateDamaged() from e
            return con
        except StateDamaged:
            if con is not None:
                con.close()
            if attempt:
                raise
        except BaseException:
            if con is not None:
                con.close()
            raise
        tag = new_run_id()
        for suf in ("",) + SIDECARS:
            if fsio.suffixed(path, suf).exists():
                fsio.replace_retry(fsio.suffixed(path, suf), fsio.suffixed(path, f".bad-{tag}{suf}"))
        publicout.say(lit("state damaged: set aside and rebuilt from the ledger"))
    raise AssertionError("unreachable")


def rebuild(raw, path):
    """A new state at path folded from the ledger alone (replay)."""
    for suf in ("",) + SIDECARS:
        fsio.suffixed(path, suf).unlink(missing_ok=True)
    con = open_state(path)
    try:
        catch_up(con, raw)
    except BaseException:
        con.close()                 # the caller cannot remove an open file
        raise
    return con


def compare(con, other):
    """{table: rows in the symmetric difference} of the core tables and the origins' tables between con and the
    state at other (0 everywhere: identical)."""
    skip = () if has_facts(con) else ("facts",)       # a state older code wrote: its facts come with the next capture
    con.execute("ATTACH DATABASE ? AS other", (os.fspath(other),))
    try:
        return {t: sum(con.execute(f"SELECT COUNT(*) FROM (SELECT * FROM {a}.{t} EXCEPT SELECT * FROM {b}.{t})")
                       .fetchone()[0] for a, b in (("main", "other"), ("other", "main")))
                for t in registry.CORE_TABLES + tuple(t for t, _ddl in registry.state_tables()) if t not in skip}
    finally:
        con.execute("DETACH DATABASE other")
