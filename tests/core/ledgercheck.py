# -*- coding: utf-8 -*-
"""Ledger invariants for the tests, read from the ledger files alone (no state.sqlite).

The verification subsystem (verify / doctor) is gone from the product, but the properties of the ledger that
capture itself must keep are still asserted by the tests. This module re-derives them from the segments and
manifests with the rules the removed checks used:

  seal    (old V5)  manifest names and seq run 1..n, prev_sha256 chain, every segment present, read-only, with the
                    manifest's size / sha256 / record count, no .part or inflight.json left, no unreferenced segment
  policy  (old C10) 15 fields, rev contiguous from 1, record seq = manifest seq, one kind per key and one of the
                    origin's kinds, h right, consecutive puts differ (an origin with versions: (h, src)), no flap,
                    absent only in an origin with a guard, from a completely read container of a non-suspect run for
                    a key pending since an earlier run, pending add/drop consistent (Q10)
  facts   (old C2)  each origin's newest manifest: container kinds (n, digest) and days (the origin's day_kinds)
                    equal the fold's heads (pending.add keys of that run excluded; suspect origins and containers not
                    read completely skipped, Q2/Q5)
  fold              a manifest is v 1 or v 2; a v 2 origin entry states, against the fold of the manifests before it,
                    the containers whose facts differ (changed: none equal to the fold's), those it held that left
                    (left: sorted, held before, none changed) and how many it holds after (held), and no containers;
                    a v 1 entry has containers and none of those. policy and facts read every manifest as v 1 states
                    it: its containers are that fold (full())

The rules of each origin come from its installed Policy (rawlayer.registry), so the same checks serve every app.
check(raw_dir) returns ({category: count} for every non-zero category, {"containers_checked": n,
"containers_skipped": n}); a sound ledger gives ({}, ...); views(raw_dir) gives the manifests as v 1 states them.
Everything is read into memory: test ledgers are small.
"""
import gzip
import hashlib
import json
import os
import re
import stat
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from typing import NamedTuple

from rawlayer import registry
from rawlayer.capture import canon
from rawlayer.core import capture

FIELDS = frozenset(("v", "kind", "origin", "key", "rev", "op", "run", "seq", "src", "observed_at_s",
                    "src_asof_s", "ts_ms", "native", "derived", "h"))
OPS = ("put", "absent", "purged")


class Rules(NamedTuple):
    """What the checks read of an origin: two_phase = pending and absent behind a guard, moves = versions kept
    (the same h under another container is a new put)."""
    name: str
    kinds: frozenset
    day_kinds: frozenset
    complete_status: str
    two_phase: bool
    moves: bool


def _spec(origin):
    o = registry.origin(origin)
    if o is None:                       # an origin no installed app declares: no kinds, no absent
        return Rules(origin, frozenset(), frozenset(), "ok", False, False)
    return Rules(origin, frozenset(o.kinds), frozenset(o.day_kinds), capture.read_ok(o)[0], o.guard is not None,
                 o.versions)


_MAN = re.compile(r"^([0-9]{8})-([0-9]{13}-[0-9a-f]{4})\.json$")


def _manifests(raw, bad):
    """[(seq, run, path, manifest)] of the readable manifests, in seq order; unreadable ones counted in bad."""
    out = []
    d = Path(raw) / "manifests"
    for p in sorted(d.iterdir(), key=lambda p: p.name) if d.is_dir() else ():
        m = _MAN.fullmatch(p.name)
        if not m:
            continue
        try:
            man = json.loads(p.read_bytes())
        except (OSError, ValueError):
            bad["manifest_unreadable"] += 1
            continue
        out.append((int(m.group(1)), m.group(2), p, man))
    seqs = [s for s, _r, _p, _m in out]
    bad["seq_gap"] += len(set(range(1, max(seqs, default=0) + 1)) - set(seqs)) + len(seqs) - len(set(seqs))
    return out


def _canon(facts):
    return json.dumps(facts, sort_keys=True, separators=(",", ":"))


def full(mans, bad):
    """[(seq, run, path, manifest as v 1 states it)]: each v 2 origin entry gets containers, the fold of the
    manifests before it (a v 1 entry states an origin's containers whole, a v 2 entry changes them, a manifest without
    the origin leaves them), and loses changed, left and held; v becomes 1. A v 2 entry that does not fit is counted
    in bad."""
    fold, out = {}, []
    for seq, run, path, m in mans:
        v = m.get("v")
        if v not in (1, 2) or isinstance(v, bool):
            bad["version"] += 1
            out.append((seq, run, path, m))
            continue
        origins = {}
        for o, doc in (m.get("origins") or {}).items():
            if not isinstance(doc, dict):
                origins[o] = doc
                continue
            if v == 1:
                if {"changed", "left", "held"} & set(doc) or not isinstance(doc.get("containers"), dict):
                    bad["fold_shape"] += 1
                fold[o] = dict(doc.get("containers") or {})
                origins[o] = doc
                continue
            have = fold.setdefault(o, {})
            changed, left, n = doc.get("changed"), doc.get("left"), doc.get("held")
            if "containers" in doc or not isinstance(changed, dict) or not isinstance(left, list) \
                    or not isinstance(n, int) or isinstance(n, bool):
                bad["fold_shape"] += 1
                changed, left = changed if isinstance(changed, dict) else {}, left if isinstance(left, list) else []
            if left != sorted(set(left)):
                bad["fold_left_order"] += 1
            bad["fold_left_unknown"] += len(set(left) - set(have))
            bad["fold_left_changed"] += len(set(left) & set(changed))
            bad["fold_unchanged"] += sum(1 for sid, f in changed.items()
                                         if sid in have and _canon(have[sid]) == _canon(f))
            for sid in left:
                have.pop(sid, None)
            have.update(changed)
            if len(have) != n:
                bad["fold_held"] += 1
            origins[o] = {**{k: x for k, x in doc.items() if k not in ("changed", "left", "held")},
                          "containers": dict(have)}
        out.append((seq, run, path, {**m, "v": 1, "origins": origins}))
    return out


def views(raw):
    """The manifests under raw, each as v 1 states it (full()); AssertionError when the ledger breaks a fold rule."""
    bad = Counter()
    mans = full(_manifests(raw, bad), bad)
    if +bad:
        raise AssertionError(f"ledger fold: {dict(+bad)}")
    return [m for _s, _r, _p, m in mans]


def _segment_records(path, bad):
    try:
        with gzip.open(path, "rb") as fh:
            return [json.loads(ln) for ln in fh]
    except (OSError, ValueError, EOFError, zlib.error):     # a flipped byte may break the deflate stream itself
        bad["unreadable_segment"] += 1
        return None


def seal(raw, mans, bad, records_by_seg):
    raw = Path(raw)
    prev = None
    referenced = set()          # case-folded absolute strings: a manifest path holding '..' still names its file
    for seq, run, path, m in mans:
        if m.get("seq") != seq or m.get("run") != run:
            bad["manifest_name"] += 1
        if m.get("prev_sha256") != (hashlib.sha256(prev).hexdigest() if prev is not None else None):
            bad["prev_chain"] += 1
        for s in m.get("segments", []):
            p = raw.joinpath(*s["path"].split("/"))
            referenced.add(os.path.normcase(os.path.abspath(p)))
            if not p.exists():
                bad["segment_missing"] += 1
                continue
            st = p.stat()
            if st.st_mode & stat.S_IWRITE:
                bad["writable"] += 1
            if st.st_size != s.get("bytes"):
                bad["size_mismatch"] += 1
            if hashlib.sha256(p.read_bytes()).hexdigest() != s.get("sha256"):
                bad["sha_mismatch"] += 1
            recs = records_by_seg.get(p)
            if recs is not None and len(recs) != s.get("records"):
                bad["records_mismatch"] += 1
        prev = Path(path).read_bytes()
    # os.walk, not Path.walk: Path.walk enters no junction and files a link to a directory as a file (as in
    # part_files() below, which this must agree with)
    for dp, _d, fs in os.walk(raw):
        dp = Path(dp)
        for f in fs:
            full = dp / f
            if f.endswith(".part") or (f == "inflight.json" and dp.name == ".state"):
                bad["leftover"] += 1
            elif f.endswith(".jsonl.gz") and os.path.normcase(os.path.abspath(full)) not in referenced:
                bad["unreferenced"] += 1


def part_files(raw):
    out = []
    # os.walk, not Path.walk: Path.walk enters no junction and files a link to a directory as a file
    for dp, _d, fs in os.walk(Path(raw, "ledger")):
        for f in fs:
            if f.endswith(".part"):
                out.append(Path(dp, f))
    return sorted(out, key=str)         # text order (a Windows Path sorts case-blind)


def manifest_parts(raw):
    d = Path(raw, "manifests")
    return sorted((p for p in d.iterdir() if p.name.endswith(".part")), key=lambda p: p.name) if d.is_dir() else []


def leftovers(raw):
    """.part files and inflight.json still on disk (must be 0 after recovery)."""
    return len(part_files(raw)) + len(manifest_parts(raw)) + Path(raw, ".state", "inflight.json").exists()


def pending_fold_violations(mans, absent_by_seq, origin):
    """Q10 item 9: P_s = (P_{s-1} | add_s) - drop_s - absent_s over the origin's pending lists of the manifests (seq
    order) and its absent keys of each seq. Each absent key must be in P_{s-1}; add_s must miss P_{s-1}, drop_s
    must lie in it, add/drop/absent are disjoint, add/drop sorted without duplicates. Returns [(category, key)]."""
    out = []
    pend = set()
    for seq, _r, _p, m in mans:
        p = ((m.get("origins") or {}).get(origin) or {}).get("pending") or {}
        add, drop = list(p.get("add") or []), list(p.get("drop") or [])
        absent = absent_by_seq.get(seq, set())
        for lst in (add, drop):
            if lst != sorted(set(lst)):
                out.append(("pending_bad", lst[0]))
        add_s, drop_s = set(add), set(drop)
        out.extend(("absent_not_allowed", k) for k in sorted(absent - pend))
        out.extend(("pending_bad", k) for k in sorted((add_s & pend) | (drop_s - pend) | (add_s & drop_s)
                                                       | (add_s & absent) | (drop_s & absent)))
        pend = (pend | add_s) - drop_s - absent
    return out


def _absent_allowed(by_seq, spec, seq, rec):
    if not spec.two_phase:
        return False
    o = ((by_seq.get(seq) or {}).get("origins") or {}).get(spec.name) or {}
    if o.get("status") == "suspect":
        return False
    return ((o.get("containers") or {}).get(rec.get("src")) or {}).get("status") == spec.complete_status


def policy(chains, mans, bad):
    by_seq = {s: m for s, _r, _p, m in mans}
    absent = defaultdict(lambda: defaultdict(set))      # two-phase origin -> seq -> absent keys
    for (origin, key), items in chains.items():
        spec = _spec(origin)
        moves = spec.moves                              # the same h under another container is a new put (a move)
        if [r for r, _s, _x in items] != list(range(1, len(items) + 1)):
            bad["rev_gap"] += 1
        kind0 = items[0][2].get("kind")
        prev = None
        h_before_absent = None
        for _rev, seq, rec in items:
            op, kind = rec.get("op"), rec.get("kind")
            if set(rec) != FIELDS or rec["v"] != 1 or rec["origin"] != origin or rec["key"] != key:
                bad["shape"] += 1
                prev = rec
                continue
            if rec["seq"] != seq:
                bad["seq_mismatch"] += 1
            if kind not in spec.kinds or kind != kind0:
                bad["kind_bad"] += 1
            if op == "put":
                try:
                    h_ok = rec["h"] == canon.record_h(rec["native"], rec["derived"])
                except (ValueError, TypeError):
                    h_ok = False
                if not h_ok:
                    bad["h_bad"] += 1
                same = prev is not None and prev.get("op") == "put" and prev.get("h") == rec["h"]
                if same and (not moves or prev.get("src") == rec["src"]):
                    bad["put_same_h"] += 1
                if h_before_absent is not None and rec["h"] == h_before_absent:
                    bad["flap"] += 1
                h_before_absent = None
            elif op == "absent":
                if any(rec[f] is not None for f in ("native", "derived", "h")):
                    bad["shape"] += 1
                if spec.two_phase:
                    absent[origin][seq].add(key)
                if not _absent_allowed(by_seq, spec, seq, rec):
                    bad["absent_not_allowed"] += 1
                if prev is not None and prev.get("op") == "put":
                    h_before_absent = prev.get("h")
            elif op == "purged":
                if any(rec[f] is not None for f in ("native", "derived", "h")):
                    bad["shape"] += 1
            else:
                bad["op_bad"] += 1
            prev = rec
    for spec in map(_spec, registry.origin_order()):
        if spec.two_phase:
            for cat, _key in pending_fold_violations(mans, absent[spec.name], spec.name):
                bad[cat] += 1


def facts(chains, mans, bad, nums):
    latest = {}
    for _s, _r, _p, m in mans:
        for o, doc in (m.get("origins") or {}).items():
            latest[o] = doc
    acc = {o: defaultdict(lambda: {"kinds": defaultdict(list), "days": Counter()}) for o in latest}
    for (origin, key), items in sorted(chains.items()):
        head = items[-1][2]
        if origin not in latest or head.get("op") != "put" or set(head) != FIELDS:
            continue
        if key in set((latest[origin].get("pending") or {}).get("add") or []):
            continue
        a = acc[origin][head["src"]]
        a["kinds"][head["kind"]].append(key + "\t" + head["h"])
        if head["kind"] in _spec(origin).day_kinds:
            a["days"][canon.kst_day(head["ts_ms"])] += 1
    for origin, doc in sorted(latest.items()):
        containers = doc.get("containers") or {}
        if doc.get("status") == "suspect":
            nums["containers_skipped"] += len(containers)
            continue
        for sid, f in sorted(containers.items()):
            if f.get("status") != _spec(origin).complete_status:
                nums["containers_skipped"] += 1
                continue
            nums["containers_checked"] += 1
            a = acc[origin].get(sid) or {"kinds": {}, "days": Counter()}
            got = {k: {"n": len(v), "digest": canon.facts_digest(v)} for k, v in a["kinds"].items() if v}
            if got != (f.get("kinds") or {}):
                bad["kinds_mismatch"] += 1
            if dict(a["days"]) != (f.get("days") or {}):
                bad["days_mismatch"] += 1


def check(raw):
    raw = Path(raw)
    bad, nums = Counter(), Counter()
    mans = full(_manifests(raw, bad), bad)
    records_by_seg = {}
    chains = defaultdict(list)          # (origin, key) -> [(rev, seq, record)]
    for seq, _r, _p, m in mans:
        for s in m.get("segments", []):
            p = raw.joinpath(*s["path"].split("/"))
            if not p.exists():
                continue
            recs = _segment_records(p, bad)
            if recs is None:
                continue
            records_by_seg[p] = recs
            for rec in recs:
                if not isinstance(rec, dict) or not isinstance(rec.get("key"), str) \
                        or not isinstance(rec.get("rev"), int) or isinstance(rec.get("rev"), bool):
                    bad["shape"] += 1
                    continue
                chains[(s.get("origin"), rec["key"])].append((rec["rev"], seq, rec))
    for items in chains.values():
        items.sort(key=lambda t: (t[0], t[1]))
    seal(raw, mans, bad, records_by_seg)
    policy(chains, mans, bad)
    facts(chains, mans, bad, nums)
    nums.setdefault("containers_checked", 0)
    nums.setdefault("containers_skipped", 0)
    return {k: v for k, v in sorted(bad.items()) if v}, dict(nums)
