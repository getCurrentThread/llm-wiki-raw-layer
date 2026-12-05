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
import stat
import tempfile
from pathlib import Path
from unittest import mock

from rawlayer import registry
from rawlayer.capture import run, state
from rawlayer.capture.config import Config
from rawlayer.capture.ledger import Ledger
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
    """capture.run points TMP/TEMP and tempfile.tempdir at raw/.work/<run>; put them back afterwards."""
    env = dict(os.environ)
    td = tempfile.tempdir
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(env)
        tempfile.tempdir = td


def no_git():
    """run.repo_info answered without starting git: a fixture capture's manifest names a fixed, clean head. The
    real one is tested in tests/core/test_config.py and runs in every child-process capture."""
    return mock.patch.object(run, "repo_info", return_value=("0" * 40, False))


def engine():
    """The capture module of the selected app: the capture core, or the old engine for an app still on it
    (coexistence: goes when the last app moves)."""
    from rawlayer.core import capture as core  # noqa: PLC0415
    return core if registry.on_core() else run


def capture(fx, origins=None):
    """One capture run (input set live, precheck skipped as in the capture tests) of `origins`, by default every
    origin of the selected app. Returns its exit code."""
    with preserved_env(), no_git(), contextlib.redirect_stdout(io.StringIO()):
        return engine().capture(Config(fx.config_path),
                                list(registry.origin_order() if origins is None else origins), skip_precheck=True)


def rounds(fx, writes):
    """A capture run after each `fx.write(w)` for w in `writes`: a ledger of several rounds, every run ok."""
    for w in writes:
        fx.write(w)
        assert capture(fx) == 0


def records(fx):
    lg = Ledger(Config(fx.config_path).raw)
    out = []
    for _s, _r, p in lg.manifests():
        out.extend(lg.iter_records(lg.read_manifest(p)))
    return out


def by_key(recs):
    out = {}
    for r in recs:
        out.setdefault(r["key"], []).append(r)
    return out


def manifests(fx):
    lg = Ledger(Config(fx.config_path).raw)
    return [lg.read_manifest(p) for _s, _r, p in lg.manifests()]


def export(fx):
    """(origin, key, rev, op, h) of every record, sorted (origin, key, rev): two ledgers compare record by record."""
    lg = Ledger(Config(fx.config_path).raw)
    out = []
    for _seq, _run, path in lg.manifests():
        for seg in lg.read_manifest(path).get("segments", []):
            out += [(seg["origin"], r["key"], r["rev"], r["op"], r["h"])
                    for r in Ledger.iter_segment(Path(lg.raw, *seg["path"].split("/")))]
    return sorted(out, key=lambda t: (t[0], t[1], t[2]))


def invariants(fx):
    """({problem category: count}, {containers_checked, containers_skipped}) of the ledger (ledgercheck.py)."""
    return ledgercheck.check(Config(fx.config_path).raw)


def replay_diff(fx):
    cfg = Config(fx.config_path)
    if registry.on_core():      # coexistence: the old engine's fold goes when the last app moves
        from rawlayer.core import ledger  # noqa: PLC0415
        tmp = Path(fx.base) / "replay.sqlite"
        ledger.rebuild(cfg.raw, tmp).close()
        con = ledger.open_state(Path(cfg.raw, ".state", "state.sqlite"))
        try:
            return sum(ledger.compare(con, tmp).values())
        finally:
            con.close()
            tmp.unlink()
    lg = Ledger(cfg.raw)
    tmp = Path(fx.base) / "replay.sqlite"
    state.rebuild(lg, tmp).close()
    con = state.open_state(Path(lg.state_dir) / "state.sqlite")
    try:
        return sum(state.compare(con, tmp).values())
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

