# -*- coding: utf-8 -*-
"""The shared preamble of an app's tests: one capture run, the ledger read back and checked, the replay
comparison, the raw-search runner and the clone/damage utilities of the search tests. An app's tests use this
module directly (`from tests.core import appfix as h`: an app's tests select the app, so `h.capture(fx)` runs its
origins). The ledger invariants themselves live in ledgercheck.py."""
import contextlib
import datetime as _dt
import io
import json
import os
import random
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path
from unittest import mock

from rawlayer import registry
from rawlayer.capture.config import Config
from rawlayer.core import capture as core, ledger, search
from rawlayer.search import fts
from tests.core import ledgercheck

KST = _dt.timezone(_dt.timedelta(hours=9))


def kst(y, mo, d, h=12, mi=0):
    return int(_dt.datetime(y, mo, d, h, mi, tzinfo=KST).timestamp())


def forall(check, n=200):
    """A property over seeded cases: check(random.Random(seed)) for seed 0..n-1; a failure names its seed."""
    for seed in range(n):
        try:
            check(random.Random(seed))
        except Exception as e:
            e.add_note(f"property case: seed={seed}")
            raise


@contextlib.contextmanager
def preserved_env():
    """capture points TMP/TEMP and tempfile.tempdir at raw/.work/<run>; put them back afterwards."""
    env = dict(os.environ)
    td = tempfile.tempdir
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(env)
        tempfile.tempdir = td


def no_git():
    """capture.repo_info answered without starting git: a fixture capture's manifest names a fixed, clean head. The
    real one is tested in tests/core/test_config.py and runs in every child-process capture."""
    return mock.patch.object(core, "repo_info", return_value=("0" * 40, False))


def capture(fx, origins=None):
    """One capture run (input set live, precheck skipped as in the capture tests) of `origins`, by default every
    origin of the selected app. Returns its exit code."""
    with preserved_env(), no_git(), contextlib.redirect_stdout(io.StringIO()):
        return core.capture(Config(fx.config_path),
                            list(registry.origin_order() if origins is None else origins), skip_precheck=True)


def rounds(fx, writes):
    """A capture run after each `fx.write(w)` for w in `writes`: a ledger of several rounds, every run ok."""
    for w in writes:
        fx.write(w)
        assert capture(fx) == 0


def records(fx):
    raw = Config(fx.config_path).raw
    return [r for _s, _r, p in ledger.manifests(raw) for r in ledger.records(raw, ledger.read_manifest(p))]


def by_key(recs):
    out = {}
    for r in recs:
        out.setdefault(r["key"], []).append(r)
    return out


def manifests(fx):
    """The manifests, each as v 1 states it: an origin's containers are the fold (ledgercheck.views)."""
    return ledgercheck.views(Config(fx.config_path).raw)


def fold(fx):
    """{(origin, sid): facts} of the newest manifests' view of each origin: the container facts the ledger states."""
    folded = {}
    for m in manifests(fx):
        folded.update({o: d["containers"] for o, d in m["origins"].items()})
    return {(o, sid): f for o, cs in folded.items() for sid, f in cs.items()}


def facts(fx):
    """({(origin, sid): facts} of state.sqlite's facts table, the seq it is folded to); None without the table."""
    con = ledger.open_state(Path(Config(fx.config_path).raw, ".state", "state.sqlite"))
    try:
        if not ledger.has_facts(con):
            return None
        rows = con.execute("SELECT origin, sid, f FROM facts WHERE origin<>''")
        return {(o, sid): json.loads(f) for o, sid, f in rows}, ledger.facts_seq(con)
    finally:
        con.close()


def export(fx):
    """(origin, key, rev, op, h) of every record, sorted (origin, key, rev): two ledgers compare record by record."""
    raw = Config(fx.config_path).raw
    out = []
    for _seq, _run, path in ledger.manifests(raw):
        for seg in ledger.read_manifest(path).get("segments", []):
            out += [(seg["origin"], r["key"], r["rev"], r["op"], r["h"])
                    for r in ledger.records(raw, {"segments": [seg]})]
    return sorted(out, key=lambda t: (t[0], t[1], t[2]))


def invariants(fx):
    """({problem category: count}, {containers_checked, containers_skipped}) of the ledger (ledgercheck.py)."""
    return ledgercheck.check(Config(fx.config_path).raw)


def replay_diff(fx):
    raw = Config(fx.config_path).raw
    tmp = Path(fx.base) / "replay.sqlite"
    ledger.rebuild(raw, tmp).close()
    con = ledger.open_state(Path(raw, ".state", "state.sqlite"))
    try:
        return sum(ledger.compare(con, tmp).values())
    finally:
        con.close()
        tmp.unlink()


def run_rawsearch(argv):
    """rawlayer.core.search.main in-process -> (exit code, stdout, stderr). argv is `index ...` or `<label> ...`
    (the search subcommand of manage.py: `search <label> ...`); a path argument may be a Path (a command line is
    text: it is passed as str)."""
    from rawlayer.core import search  # noqa: PLC0415
    argv = [os.fspath(a) for a in argv]
    if argv and argv[0] not in ("index", "search") and not argv[0].startswith("-"):
        argv = ["search"] + argv
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = search.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _force(func, path, _exc):
    try:
        Path(path).chmod(stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


# ---- an app's fold on hand-made records

# values no source should send, where a record may still hold one
HOSTILE = (None, True, -1, 7, 2 ** 70, 1.5, "", " ", "\ud800", "\x00", "9" * 5000, "-", [], {}, [[]], [None], {"a": None})


def empty_index(app, full):
    """An empty index in memory, as a rebuild (full: no FTS triggers yet) or a catch-up finds it."""
    app = search.complete(app)
    con = sqlite3.connect(":memory:", isolation_level=None)
    fts.register_functions(con)
    con.executescript(search.META_DDL)
    con.executescript(app["schema"])
    con.execute(fts.fts_ddl(app["table"], title=app["title"]))
    for stmt in () if full else search.fts_triggers(app["table"], app["title"]):
        con.execute(stmt)
    return con


def fold_manifest(con, app, st, seq, recs):
    """recs as the records of manifest seq, through the core's fold_manifest (the ledger read left out)."""
    with mock.patch.object(search, "records", lambda raw, man, origins: iter(recs)):
        search.fold_manifest(con, None, search.complete(app), {"seq": seq}, seq, st)


def fold_index(app, runs, full):
    """An in-memory index folded from `runs` (catch-up runs of manifests of records) as the core's update does: a
    state per run when catching up, one state then finish() and the FTS rebuild when `full`."""
    con, table = empty_index(app, full), app["table"]
    seq, st = 0, None
    for run in runs:
        st = search.new_state(app, full) if not full or seq == 0 else st
        for manifest in run:
            seq += 1
            fold_manifest(con, app, st, seq, manifest)
    if full:
        app["finish"](con)
        con.execute(f"INSERT INTO {table}_fts({table}_fts) VALUES('rebuild')")
        for stmt in search.fts_triggers(table, search.complete(app)["title"]):
            con.execute(stmt)
    return con


def cut_runs(rng, recs):
    """recs cut at random into manifests, those into catch-up runs."""
    cuts = sorted(rng.sample(range(1, len(recs)), min(len(recs) - 1, rng.randint(0, 6))))
    manifests = [recs[a:b] for a, b in zip([0] + cuts, cuts + [len(recs)])]
    runs = []
    while manifests:
        n = rng.randint(1, 3)
        runs.append(manifests[:n])
        manifests = manifests[n:]
    return runs


def index_dump(app, con):
    """Every table of an in-memory index, row ids included; its FTS index must agree with its rows."""
    con.execute(f"INSERT INTO {app['table']}_fts({app['table']}_fts, rank) VALUES('integrity-check', 1)")
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '%\\_fts%' "
                                        "ESCAPE '\\'")]
    return {t: sorted(con.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}


def check_catch_up(case, app, make, n):
    """For n ledgers of records make(rng) -> (kind, key, native, derived) names (any op, stale revisions, sometimes a
    hostile value in place of a native field, the whole native or the record), cut into manifests and catch-up runs at
    random: no fold raises, and catching up run by run gives the index one full build gives."""
    def check(rng):
        revs, recs = {}, []
        for _ in range(rng.randint(2, 30)):
            kind, key, native, derived = make(rng)
            if native and rng.random() < 0.2:
                native = {**native, rng.choice(sorted(native)): rng.choice(HOSTILE)}
            revs[key] = rev = max(1, revs.get(key, 0) + rng.choice((1, 1, 1, 0)))
            op = rng.choice(("put", "put", "put", "put", "absent", "purged"))
            rec = {"v": 1, "kind": kind, "origin": search.complete(app)["origins"][0], "key": key, "rev": rev, "op": op, "ts_ms": None,
                   "native": native if op == "put" else None, "derived": derived if op == "put" else None}
            if rng.random() < 0.05:
                rec[rng.choice(("native", "derived", "key", "kind"))] = rng.choice(HOSTILE)
            recs.append(rng.choice(HOSTILE) if rng.random() < 0.02 else rec)
        runs = cut_runs(rng, recs)
        with contextlib.closing(fold_index(app, runs, False)) as caught_up, \
                contextlib.closing(fold_index(app, runs, True)) as built:
            case.assertEqual(index_dump(app, caught_up), index_dump(app, built))
    forall(check, n)


def force_rmtree(path):
    """rmtree that also removes the read-only segment files capture leaves."""
    if Path(path).exists():
        shutil.rmtree(path, onexc=_force)


def clone_data_root(src_data_root, parent):
    """Copy a data root (ledger + index) to a fresh temp folder under `parent` (the app fixtures' TEST_PARENT)
    and write a config for it. Returns (base folder, config path, data root), each a Path."""
    base = Path(tempfile.mkdtemp(prefix="rsx-", dir=parent))
    dr = base / "data"
    shutil.copytree(src_data_root, dr)
    cfg = base / "config.json"
    with cfg.open("w", encoding="utf-8") as fh:
        json.dump({"v": 1, "data_root": str(dr)}, fh)
    return base, cfg, dr

